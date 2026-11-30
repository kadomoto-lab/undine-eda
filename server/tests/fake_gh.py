"""A fake `gh` for the publish tests (decision 28: no test touches GitHub): a Python script put first on PATH that
logs each call and answers the few subcommands `pkg publish` and `pkg yank` use from a state file, as the real gh
answers them (its --json shapes: `parent` is {name, owner: {login}}, `headRepositoryOwner` is {login}). Releases are
files under the state directory, forks bare clones made where the test says (git's insteadOf maps their GitHub URLs
there)."""
import json
import os
import stat
import sys
from pathlib import Path

SCRIPT = r'''#!{python}
import json, os, shutil, subprocess, sys
from pathlib import Path
STATE = Path({state!r})
args = sys.argv[1:]
with open(STATE / "log.jsonl", "a") as f:
    f.write(json.dumps(args) + "\n")
st = json.loads((STATE / "state.json").read_text())

def save():
    (STATE / "state.json").write_text(json.dumps(st, indent=1))

def fail(msg, code=1):
    sys.stderr.write(msg + "\n")
    sys.exit(code)

def opt(name, default=None):
    return args[args.index(name) + 1] if name in args else default

cmd = args[:2]
if cmd == ["api", "user"]:
    print(st["login"])
elif cmd == ["repo", "view"]:
    slug = args[2]
    if "viewerPermission" in opt("--json", ""):
        if slug not in st["repos"]:
            fail(f"GraphQL: Could not resolve to a Repository with the name '{{slug}}'.")
        print(json.dumps({{"viewerPermission": st["permission"]}}))
    else:
        fork = st["forks"].get(slug)
        if fork is not None and fork.get("pending"):                 # GitHub still making it
            fork["pending"] -= 1
            save()
            fork = None
        if fork is None:
            fail(f"GraphQL: Could not resolve to a Repository with the name '{{slug}}'.")
        owner, name = fork["parent"].split("/")
        print(json.dumps({{"parent": {{"id": "R_1", "name": name, "owner": {{"id": "U_1", "login": owner}}}},
                          "url": "https://github.com/" + slug}}))
elif cmd == ["repo", "fork"]:
    parent = args[2]
    slug = st["login"] + "/" + parent.split("/")[1]
    path = st["fork_paths"][slug]
    subprocess.run(["git", "clone", "-q", "--bare", st["repos"][parent], path], check=True)
    st["forks"][slug] = {{"parent": parent, "path": path, "pending": st.get("fork_delay", 0)}}
    save()
    print("https://github.com/" + slug)
elif cmd == ["release", "view"]:
    tag, slug = args[2], opt("-R")
    rel = st["releases"].get(slug, {{}}).get(tag)
    if rel is None:
        fail("release not found")
    print(json.dumps({{"isDraft": rel["isDraft"], "assets": [{{"name": n}} for n in rel["assets"]]}}))
elif cmd in (["release", "create"], ["release", "upload"]):
    tag, file, slug = args[2], args[3], opt("-R")
    rels = st["releases"].setdefault(slug, {{}})
    if cmd[1] == "create":
        if tag in rels:
            fail("a release with the same tag name already exists: " + tag)
        rels[tag] = {{"isDraft": False, "assets": {{}}}}
    elif tag not in rels:
        fail("release not found")
    name = Path(file).name
    if name in rels[tag]["assets"] and "--clobber" not in args:
        fail(f"asset under the same name already exists: [{{name}}]")
    d = STATE / "releases" / slug / tag
    d.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(file, d / name)
    rels[tag]["assets"][name] = str(d / name)
    save()
elif cmd == ["pr", "list"]:
    slug, head = opt("-R"), opt("--head")
    print(json.dumps([{{"url": p["url"], "headRefName": p["head"],
                       "headRepositoryOwner": {{"id": "U", "login": p["owner"]}}}}
                      for p in st["prs"] if p["slug"] == slug and p["head"] == head and p["state"] == "open"]))
elif cmd == ["pr", "create"]:
    slug, head = opt("-R"), opt("--head")
    owner, _, branch = head.rpartition(":")
    n = len(st["prs"]) + 1
    body = Path(opt("--body-file")).read_text()
    (STATE / "prs").mkdir(exist_ok=True)
    (STATE / "prs" / f"{{n}}.md").write_text(body)
    url = f"https://github.com/{{slug}}/pull/{{n}}"
    st["prs"].append({{"slug": slug, "head": branch, "owner": owner or slug.split("/")[0], "url": url,
                       "state": "open", "base": opt("--base"), "title": opt("--title"), "headArg": head}})
    save()
    print(url)
else:
    fail("fake gh: not faked: " + " ".join(args), 2)
'''

WRITES = (("release", "create"), ("release", "upload"), ("repo", "fork"), ("pr", "create"))


class FakeGh:
    """The fake's state: `repos` {slug: local path} of the repositories gh knows, `permission` the person's on each,
    `fork_paths` {slug: path} where a fork is cloned, `forks`, `releases`, `prs`; `fork_delay` the number of
    `repo view`s of a new fork that do not find it yet (GitHub makes a fork asynchronously)."""

    def __init__(self, root: Path, monkeypatch, *, login: str = "me", permission: str = "READ"):
        self.dir = Path(root) / "gh-state"
        self.dir.mkdir(parents=True)
        self.bin = Path(root) / "gh-bin"
        self.bin.mkdir()
        self.state = {"login": login, "permission": permission, "repos": {}, "fork_paths": {}, "forks": {},
                      "releases": {}, "prs": []}
        self.save()
        exe = self.bin / "gh"
        exe.write_text(SCRIPT.format(python=sys.executable, state=str(self.dir)))
        exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
        monkeypatch.setenv("PATH", f"{self.bin}{os.pathsep}{os.environ.get('PATH', '')}")
        (self.dir / "log.jsonl").write_text("")

    def save(self) -> None:
        (self.dir / "state.json").write_text(json.dumps(self.state, indent=1))

    def load(self) -> dict:
        self.state = json.loads((self.dir / "state.json").read_text())
        return self.state

    def set(self, **kw) -> None:
        self.load()
        self.state.update(kw)
        self.save()

    def log(self) -> list[list[str]]:
        return [json.loads(x) for x in (self.dir / "log.jsonl").read_text().splitlines() if x]

    def calls(self) -> list[str]:
        """Each call as its first two words: 'release view', 'pr create', ..."""
        return [" ".join(a[:2]) for a in self.log()]

    def writes(self) -> list[list[str]]:
        return [a for a in self.log() if tuple(a[:2]) in WRITES]

    def asset(self, slug: str, tag: str, name: str = "undine-check.json") -> Path:
        return self.dir / "releases" / slug / tag / name

    def pr_body(self, n: int) -> str:
        return (self.dir / "prs" / f"{n}.md").read_text()
