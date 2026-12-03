"""Phase 5 of docs/design/packages.md, publishing: `pkg publish` (the release's line on a branch of the index and a
pull request whose body links the check report with its SHA-256) and `pkg yank` (a version's line marked yanked the
same way), each external write asked first (decision 25). No test touches GitHub (decision 28): the GitHub URLs of
the package, the index and the fork are rewritten by git's url.<base>.insteadOf (GIT_CONFIG_COUNT) to repositories
under the test's directory, `gh` is fake_gh.py's script, and the anonymous https GET of a report reads the fake's
release files."""
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake_gh import FakeGh  # noqa: E402
from test_pkg_index import SYM, World, _commit, _git, _project, _tools_here  # noqa: E402,F401
from test_pkg_publish import _basic, _clean, _cli, _done, _library, _manifest, _release, _runner  # noqa: E402
from undine.store import cellpath  # noqa: E402
from undine.store import checkreport, publish  # noqa: E402
from undine.store import index as ix  # noqa: E402

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="needs git")

INDEX_GH = ix.DEFAULT_URL                                  # https://github.com/kadomoto-lab/undine-index.git
INDEX_SLUG = "kadomoto-lab/undine-index"
PKG_GH = "https://github.com/me/analog_ip.git"
FORK_GH = "https://github.com/me/undine-index.git"
BRANCH = "undine/publish/analog_ip-1.0.0"
ASSET = "https://github.com/me/analog_ip/releases/download/v1.0.0/undine-check.json"
SRC = Path(__file__).resolve().parents[1] / "undine"


@pytest.fixture(autouse=True)
def _store(fresh_store):
    return fresh_store


class Net:
    """Made-up remote URLs git rewrites to local repositories, and the person's git identity, through
    GIT_CONFIG_COUNT (conftest leaves no global or system configuration)."""

    def __init__(self, monkeypatch, identity: bool = True):
        self.mp, self.map, self.identity = monkeypatch, {}, identity
        for k in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "EMAIL"):
            monkeypatch.delenv(k, raising=False)
        self._apply()

    def add(self, url: str, repo: Path) -> str:
        self.map[url] = repo
        self._apply()
        return url

    def _apply(self) -> None:
        pairs = [(f"url.file://{r}.insteadOf", u) for u, r in self.map.items()]
        if self.identity:
            pairs += [("user.name", "Me Publisher"), ("user.email", "me@example.org")]
        self.mp.setenv("GIT_CONFIG_COUNT", str(len(pairs)))
        for i, (k, v) in enumerate(pairs):
            self.mp.setenv(f"GIT_CONFIG_KEY_{i}", k)
            self.mp.setenv(f"GIT_CONFIG_VALUE_{i}", v)


class Gw:
    """A package on "GitHub" (me/analog_ip, the project's repository), the default index on "GitHub" (the World
    index), a fork path for me/undine-index, the fake gh, a fake runner for pkg check's runs and the anonymous GET of
    a release asset reading the fake's release files (`served`: more URLs and their bytes)."""

    def __init__(self, tmp_path: Path, monkeypatch, permission: str = "READ", identity: bool = True):
        from undine.checks import pkgcheck
        self.tmp = tmp_path
        self.w = World(tmp_path)
        self.net = Net(monkeypatch, identity)
        self.net.add(INDEX_GH, self.w.index)
        self.store, self.prj, self.d = _library(tmp_path)
        self.net.add(PKG_GH, self.prj.path)
        self.fork = tmp_path / "fork.git"
        self.net.add(FORK_GH, self.fork)
        self.gh = FakeGh(tmp_path, monkeypatch, permission=permission)
        self.gh.set(repos={INDEX_SLUG: str(self.w.index), "me/analog_ip": str(self.prj.path)},
                    fork_paths={"me/undine-index": str(self.fork)})
        self.served: dict[str, bytes] = {}
        self.runs = 0
        self.rows = _clean

        def run(*a):
            self.runs += 1
            return _runner(self.rows)(*a)
        monkeypatch.setattr(pkgcheck, "run", run)
        monkeypatch.setattr(publish, "fetch_url", self.fetch)
        self.now = 0.0                                      # a fake clock that each wait advances
        self.waits: list[float] = []

        def sleep(s: float) -> None:
            self.waits.append(s)
            self.now += s
        monkeypatch.setattr(publish, "_sleep", sleep)
        monkeypatch.setattr(publish, "_clock", lambda: self.now)

    def fetch(self, url: str, limit: int = publish.MAX_REPORT, timeout: float = 30.0) -> bytes | None:
        m = re.match(r"^https://github\.com/([^/]+/[^/]+)/releases/download/([^/]+)/([^/]+)$", url)
        if m:
            p = self.gh.asset(m.group(1), m.group(2), m.group(3))
            return p.read_bytes() if p.is_file() else None
        return self.served.get(url)

    def release(self, manifest: str | None = None, tag: str = "v1.0.0") -> str:
        _manifest(self.d, manifest or _basic(repository=PKG_GH))
        return _release(self.prj, tag=tag)

    def cli(self, *argv) -> int:
        return _cli(self.store, *argv)

    def report(self) -> Path:
        return self.prj.path / ".undine" / "check" / "analog_ip-1.0.0" / checkreport.FILE


def _branches(repo: Path) -> str:
    return _git(repo, "for-each-ref", "--format=%(refname)", "refs/heads/undine")


def _file(repo: Path, branch: str, rel: str = "an/al/analog_ip.jsonl") -> bytes:
    return subprocess.run(["git", "-C", str(repo), "cat-file", "blob", f"refs/heads/{branch}:{rel}"],
                          check=True, capture_output=True).stdout


def _default_branch(repo: Path) -> str:
    return _git(repo, "symbolic-ref", "--short", "HEAD")


def _line(**more) -> dict:
    return {"name": "analog_ip", "vers": "0.9.0", "git": PKG_GH, "commit": "a" * 40, "tree": "sha256:" + "b" * 64,
            "deps": [], "yanked": False, **more}


# ------------------------------------------------------------------ the GitHub path


def test_publish_opens_a_pr_whose_body_links_the_report_with_its_sha256(tmp_path, monkeypatch, capsys):
    g = Gw(tmp_path, monkeypatch)
    commit = g.release()
    g.gh.set(prs=[{"slug": INDEX_SLUG, "head": BRANCH, "owner": "alice", "url": "https://github.com/x/pull/9",
                   "state": "open"}])                                 # another fork's, for the same branch name
    assert g.cli("publish", str(g.d), "--yes") == 0
    out = capsys.readouterr().out
    data = g.report().read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    assert g.runs == 1 and "no check report at " in out and ": running pkg check" in out
    assert g.gh.asset("me/analog_ip", "v1.0.0").read_bytes() == data
    assert g.gh.calls() == ["release view", "repo view", "api user", "repo view", "pr list", "release create",
                            "repo fork", "repo view", "pr create"]
    assert _branches(g.w.index) == "" and _branches(g.fork) == f"refs/heads/{BRANCH}"     # pushed to the fork
    got = _file(g.fork, BRANCH)
    line = ix.parse_line(got.decode().rstrip("\n"), "x", INDEX_GH)
    assert got == ix.line_text(line).encode() + b"\n"
    assert (line.name, str(line.vers), line.git, line.commit, line.subdir) == ("analog_ip", "1.0.0", PKG_GH, commit,
                                                                               "libs/analog_ip")
    assert line.check == {"url": ASSET, "sha256": sha} and checkreport.verify(data, line, sha) == []
    message = _git(g.fork, "log", "-1", "--format=%an <%ae> %s", BRANCH)
    assert message == "Me Publisher <me@example.org> analog_ip 1.0.0"
    assert _git(g.fork, "rev-parse", f"{BRANCH}^") == _git(g.w.index, "rev-parse", "HEAD")
    create = g.gh.log()[-1]
    assert create[create.index("--base") + 1] == _default_branch(g.w.index)
    assert create[create.index("--head") + 1] == f"me:{BRANCH}" and create[create.index("--title") + 1] == \
        "analog_ip 1.0.0"
    body = g.gh.pr_body(2)
    assert f"Check report: [undine-check.json]({ASSET}), SHA-256 `{sha}`." in body
    assert "The evidence is the publisher's own run of `undine pkg check`" in body
    assert "| `inv` | yes | passed |" in body
    assert "opened https://github.com/kadomoto-lab/undine-index/pull/2" in out
    assert f"~ another open pull request for a branch named {BRANCH}: https://github.com/x/pull/9 (from alice)" in out
    for said in ("will run: gh release create v1.0.0 ",
                 "will run: gh repo fork kadomoto-lab/undine-index --clone=false",
                 f"will run: git push {FORK_GH} ", "will run: gh pr create -R kadomoto-lab/undine-index"):
        assert said in out, out
    assert re.search(r'\n  line +\{"name":"analog_ip"', out) and "\nanalog_ip 1.0.0\n  repository  " in out, out
    assert _git(g.prj.path, "tag") == "v1.0.0" and "refs/heads/undine" not in _git(g.prj.path, "for-each-ref")


def test_publish_as_the_index_owner_pushes_the_branch_to_the_index(tmp_path, monkeypatch, capsys):
    g = Gw(tmp_path, monkeypatch, permission="WRITE")
    g.release()
    assert g.cli("publish", "p/analog_ip", "--yes") == 0
    capsys.readouterr()
    assert "repo fork" not in g.gh.calls() and "api user" not in g.gh.calls()
    assert _branches(g.w.index) == f"refs/heads/{BRANCH}" and not g.fork.exists()
    create = g.gh.log()[-1]
    assert create[create.index("--head") + 1] == BRANCH


def test_dry_run_runs_no_write(tmp_path, monkeypatch, capsys):
    g = Gw(tmp_path, monkeypatch)
    g.release()
    assert g.cli("publish", str(g.d), "--dry-run") == 0
    out = capsys.readouterr().out
    for said in ("would run: gh release create v1.0.0 ", "would run: gh repo fork kadomoto-lab/undine-index",
                 f"would run: git push {FORK_GH} ", "would run: gh pr create -R kadomoto-lab/undine-index --base",
                 "--- pull request body ---", f"Check report: [undine-check.json]({ASSET})",
                 "--dry-run: nothing was uploaded, pushed or opened", "(a new fork)"):
        assert said in out, out
    assert g.gh.writes() == [] and not g.fork.exists() and _branches(g.w.index) == ""
    assert not g.gh.asset("me/analog_ip", "v1.0.0").exists()


def test_each_write_is_asked_and_needs_yes_without_a_terminal_and_a_rerun_skips_what_is_done(tmp_path, monkeypatch,
                                                                                              capsys):
    g = Gw(tmp_path, monkeypatch, permission="WRITE")
    g.release()
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    assert g.cli("publish", str(g.d)) == 1
    out = capsys.readouterr().out
    assert "error: create release v1.0.0 of me/analog_ip (the tag exists; no commit or tag is pushed) with the check " \
           "report is a person's decision: run this in a terminal, or pass --yes; it was not run; nothing was " \
           "written" in out
    assert g.gh.writes() == [] and _branches(g.w.index) == ""
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    answers = iter(["y", "yes", "n"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    assert g.cli("publish", str(g.d)) == 1
    out = capsys.readouterr().out
    assert "error: not done: open the pull request \"analog_ip 1.0.0\" into " in out
    assert "; done before it: created release v1.0.0 of me/analog_ip with the check report, pushed " \
           f"{BRANCH} to {INDEX_GH}" in out
    assert _branches(g.w.index) == f"refs/heads/{BRANCH}" and "pr create" not in g.gh.calls()

    def eof(prompt):
        raise EOFError
    monkeypatch.setattr("builtins.input", eof)
    n = len(g.gh.writes())
    assert g.cli("publish", str(g.d)) == 1                   # the upload and the push are done: only the PR is asked
    out = capsys.readouterr().out
    assert f"(served already)" in out and f"at {INDEX_GH} already" in out
    assert "error: not done: open the pull request" in out and "; nothing was written" in out
    assert len(g.gh.writes()) == n and g.runs == 1           # the report is this tree's: pkg check did not run again
    assert g.cli("publish", str(g.d), "--yes") == 0
    assert "opened https://github.com/kadomoto-lab/undine-index/pull/1" in capsys.readouterr().out
    assert g.cli("publish", str(g.d), "--yes") == 0          # once more: the PR is found, not made again
    assert "the pull request https://github.com/kadomoto-lab/undine-index/pull/1 is open already" in \
        capsys.readouterr().out
    assert [a[:2] for a in g.gh.writes()] == [["release", "create"], ["pr", "create"]]
    # a new report (another run, other bytes): the asset an index line may link is never replaced, with the
    # branch there or not, and pkg check did not run for that refusal's reads
    old = g.gh.asset("me/analog_ip", "v1.0.0").read_bytes()
    rep = json.loads(g.report().read_text())
    rep["created"] = "2030-01-01T00:00:00Z"
    g.report().write_bytes(checkreport.dumps(rep))
    new = hashlib.sha256(g.report().read_bytes()).hexdigest()
    refused = (f"error: release v1.0.0 of me/analog_ip has an asset undine-check.json already, of sha256 "
               f"{hashlib.sha256(old).hexdigest()}, not this report's ({new}): an index line may link it, so it is "
               "never replaced: publish with the report it serves (download it and give --check FILE), give "
               "--check-url URL for this report hosted elsewhere, or, when no line links it, delete it (`gh release "
               "delete-asset v1.0.0 undine-check.json -R me/analog_ip`) and run publish again")
    assert g.cli("publish", str(g.d), "--yes") == 1
    assert refused in capsys.readouterr().out
    _git(g.w.index, "branch", "-D", BRANCH)
    g.gh.set(prs=[])
    assert g.cli("publish", str(g.d), "--yes") == 1
    assert refused in capsys.readouterr().out
    assert g.gh.asset("me/analog_ip", "v1.0.0").read_bytes() == old and _branches(g.w.index) == ""
    assert len(g.gh.writes()) == 2 and g.runs == 1 and "--clobber" not in json.dumps(g.gh.log())


def test_publish_refuses_without_a_passing_report_for_this_tree(tmp_path, monkeypatch, capsys):
    g = Gw(tmp_path, monkeypatch)
    g.release()

    def failing(c, e):
        rows = _clean(c, e)
        if "symbol" in rows:
            rows["symbol"] = _done(passed=False, job="j1", reused=False, warnings=[],
                                   problems=[{"code": "pin", "message": "pin y is not in the schematic"}])
        return rows
    g.rows = failing
    assert g.cli("publish", str(g.d), "--yes") == 1          # no report: pkg check runs, and its report fails
    out = capsys.readouterr().out
    assert g.runs == 1 and ": running pkg check" in out
    assert re.search(r"error: p/analog_ip: the check report \S+ does not pass for analog_ip 1\.0\.0 at [0-9a-f]{12} "
                     r"\(tree sha256:[0-9a-f]{64}\): the report does not pass: 1 problem\(s\), the first: the symbol "
                     r"does not match the schematic: pin y is not in the schematic: publish needs a passing report",
                     out), out
    assert g.cli("publish", str(g.d), "--yes") == 1          # a failing report for this tree is not made again
    assert g.runs == 1 and "does not pass for analog_ip 1.0.0" in capsys.readouterr().out
    norun = tmp_path / "norun.json"
    assert g.cli("check", str(g.d), "--no-run", "--out", str(norun)) == 1
    capsys.readouterr()
    assert g.cli("publish", str(g.d), "--check", str(norun), "--yes") == 1
    assert "the first: DRC, LVS, the symbol and netlist checks and the specs were not run (--no-run)" in \
        capsys.readouterr().out
    other = json.loads(norun.read_text())
    other["package"]["tree"] = "sha256:" + "0" * 64
    other.update(passed=True, problems=[])
    forged = tmp_path / "other-tree.json"
    forged.write_bytes(checkreport.dumps(other))
    assert g.cli("publish", str(g.d), "--check", str(forged), "--yes") == 1
    out = capsys.readouterr().out
    assert f"error: --check: the check report {forged} is for analog_ip 1.0.0 at commit " in out
    assert "not this release's (tree differ): run `python -m undine pkg check p/analog_ip`" in out and g.runs == 1
    assert g.gh.writes() == [] and _branches(g.w.index) == "" and not g.fork.exists()
    g.report().write_bytes(forged.read_bytes())               # the default report, for another tree: made again
    g.rows = _clean
    assert g.cli("publish", str(g.d), "--dry-run") == 0
    out = capsys.readouterr().out
    assert g.runs == 2 and "not this release's (tree differ): running pkg check" in out
    assert g.gh.writes() == []


def test_publish_refuses_a_tree_the_repository_does_not_serve(tmp_path, monkeypatch, capsys):
    g = Gw(tmp_path, monkeypatch)
    _manifest(g.d, _basic(repository=PKG_GH))
    first = _release(g.prj)
    (g.d / "inv" / "inv.sym").write_text(SYM + "* 1.0.0\n")
    g.release()
    served = tmp_path / "served.git"
    subprocess.run(["git", "init", "-q", "--bare", str(served)], check=True)
    g.net.add(PKG_GH, served)
    assert g.cli("publish", str(g.d), "--yes") == 1
    out = capsys.readouterr().out
    assert re.search(r"error: p/analog_ip: https://github.com/me/analog_ip.git does not serve v1\.0\.0 at [0-9a-f]{12} "
                     r"\(no such tag there\): push the tag \(`git push origin v1\.0\.0`\); publish pushes nothing to "
                     "the package's repository", out), out
    _git(g.prj.path, "push", "-q", str(served), f"{first}:refs/tags/v1.0.0")
    assert g.cli("publish", str(g.d), "--yes") == 1
    assert f"(it serves {first[:12]})" in capsys.readouterr().out
    assert g.runs == 0 and g.gh.log() == [] and _branches(g.w.index) == ""
    assert _git(served, "for-each-ref", "--format=%(refname)") == "refs/tags/v1.0.0"


def test_publish_tag_name_v_version_in_a_repository_of_two_packages(tmp_path, monkeypatch, capsys):
    g = Gw(tmp_path, monkeypatch, permission="WRITE")
    other = g.prj.create_library("bias_gen").path
    cellpath.ensure_dir(other, "b").joinpath("b.sym").write_text(SYM)
    _manifest(other, '[package]\nname = "bias_gen"\nversion = "0.3.0"\n')
    g.release(tag="analog_ip-v1.0.0")
    assert g.cli("publish", str(g.d), "--yes") == 0
    capsys.readouterr()
    url = "https://github.com/me/analog_ip/releases/download/analog_ip-v1.0.0/undine-check.json"
    line = ix.parse_line(_file(g.w.index, BRANCH).decode().strip(), "x")
    assert line.check["url"] == url and g.gh.asset("me/analog_ip", "analog_ip-v1.0.0").is_file()
    assert g.gh.log()[0][:3] == ["release", "view", "analog_ip-v1.0.0"]
    assert json.loads(g.report().read_text())["package"]["tag"] == "analog_ip-v1.0.0"


def test_publish_refuses_a_version_already_listed_or_a_name_too_close(tmp_path, monkeypatch, capsys):
    g = Gw(tmp_path, monkeypatch, permission="WRITE")
    g.release()
    g.w.append(_line(vers="1.0.0", yanked=True))
    assert g.cli("publish", str(g.d), "--yes") == 1
    assert "error: analog_ip 1.0.0 is listed in undine already (an/al/analog_ip.jsonl, yanked): a version is never " \
           "replaced: raise [package] version" in capsys.readouterr().out
    _commit(g.w.index, {"an/al/analog_ip.jsonl": json.dumps(_line(git="https://github.com/old/analog_ip.git")) + "\n"},
            "0.9.0 only, from another repository")
    assert g.cli("publish", str(g.d), "--dry-run") == 0
    out = capsys.readouterr().out
    warned = "the repository changed: analog_ip 0.9.0 comes from https://github.com/old/analog_ip.git, this version " \
             f"from {PKG_GH}"
    assert f"~ {warned}" in out and f"- publish: `{warned}`" in out
    _commit(g.w.index, {"an/al/analog_ip.jsonl": "", "an/al/analogip.jsonl": json.dumps(
        _line(name="analogip", git="https://github.com/someone/analogip.git")) + "\n"}, "a close name")
    _git(g.w.index, "rm", "-q", "an/al/analog_ip.jsonl")
    _git(g.w.index, "commit", "-qm", "no analog_ip")
    assert g.cli("publish", str(g.d), "--yes") == 1
    assert "error: undine: analog_ip is too close to analogip, which the index lists from another repository " \
           "(https://github.com/someone/analogip.git)" in capsys.readouterr().out
    assert g.gh.writes() == [] and _branches(g.w.index) == ""


def test_publish_refuses_a_local_repository_for_a_remote_index_and_an_index_without_config(tmp_path, monkeypatch,
                                                                                            capsys):
    g = Gw(tmp_path, monkeypatch)
    g.release(_basic(repository=str(g.prj.path)))
    assert g.cli("publish", str(g.d), "--yes") == 1
    assert f"error: p/analog_ip: package.repository is a local path ({g.prj.path}): consumers of undine " \
           f"({INDEX_GH}) cannot fetch it: give the git URL they fetch from" in capsys.readouterr().out
    (g.d / "inv" / "inv.sym").write_text(SYM + "* 1.0.1\n")
    g.release(_basic(version="1.0.1", repository=PKG_GH), tag="v1.0.1")
    empty = tmp_path / "empty.git"
    subprocess.run(["git", "init", "-q", "--bare", str(empty)], check=True)
    g.net.add(INDEX_GH, empty)                               # a new index repository: no commit yet
    assert g.cli("publish", str(g.d), "--yes") == 1
    out = capsys.readouterr().out
    assert f"error: index {INDEX_GH}: " in out and "an index starts with a commit of config.json {\"name\": " \
        "\"undine\", \"format\": 1}; a new, empty index repository cannot be published to until its owner commits " \
        "it" in out
    readme = tmp_path / "readme-only"
    _commit(readme, {"README.md": "an index, soon\n"}, "readme")
    g.net.add(INDEX_GH, readme)
    assert g.cli("publish", str(g.d), "--yes") == 1
    assert "its config.json says format None, this Undine reads format 1: is it a package index?: an index starts " \
           "with a commit of config.json" in capsys.readouterr().out
    assert g.runs == 0 and g.gh.writes() == []


@pytest.mark.parametrize("field,raw,shown,why", [
    ("dependencies.tech.index", "LOCAL", "LOCAL", "is a local path"),
    ("dependencies.tech.index", "https://me:ghp_s3cret@git.lab.invalid/idx.git", "https://git.lab.invalid/idx.git",
     "holds a user or password"),
    ("package.repository", "https://me:ghp_s3cret@github.com/me/analog_ip.git", "https://github.com/me/analog_ip.git",
     "holds a user or password"),
    ("package.repository", "me@git.lab.invalid:me/analog_ip.git", "me@git.lab.invalid:me/analog_ip.git",
     "holds a user or password")])
def test_publish_refuses_a_local_or_credentialed_url_in_the_line_before_any_write(tmp_path, monkeypatch, capsys,
                                                                                 field, raw, shown, why):
    g = Gw(tmp_path, monkeypatch)
    if raw == "LOCAL":
        raw = shown = str(tmp_path / "lab-index")
    if field == "package.repository":
        g.release(_basic(repository=raw))
    else:
        g.prj.meta["indexes"] = {"lab": raw}
        g.prj.save()
        g.release(_basic(repository=PKG_GH, more='[dependencies]\ntech = { version = "^1", index = "lab" }\n'))
    assert g.cli("publish", str(g.d), "--yes") == 1
    out = capsys.readouterr().out
    assert f"error: p/analog_ip: undine-package.toml: {field} {why} ({shown}): the line undine lists is public" in out, out
    assert "ghp_s3cret" not in out
    assert g.runs == 0 and g.gh.log() == [] and _branches(g.w.index) == "" and not g.report().exists()


def test_publish_writes_a_dependency_of_a_public_index_and_the_git_user_as_they_are():
    assert publish._unpublishable("git@github.com:me/x.git", INDEX_GH) is None
    assert publish._unpublishable("ssh://git@github.com/me/x.git", INDEX_GH) is None
    assert publish._unpublishable("https://github.com/acme/idx.git", INDEX_GH) is None
    assert publish._unpublishable("/srv/idx", "/srv/main-index") is None           # a local index's own consumers
    assert publish._unpublishable("ssh://me@host/x.git", INDEX_GH) == "holds a user or password"
    assert publish._unpublishable("https://tok@host/x.git", "/srv/main-index") == "holds a user or password"


def test_publish_refuses_without_a_git_identity(tmp_path, monkeypatch, capsys):
    g = Gw(tmp_path, monkeypatch, identity=False)
    g.release()
    assert g.cli("publish", str(g.d), "--yes") == 1
    assert "error: git has no user.name and user.email: set them" in capsys.readouterr().out
    assert g.runs == 0 and g.gh.log() == []


def test_publish_uploads_to_the_tags_release_without_clobber(tmp_path, monkeypatch, capsys):
    g = Gw(tmp_path, monkeypatch, permission="WRITE")
    g.release()
    g.gh.set(releases={"me/analog_ip": {"v1.0.0": {"isDraft": False, "assets": {}}}})
    assert g.cli("publish", str(g.d), "--yes") == 0
    out = capsys.readouterr().out
    assert "will run: gh release upload v1.0.0 " in out and "uploaded the check report in release v1.0.0" in out
    upload = [a for a in g.gh.writes() if a[:2] == ["release", "upload"]]
    assert len(upload) == 1 and "--clobber" not in upload[0] and "release create" not in g.gh.calls()
    assert g.gh.asset("me/analog_ip", "v1.0.0").read_bytes() == g.report().read_bytes()


def test_publish_refuses_a_draft_release_or_an_asset_nobody_can_read_before_pkg_check(tmp_path, monkeypatch, capsys):
    g = Gw(tmp_path, monkeypatch, permission="WRITE")
    g.release()
    g.gh.set(releases={"me/analog_ip": {"v1.0.0": {"isDraft": True, "assets": {}}}})
    assert g.cli("publish", str(g.d), "--dry-run") == 1
    assert "error: release v1.0.0 of me/analog_ip is a draft: publish it (consumers and the index CI read its asset " \
           "without a login), then run publish again" in capsys.readouterr().out
    assert g.runs == 0 and not g.report().exists() and g.gh.writes() == [] and _branches(g.w.index) == ""
    g.gh.set(releases={})
    monkeypatch.setattr(publish, "fetch_url", lambda url, *a, **k: None)    # a private repository: nothing served
    assert g.cli("publish", str(g.d), "--yes") == 1
    out = capsys.readouterr().out
    assert f"error: uploaded, but {ASSET} does not serve it within 60 s (a private repository?): consumers and the " \
           "index CI read it without a login; when the repository is public, run publish again in a minute (the " \
           "asset stays uploaded); nothing was written" in out
    assert g.runs == 1 and [a[:2] for a in g.gh.writes()] == [["release", "create"]] and _branches(g.w.index) == ""
    assert g.cli("publish", str(g.d), "--yes") == 1          # the asset is there, but not served: refused at once
    assert f"error: release v1.0.0 of me/analog_ip has an asset undine-check.json, but {ASSET} does not serve it " \
           "(a private repository?)" in capsys.readouterr().out
    assert g.runs == 1 and len(g.gh.writes()) == 1


def test_publish_waits_with_backoff_for_github_to_serve_a_new_asset(tmp_path, monkeypatch, capsys):
    g = Gw(tmp_path, monkeypatch, permission="WRITE")
    g.release()
    late = {"n": 0}

    def fetch(url, *a, **k):                                # served from the 4th read after the upload
        if g.gh.asset("me/analog_ip", "v1.0.0").is_file():
            late["n"] += 1
            if late["n"] < 4:
                return None
        return g.fetch(url, *a, **k)
    monkeypatch.setattr(publish, "fetch_url", fetch)
    assert g.cli("publish", str(g.d), "--yes") == 0
    out = capsys.readouterr().out
    assert "created release v1.0.0 of me/analog_ip with the check report" in out and "opened " in out
    assert g.waits == [2, 4, 8] and late["n"] == 4


def test_publish_refuses_an_asset_still_not_served_after_a_minute(tmp_path, monkeypatch, capsys):
    g = Gw(tmp_path, monkeypatch, permission="WRITE")
    g.release()
    monkeypatch.setattr(publish, "fetch_url", lambda url, *a, **k: None)
    assert g.cli("publish", str(g.d), "--yes") == 1
    assert f"error: uploaded, but {ASSET} does not serve it within 60 s" in capsys.readouterr().out
    assert g.waits == [2, 4, 8, 15, 15, 15, 1] and g.now == publish.SERVE_WAIT
    assert _branches(g.w.index) == "" and g.gh.calls().count("pr create") == 0


def test_publish_refuses_an_uploaded_asset_that_serves_other_bytes_at_once(tmp_path, monkeypatch, capsys):
    g2 = Gw(tmp_path, monkeypatch, permission="WRITE")
    g2.release()
    served = {"n": 0}

    def other(url, *a, **k):                                # nothing before the upload, then other bytes
        served["n"] += 1
        return None if served["n"] == 1 else b'{"other": 1}'
    monkeypatch.setattr(publish, "fetch_url", other)
    assert g2.cli("publish", str(g2.d), "--yes") == 1
    sha = hashlib.sha256(b'{"other": 1}').hexdigest()
    assert f"error: uploaded, but {ASSET} serves sha256 {sha}, not this report's (" in capsys.readouterr().out
    assert g2.waits == [] and _branches(g2.w.index) == ""


def test_publish_without_gh_for_a_github_repository_is_refused_before_pkg_check(tmp_path, monkeypatch, capsys):
    g = Gw(tmp_path, monkeypatch)
    g.release()
    monkeypatch.setattr(publish, "find_gh", lambda: None)
    assert g.cli("publish", str(g.d), "--yes") == 1
    assert f"error: {PKG_GH} is on GitHub, but gh is not installed: upload the check report ({g.report()}) as the " \
           f"asset undine-check.json of release v1.0.0 yourself and give --check-url {ASSET}, or install gh" in \
        capsys.readouterr().out
    assert g.runs == 0 and g.gh.log() == []


def test_publish_reuses_an_existing_fork_and_refuses_a_repository_that_is_not_one(tmp_path, monkeypatch, capsys):
    g = Gw(tmp_path, monkeypatch)
    g.release()
    g.gh.set(forks={"me/undine-index": {"parent": "other/undine-index", "path": str(g.fork)}})
    assert g.cli("publish", str(g.d), "--yes") == 1
    assert "error: me/undine-index exists but is not a fork of kadomoto-lab/undine-index: give --push-url with your " \
           "fork of the index" in capsys.readouterr().out
    assert g.runs == 0 and g.gh.writes() == []
    subprocess.run(["git", "clone", "-q", "--bare", str(g.w.index), str(g.fork)], check=True)
    g.gh.set(forks={"me/undine-index": {"parent": INDEX_SLUG, "path": str(g.fork)}})
    assert g.cli("publish", str(g.d), "--yes") == 0
    out = capsys.readouterr().out
    assert "repo fork" not in g.gh.calls() and "(a new fork)" not in out
    assert _branches(g.fork) == f"refs/heads/{BRANCH}" and _branches(g.w.index) == ""


def test_publish_waits_for_a_new_fork_github_makes_later(tmp_path, monkeypatch, capsys):
    g = Gw(tmp_path, monkeypatch)
    g.release()
    g.gh.set(fork_delay=2)
    waits = []
    monkeypatch.setattr(publish, "_sleep", waits.append)
    assert g.cli("publish", str(g.d), "--yes") == 0
    capsys.readouterr()
    calls = g.gh.calls()
    after = calls[calls.index("repo fork") + 1:]
    assert after[:4] == ["repo view"] * 3 + ["pr create"] and waits == [0, 2, 5]
    assert _branches(g.fork) == f"refs/heads/{BRANCH}"


def test_publish_push_url_pushes_there_and_asks_github_nothing_about_the_index(tmp_path, monkeypatch, capsys):
    g = Gw(tmp_path, monkeypatch)
    g.release()
    mirror = tmp_path / "mirror.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(g.w.index), str(mirror)], check=True)
    assert g.cli("publish", str(g.d), "--push-url", str(mirror), "--yes") == 0
    out = capsys.readouterr().out
    assert _branches(mirror) == f"refs/heads/{BRANCH}" and _branches(g.w.index) == "" and not g.fork.exists()
    assert [c for c in g.gh.calls() if c.startswith(("repo", "api", "pr"))] == []
    assert f"pushed {BRANCH} to {mirror}\nopen a pull request from {BRANCH} into {_default_branch(g.w.index)} of " \
           f"{INDEX_GH}" in out
    assert out.count(f"pushed {BRANCH} to {mirror}") == 1                     # said once, not again in the summary


def test_publish_refuses_a_branch_that_changes_more_than_the_package_file(tmp_path, monkeypatch, capsys):
    g = Gw(tmp_path, monkeypatch, permission="WRITE")
    g.release()
    main = _default_branch(g.w.index)
    _git(g.w.index, "checkout", "-q", "-b", BRANCH)
    _commit(g.w.index, {"config.json": json.dumps({"name": "index", "format": 1, "x": 1})}, "someone else's")
    _git(g.w.index, "checkout", "-q", main)
    assert g.cli("publish", str(g.d), "--yes") == 1
    assert f"error: {INDEX_GH} has a branch {BRANCH} already, which changes config.json, not only " \
           "an/al/analog_ip.jsonl: it is not this command's" in capsys.readouterr().out
    assert g.runs == 0 and g.gh.writes() == []


def test_publish_builds_on_the_index_commit_it_read_while_the_copy_moves(tmp_path, monkeypatch, capsys):
    g = Gw(tmp_path, monkeypatch, permission="WRITE")
    g.release()
    before = _git(g.w.index, "rev-parse", "HEAD")

    def moving(c, e):                                        # another process fetches a newer index meanwhile
        if not (g.w.index / "bi" / "as").exists():
            _commit(g.w.index, {"an/al/analog_ip.jsonl": json.dumps(_line()) + "\n",
                                "bi/as/bias.jsonl": json.dumps(_line(name="bias")) + "\n"}, "newer")
            ix.Index(INDEX_GH).update()
        return _clean(c, e)
    g.rows = moving
    assert g.cli("publish", str(g.d), "--yes") == 0
    capsys.readouterr()
    assert _git(g.w.index, "rev-parse", f"{BRANCH}^") == before != _git(g.w.index, "rev-parse", "HEAD")
    assert [x.vers for x in ix.parse_file(_file(g.w.index, BRANCH), "analog_ip", "x")] == [publish.Version.parse(
        "1.0.0")]


def test_an_index_that_is_not_empty_is_refused_without_the_new_index_hint(tmp_path, monkeypatch, capsys):
    g = Gw(tmp_path, monkeypatch, permission="WRITE")
    g.release()
    _commit(g.w.index, {"config.json": json.dumps({"name": "undine", "format": 2})}, "format 2")
    assert g.cli("publish", str(g.d), "--yes") == 1
    out = capsys.readouterr().out
    assert "says format 2, this Undine reads format 1 (made by a newer Undine?)" in out
    assert "an index starts with" not in out and g.runs == 0


# ------------------------------------------------------------------ without GitHub


def _file_world(tmp_path, monkeypatch):
    from undine.checks import pkgcheck
    w = World(tmp_path)
    w.default()
    Net(monkeypatch)
    store, prj, d = _library(tmp_path)
    _manifest(d, _basic(repository=str(prj.path)))
    _release(prj, tag="v1.0.0")
    monkeypatch.setattr(pkgcheck, "run", _runner(_clean))
    monkeypatch.setattr(publish, "find_gh", lambda: None)
    served: dict[str, bytes] = {}
    monkeypatch.setattr(publish, "fetch_url", lambda url, *a, **k: served.get(url))
    return w, store, prj, d, served


def test_publish_to_a_file_index_without_gh_pushes_the_branch_and_prints_where(tmp_path, monkeypatch, capsys):
    w, store, prj, d, served = _file_world(tmp_path, monkeypatch)
    url = "https://example.org/reports/analog_ip-1.0.0.json"
    report = prj.path / ".undine" / "check" / "analog_ip-1.0.0" / checkreport.FILE
    assert _cli(store, "publish", str(d), "--yes") == 1                     # not on GitHub, no --check-url
    out = capsys.readouterr().out
    assert f"error: the line links the report by an https URL, and {prj.path} is not on GitHub: upload the check " \
           f"report ({report}, which pkg check writes) where it is served over https without a login, and give " \
           "--check-url URL" in out
    assert not report.exists()                               # refused before pkg check ran
    assert _cli(store, "check", str(d)) == 0
    capsys.readouterr()
    data = report.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    assert _cli(store, "publish", str(d), "--check-url", url, "--yes") == 1
    assert f"error: --check-url {url}: nothing there (HTTP 404): upload " in capsys.readouterr().out
    served[url] = data + b" "
    assert _cli(store, "publish", str(d), "--check-url", url, "--yes") == 1
    assert f"serves sha256 {hashlib.sha256(data + b' ').hexdigest()}, the report " in capsys.readouterr().out
    assert _cli(store, "publish", str(d), "--check-url", "http://example.org/r.json", "--yes") == 1
    assert "error: --check-url: check url 'http://example.org/r.json' is not an https URL" in capsys.readouterr().out
    assert _branches(w.index) == ""
    served[url] = data
    assert _cli(store, "publish", str(d), "--check-url", url, "--yes") == 0
    out = capsys.readouterr().out
    assert f"pushed {BRANCH} to {w.index}\nopen a pull request from {BRANCH} into {_default_branch(w.index)} of " \
           f"{w.index}" in out
    assert out.count(f"pushed {BRANCH} to {w.index}") == 1
    line = ix.parse_line(_file(w.index, BRANCH).decode().strip(), "x")
    assert line.check == {"url": url, "sha256": sha} and line.git == str(prj.path)


# ------------------------------------------------------------------ pkg yank


def _yank_world(tmp_path, monkeypatch):
    w = World(tmp_path)
    net = Net(monkeypatch)
    net.add(INDEX_GH, w.index)
    gh = FakeGh(tmp_path, monkeypatch, permission="WRITE")
    gh.set(repos={INDEX_SLUG: str(w.index)})
    old = (json.dumps(_line(vers="1.0.0"), separators=(", ", ": ")) + "\r\n"
           + json.dumps(_line(vers="2.0.0", yanked=True)))                   # a CRLF line, no final newline
    _commit(w.index, {"an/al/analog_ip.jsonl": old}, "two versions")
    store, _ = _project(tmp_path)
    return w, gh, store, old.encode()


def test_yank_rewrites_the_line_on_a_branch_and_opens_a_pr(tmp_path, monkeypatch, capsys):
    w, gh, store, old = _yank_world(tmp_path, monkeypatch)
    assert _cli(store, "yank", "analog_ip@1.0.0", "--reason", "@alice broke it ![x](http://e.org/x.png)",
                "--yes") == 0
    out = capsys.readouterr().out
    assert _file(w.index, "undine/yank/analog_ip-1.0.0") == ix.yank_rewrite(old, "analog_ip", "1.0.0")
    assert b"\r\n" in _file(w.index, "undine/yank/analog_ip-1.0.0")
    create = gh.log()[-1]
    assert create[create.index("--title") + 1] == "yank analog_ip 1.0.0"
    body = gh.pr_body(1)
    assert "Reason: `@alice broke it ![x](http://e.org/x.png)`" in body and "Requested by `me`" in body
    assert "resolution skips a yanked version" in body and '"yanked":true' in body
    assert "opened https://github.com/kadomoto-lab/undine-index/pull/1" in out
    assert _cli(store, "yank", "analog_ip@2.0.0", "--undo", "--yes") == 0
    capsys.readouterr()
    assert ix.parse_file(_file(w.index, "undine/unyank/analog_ip-2.0.0"), "analog_ip", "x")[0].yanked is False
    assert gh.log()[-1][gh.log()[-1].index("--title") + 1] == "unyank analog_ip 2.0.0"
    for argv, said in ((["analog_ip@2.0.0"], "error: analog_ip 2.0.0 is yanked already"),
                       (["analog_ip@1.0.0", "--undo"], "error: analog_ip 1.0.0 is not yanked already"),
                       (["analog_ip@3.0.0"], "no line for analog_ip 3.0.0: only a listed version is yanked"),
                       (["nopkg@1.0.0"], "error: undine lists no package nopkg"),
                       (["analog_ip"], "error: analog_ip: give NAME@VERSION, e.g. analog_ip@1.2.0 (an exact version)"),
                       (["analog_ip@^1"], "error: analog_ip@^1: give NAME@VERSION")):
        n = len(gh.writes())
        assert _cli(store, "yank", *argv, "--yes") == 1
        assert said in capsys.readouterr().out, argv
        assert len(gh.writes()) == n


def test_yank_dry_run_prints_the_body_and_writes_nothing(tmp_path, monkeypatch, capsys):
    w, gh, store, old = _yank_world(tmp_path, monkeypatch)
    assert _cli(store, "yank", "analog_ip@1.0.0", "--dry-run") == 0
    out = capsys.readouterr().out
    assert f"would run: git push {INDEX_GH} " in out and "would run: gh pr create -R kadomoto-lab/undine-index" in out
    assert "--- pull request body ---" in out and gh.writes() == [] and _branches(w.index) == ""


def test_yank_again_after_an_unyank_replaces_the_merged_branch_with_a_lease(tmp_path, monkeypatch, capsys):
    w, gh, store, old = _yank_world(tmp_path, monkeypatch)
    yank, unyank = "undine/yank/analog_ip-1.0.0", "undine/unyank/analog_ip-1.0.0"

    def merge(branch):
        _git(w.index, "merge", "-q", "--ff-only", branch)
        st = gh.load()
        for p in st["prs"]:
            p["state"] = "merged"
        gh.save()
    assert _cli(store, "yank", "analog_ip@1.0.0", "--yes") == 0
    merge(yank)
    assert _cli(store, "yank", "analog_ip@1.0.0", "--undo", "--yes") == 0
    merge(unyank)
    first = _git(w.index, "rev-parse", yank)
    capsys.readouterr()
    assert _cli(store, "yank", "analog_ip@1.0.0", "--yes") == 0              # both branches left in place
    out = capsys.readouterr().out
    assert f"will run: git push --force-with-lease=refs/heads/{yank}:{first} {INDEX_GH} " in out
    assert "over the merged branch of that name there" in out and "opened https://github.com/" in out
    assert _git(w.index, "rev-parse", f"{yank}^") == _git(w.index, "rev-parse", "HEAD") != first
    assert _file(w.index, yank) == ix.yank_rewrite(_file(w.index, _default_branch(w.index)), "analog_ip", "1.0.0")
    assert [a[:2] for a in gh.writes()] == [["pr", "create"]] * 3


# ------------------------------------------------------------------ the parts


def test_append_line_keeps_every_byte_and_refuses_a_listed_version():
    line = ix.parse_line(json.dumps(_line(vers="1.0.0")), "x", "u")
    assert ix.append_line(None, line) == ix.line_text(line).encode() + b"\n"
    old = json.dumps(_line(), separators=(", ", ": ")).encode() + b"\r\n" + json.dumps(_line(vers="0.9.1")).encode()
    got = ix.append_line(old, line)
    assert got == old + b"\n" + ix.line_text(line).encode() + b"\n"
    with pytest.raises(ix.IndexReadError, match="analog_ip 0.9.0 is listed already: a version is never replaced"):
        ix.append_line(got, ix.parse_line(json.dumps(_line()), "x", "u"))
    with pytest.raises(ix.IndexReadError, match="a line for analog_ip in the file of other"):
        ix.append_line(old, ix.parse_line(json.dumps(_line(name="other")), "x", "u"))


def test_name_rule_reserves_names_and_refuses_one_too_close_from_another_repository(tmp_path):
    w = World(tmp_path)
    w.append(_line(name="analogip", git="https://github.com/a/analogip.git"))
    idx = ix.Index(str(w.index))
    idx.update()
    assert ix.name_problem("devices", PKG_GH, idx)[0].startswith("devices is reserved (Xschem's devices library)")
    assert "is reserved (the PDK family sky130)" in ix.name_problem("sky130", PKG_GH, idx)[0]
    assert ix.name_problem("analog_ip", PKG_GH, idx)[0].startswith("analog_ip is too close to analogip")
    assert ix.name_problem("analog_ip", "https://github.com/a/analogip.git", idx) == (None, [])
    assert ix.name_problem("bias", PKG_GH, idx) == (None, [])
    assert ix.name_problem("analogip", PKG_GH, idx) == (None, [
        f"the repository changed: analogip 0.9.0 comes from https://github.com/a/analogip.git, this version from "
        f"{PKG_GH}"])


def test_pr_summary_sets_the_publishers_text_as_code_and_keeps_the_link_when_cut():
    evil = "@someone ![x](http://evil.example/x.png) <img src=x> `tick`"
    drc = {"state": "done", "applies": True, "passed": True, "counted": 0, "total": 3, "deck": "sky130A_mr.drc",
           "waived": [{"rule": "m1.2", "reason": evil, "count": 3, "counts": {}, "matched": True}]}
    lvs = {"state": "done", "applies": True, "passed": False, "match": False, "errors": ["net a|b differs"]}
    cells = {f"c{i}": {"exported": True, "views": ["schematic", "symbol", "layout"], "drc": drc, "lvs": lvs,
                       "symbol": {"state": "done", "applies": True, "passed": True},
                       "netlist": {"state": "not_run", "applies": True, "passed": False},
                       "specs": {"state": "done", "applies": True, "passed": True,
                                 "results": [{"id": "gain", "status": "met", "value": 41.2, "margin": 1.2}]}}
             for i in range(200)}
    report = {"package": {"name": "analog_ip", "version": "1.0.0", "repository": PKG_GH, "tag": "v1.0.0",
                          "commit": "c" * 40, "tree": "sha256:" + "d" * 64},
              "pdk": {"family": "sky130", "variants": ["sky130A"], "built_with": "e" * 40},
              "license": {"expression": "Apache-2.0"}, "files": {"count": 3, "bytes": 10},
              "publisher_project": {"name": "p", "lib": "analog_ip"}, "cells": cells,
              "semver": {"state": "first", "why": "no previous version"},
              "code": {"blocks": [{"cell": "c0", "file": "c0.sch", "where": "c0.sch", "kind": "control", "line": 3,
                                   "text": "shell " + evil, "refused": True, "why": "runs a program"}], "rtl": []},
              "warnings": [{"check": "drc", "cell": "c1", "message": evil}]}
    check = {"url": ASSET, "sha256": "f" * 64}
    body = checkreport.summary(report, check, warnings=["the repository changed"])
    assert f"Check report: [undine-check.json]({ASSET}), SHA-256 `{'f' * 64}`." in body
    assert "- `c0`: `m1.2` (3): `@someone ![x](http://evil.example/x.png) <img src=x> 'tick'`" in body
    assert "| `c0` | yes | passed | not_run | passed (0 of 3 counted), deck `sky130A_mr.drc` | failed: `net a\\|b " \
           "differs` | 1/1 met |" in body
    assert "- publish: `the repository changed`" in body and "runs a program" in body
    outside = re.sub(r"`[^`]*`", "", body)                   # what Markdown would act on: nothing of the publisher's
    assert "@someone" not in outside and "![x]" not in outside and "<img" not in outside
    cut = checkreport.summary(report, check, limit=4000)
    assert len(cut) < 4500 and f"SHA-256 `{'f' * 64}`" in cut and "more lines: see the report" in cut
    assert "/home/" not in body


def test_pr_summary_sets_every_report_value_as_code_or_a_number_and_encodes_the_link():
    evil = "![x](https://evil.example/t.png) @someone"
    report = {"package": {"name": "analog_ip", "version": "1.0.0"}, "files": {"count": evil, "bytes": True},
              "cells": {"top": {"exported": True,
                                "symbol": {"applies": True, "state": "<img src=https://evil.example/p>"},
                                "netlist": {"applies": True, "state": "error"},
                                "drc": {"applies": True, "state": "done", "passed": True, "counted": "@a",
                                        "total": 3, "waived": [{"rule": "r", "count": "@team", "reason": "x"}]}}},
              "code": {"blocks": [{"cell": "top", "file": "t.sch", "line": "@b", "kind": "k", "text": "t",
                                   "refused": True, "why": "w"}], "rtl": []}}
    check = {"url": "https://h.example/a)![t](https://evil.example/i.png) [x]<y>", "sha256": "f" * 64}
    body = checkreport.summary(report, check)
    assert "| files | - files, - bytes |" in body
    assert "| `top` | yes | other | error | passed (- of 3 counted) |" in body
    assert "- `top`: `r` (-): `x`" in body and "line - (`k`)" in body
    assert "Check report: [undine-check.json](https://h.example/a%29!%5Bt%5D%28https://evil.example/i.png%29%20%5Bx" \
           "%5D%3Cy%3E), SHA-256 `" in body
    outside = re.sub(r"`[^`]*`", "", body)
    assert "@" not in outside and "<img" not in outside and "![" not in outside.replace("![t]", "")
    assert "](https://evil" not in outside


def test_fetch_url_reads_https_only_and_says_nothing_there_for_404_and_410(monkeypatch):
    import io
    import urllib.error
    import urllib.request
    calls = []

    class Opener:
        def __init__(self, result):
            self.result = result

        def open(self, req, timeout):
            calls.append(req.full_url)
            if isinstance(self.result, Exception):
                raise self.result
            return io.BytesIO(self.result)

    def opener(result):
        monkeypatch.setattr(urllib.request, "build_opener", lambda *h: Opener(result))
    url = "https://example.org/r.json"
    for code in (404, 410):
        opener(urllib.error.HTTPError(url, code, "Not Found", {}, None))
        assert publish.fetch_url(url) is None
    opener(urllib.error.HTTPError(url, 500, "Server Error", {}, None))
    with pytest.raises(publish.PublishError, match=r"^https://example.org/r.json: HTTP 500 Server Error$"):
        publish.fetch_url(url)
    opener(urllib.error.URLError("no route"))
    with pytest.raises(publish.PublishError, match=r"r.json: cannot be read \(no route\)$"):
        publish.fetch_url(url)
    opener(b"x" * 11)
    with pytest.raises(publish.PublishError, match=r"r.json: more than 10 bytes: not a check report$"):
        publish.fetch_url(url, limit=10)
    opener(b"x" * 10)
    assert publish.fetch_url(url, limit=10) == b"x" * 10
    n = len(calls)
    with pytest.raises(publish.PublishError, match=r"^http://example.org/r.json: not an https URL$"):
        publish.fetch_url("http://example.org/r.json")
    assert len(calls) == n                                   # refused before any request
    req = urllib.request.Request(url)
    with pytest.raises(publish.PublishError, match=r"r.json redirects to http://example.org/x, which is not https"):
        publish._HttpsOnly().redirect_request(req, None, 302, "Found", {}, "http://example.org/x")
    assert publish._HttpsOnly().redirect_request(req, None, 302, "Found", {}, "https://example.org/x").full_url == \
        "https://example.org/x"


def test_no_agent_tool_call_or_http_route_reaches_publish_or_yank():
    from undine.agents import agent_tools as T
    names = [t["name"] for t in T.TOOLS] + list(T.BY_NAME)
    assert names and not [n for n in names if "publish" in n.lower() or "yank" in n.lower()]
    for f in [*sorted((SRC / "agents").glob("*.py")), *sorted((SRC / "server").glob("*.py")), SRC / "client.py"]:
        text = f.read_text()
        assert not re.search(r"\bpublish\b|\byank\b|pkgcli", text), f.name
    from undine.agents.client import Undine
    assert not [m for m in dir(Undine) if "publish" in m.lower() or "yank" in m.lower()]
