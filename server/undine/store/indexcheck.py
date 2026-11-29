"""The index's own CI (docs/design/packages.md, Publishing, last paragraph): `pkg index check` over a git checkout of
a package index, the lines a pull request adds or yanks (`--base REV`), or every line (`--all`). It repeats what needs
no PDK; DRC and LVS stay the publisher's (Decisions 9).

What a pull request may change: package files only (`config.json`, anything under `.github/`, a `.jsonl` file that is
not where its package lives, a deleted or type-changed package file are problems; any other path is a warning, for the
reviewer). In a package file every line of the base stays, byte for byte, except the `yanked` value of a version as
`index.yank_rewrite` writes it; what follows is new lines, each exactly as `index.line_text` writes it (no CR, no blank
line, no duplicated key), one per new version. So a yank PR changes nothing but `yanked`, and its line needs no fetch.

Each new line (check_line) must:
    - be canonical (line_text) and not yanked; name no reserved name, nor one too close to a listed package of another
      repository (index.name_problem); come from the repository the package's newest listed version names (a new
      repository is a takeover until the index's owner says otherwise);
    - name URLs a consumer can fetch: https with no user or password (a local path only in a local index);
    - link a check report (`check`) that downloads (https only, redirects too, at most 16 MiB) and passes
      checkreport.verify (its SHA-256, kind, format, name, version, commit and tree), with the line's subdir,
      repository and pdk.built_with;
    - have its report's tag (v<version> or <name>-v<version>) served by `git` at `commit`;
    - have the tree a consumer computes (pkgsource.tree: the include set at `commit`) hash to `tree`, of `size` bytes;
    - agree with the manifest at that commit as `pkg pack` writes a line from it (pkgsource.line_for);
    - resolve its dependencies on this index from its lines at HEAD (another index's: a warning, not checked here);
    - have the code blocks and RTL files trust.listing finds in the tree (with a PDK root that does not exist: the
      rule only resolves paths) listed in the report, the ones the trust rule refuses shown as warnings.

Every file is read from git's objects at the commits named, never from the working tree. Every text a package, a line
or a report supplies is _safe() before it is printed: control characters become spaces and it is cut.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import re
import shutil
import tempfile
import types
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from undine.store import cas, checkreport, gitsrc, pkgsource
from undine.store import index as ix
from undine.store import manifest as mf

FORMAT = 1
KIND = "undine-index-check"
CONFIG = "config.json"
REPORT_MAX = checkreport.REPORT_MAX             # bytes of a check report the CI downloads: what a consumer reads
VIRTUAL_PDK = Path("/undine-index-check/pdk")  # the PDK root the code listing is judged against: never read
TEXT_MAX = 300
LISTED = 20                                    # refused code shown per line; the rest is counted
_ZERO = re.compile(r"^(0{40}|0{64})$")         # GitHub's `before` of a first push: no commit
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f  ]")
_PLACEHOLDER = re.compile(r"<[a-z ]+>|^~")      # what checkreport.build writes for a machine path
_KINDS = {"120000": "a symbolic link", "160000": "a submodule", "100755": "an executable file", "040000": "a directory"}


class IndexCheckError(Exception):
    """The directory cannot be checked at all: not the top of a git checkout of an index (config.json format 1 at
    HEAD), a --base that is no commit here, or neither --base nor --all."""


class ReportFetchError(Exception):
    """The report at check.url could not be downloaded: not https, a redirect off https, too big, nothing there, an
    HTTP or network error."""


Fetch = Callable[[str], bytes]


def _safe(text, limit: int = TEXT_MAX) -> str:
    """A text a package, a line or a report supplies, fit for one line of a log: control characters (line breaks
    among them) as spaces, `##[` broken (_no_command), cut at `limit` characters."""
    s = _no_command(_CONTROL.sub(" ", str(text)))
    return s if len(s) <= limit else s[: limit - 3] + "..."


_LEGACY_COMMAND = re.compile(r"#(?=#\[)")


def _no_command(line: str) -> str:
    """`line` with every `##[` written `# #[`: the GitHub Actions runner runs the legacy workflow command `##[cmd]`
    found anywhere in a log line (`##[error]`, `##[add-mask]`, `##[stop-commands]`), not only at its start."""
    return _LEGACY_COMMAND.sub("# ", line)


# ------------------------------------------------------------------ results


@dataclass
class _Findings:
    warnings: list[dict] = field(default_factory=list)
    problems: list[dict] = field(default_factory=list)

    def problem(self, check: str, message: str) -> None:
        self.problems.append({"check": check, "message": _safe(message, 2000)})

    def warn(self, check: str, message: str) -> None:
        self.warnings.append({"check": check, "message": _safe(message, 2000)})


@dataclass
class FileResult(_Findings):
    path: str = ""
    status: str = "unchanged"                  # added | modified | deleted | type | unchanged

    def as_json(self) -> dict:
        return {"path": self.path, "status": self.status, "warnings": self.warnings, "problems": self.problems}


@dataclass
class LineResult(_Findings):
    path: str = ""
    line: int = 0
    name: str = ""
    vers: str = ""
    change: str = "added"                      # added | yanked | unyanked | listed
    git: str = ""
    commit: str = ""
    yanked: bool = False
    tag: str | None = None
    tree: dict = field(default_factory=dict)   # {line, got}
    size: dict = field(default_factory=dict)   # {line, got}
    report: dict | None = None                 # {url, sha256, got, passed}
    code: dict | None = None                   # {blocks, rtl, refused, refused_items}

    @property
    def passed(self) -> bool:
        return not self.problems

    def as_json(self) -> dict:
        return {"path": self.path, "line": self.line, "name": self.name, "vers": self.vers, "change": self.change,
                "git": self.git, "commit": self.commit, "yanked": self.yanked, "tag": self.tag, "tree": self.tree,
                "size": self.size, "report": self.report, "code": self.code, "warnings": self.warnings,
                "problems": self.problems, "passed": self.passed}


@dataclass
class Result(_Findings):
    top: str = ""
    url: str = ""
    head: str = ""
    base: str | None = None                    # the merge base the changes are taken from (None: from nothing)
    mode: str = "changes"                      # changes | all
    files: list[FileResult] = field(default_factory=list)
    lines: list[LineResult] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.problems and all(not f.problems for f in self.files) and all(x.passed for x in self.lines)

    def count(self) -> int:
        return len(self.problems) + sum(len(f.problems) for f in self.files) + sum(len(x.problems)
                                                                                  for x in self.lines)

    def as_json(self) -> dict:
        return {"format": FORMAT, "kind": KIND,
                "index": {"url": self.url, "head": self.head, "base": self.base, "mode": self.mode},
                "files": [f.as_json() for f in self.files], "lines": [x.as_json() for x in self.lines],
                "warnings": self.warnings, "problems": self.problems, "passed": self.passed}


# ------------------------------------------------------------------ the checkout


@dataclass
class Checkout:
    top: Path
    head: str

    def git(self, *args: str, input: bytes | None = None) -> bytes:
        return gitsrc._run(None, "-C", str(self.top), *args, input=input)

    def read(self, rev: str | None, path: str) -> bytes | None:
        """The blob at `path` of commit `rev` (None: the empty tree), None when there is none."""
        if rev is None:
            return None
        try:
            return self.git("cat-file", "blob", f"{rev}:{path}")
        except gitsrc.GitSourceError:
            return None

    def entries(self, rev: str | None) -> dict[str, tuple[str, str]]:
        """{path: (mode, object id)} of every entry of commit `rev` (None: none)."""
        if rev is None:
            return {}
        out: dict[str, tuple[str, str]] = {}
        for e in self.git("ls-tree", "-r", "-z", "--full-tree", rev).split(b"\0"):
            if not e:
                continue
            meta, _, path = e.partition(b"\t")
            mode, _, rest = meta.decode().partition(" ")
            out[path.decode("utf-8", "surrogateescape")] = (mode, rest.partition(" ")[2])
        return out


def open_checkout(d: Path) -> Checkout:
    """The checkout at `d`, which must be the top of a git working tree whose HEAD holds an index's config.json of
    format 1."""
    d = Path(d)
    try:
        out = pkgsource._git(d, "rev-parse", "--show-toplevel")
    except gitsrc.GitSourceError as e:
        raise IndexCheckError(f"{d}: not a git checkout ({e}): give the directory of a clone of the index") from None
    if not out or Path(out).resolve() != d.resolve():
        raise IndexCheckError(f"{d}: not the top of its git checkout ({out}): give the index clone's own directory")
    top = Path(out)
    head = pkgsource._rev(top, "HEAD")
    if head is None:
        raise IndexCheckError(f"{d}: the checkout has no commit")
    co = Checkout(top, head)
    cfg = co.read(head, CONFIG)
    try:
        fmt = json.loads(cfg).get("format") if cfg is not None else None
    except (ValueError, UnicodeDecodeError, AttributeError, RecursionError):
        fmt = None
    if fmt != ix.FORMAT:
        raise IndexCheckError(f"index {d}: its config.json says format {fmt!r}, this Undine reads format {ix.FORMAT}"
                              + (" (made by a newer Undine?)" if isinstance(fmt, int) and fmt > ix.FORMAT
                                 else ": is it a package index?"))
    return co


def merge_base(co: Checkout, base: str) -> str | None:
    """The commit the changes are taken from: the merge base of `base` and HEAD. None (every file new) for an all-zero
    id, GitHub's `before` of a first push or a new branch: run() then takes config.json and .github/ as there."""
    if _ZERO.match(base):
        return None
    rev = pkgsource._rev(co.top, base)
    if rev is None:
        raise IndexCheckError(f"--base {base} is not a commit here: fetch it (actions/checkout with fetch-depth: 0)")
    try:
        return co.git("merge-base", rev, co.head).decode().strip()
    except gitsrc.GitSourceError:
        raise IndexCheckError(f"--base {base} has no history in common with HEAD") from None


def changes(co: Checkout, mb: str | None) -> list[tuple[str, str]]:
    """(status letter, path) of every path that differs between `mb` (None: nothing) and HEAD, renames as a delete
    and an add."""
    frm = mb or co.git("hash-object", "-t", "tree", "--stdin", input=b"").decode().strip()
    out = co.git("diff", "--no-renames", "--no-ext-diff", "--no-textconv", "--name-status", "-z", frm, co.head)
    parts = out.split(b"\0")
    pairs = []
    for i in range(0, len(parts) - 1, 2):
        if parts[i]:
            pairs.append((parts[i].decode()[:1], parts[i + 1].decode("utf-8", "surrogateescape")))
    return pairs


class Listed:
    """What the index lists at one commit, read as index.name_problem reads an Index (versions, names)."""

    def __init__(self, co: Checkout, rev: str | None, url: str):
        self.co, self.rev, self.url = co, rev, url
        self._files: dict[str, list[ix.Line]] = {}
        self._names: list[str] | None = None

    def versions(self, name: str) -> list[ix.Line]:
        if name not in self._files:
            data = self.co.read(self.rev, ix.rel_path(name))
            try:
                self._files[name] = [] if data is None else ix.parse_file(data, name, ix.rel_path(name), self.url)
            except ix.IndexReadError:
                self._files[name] = []
        return self._files[name]

    def names(self) -> list[str]:
        if self._names is None:
            self._names = sorted(n for p in self.co.entries(self.rev) if (n := _package_of(p)))
        return self._names


def _package_of(path: str) -> str | None:
    """The package whose file `path` is, None when it is none."""
    if not path.endswith(".jsonl"):
        return None
    stem = path.rsplit("/", 1)[-1][: -len(".jsonl")]
    return stem if mf.NAME.match(stem) and ix.rel_path(stem) == path else None


# ------------------------------------------------------------------ what a pull request changed


@dataclass
class Added:
    """A line to check: its number in the file at HEAD, the line, its text and what the PR did to it."""
    lineno: int
    line: ix.Line
    raw: str | None
    change: str


def _path_rule(f: FileResult, path: str, changed: bool) -> str | None:
    """The package a path is the file of, else None, after its findings: config.json changed, anything under .github/
    changed, a .jsonl file that is no package's are problems; any other path changed a warning."""
    if path == CONFIG:
        if changed:
            f.problem("path", f"{path} is the index's own: a pull request adds or yanks package lines only")
        return None
    if path.startswith(".github/"):
        if changed:
            f.problem("path", f"{_safe(path)}: the index's CI and settings change only by the index's owner, in a pull "
                              "request of its own that a person reviews (this check runs that pull request's copy)")
        return None
    if path.endswith(".jsonl"):
        stem = path.rsplit("/", 1)[-1][: -len(".jsonl")]
        if not mf.NAME.match(stem):
            f.problem("path", f"{_safe(path)}: {_safe(stem)!r} is not a package name ({mf._NAME_FIX}): the index would "
                              "never read it")
            return None
        if ix.rel_path(stem) != path:
            f.problem("path", f"{_safe(path)} is not where a package of that name lives ({ix.rel_path(stem)}): the "
                              "index would never read it")
            return None
        return stem
    if changed:
        f.warn("path", f"{_safe(path)}: not a package file: not checked; the reviewer reads it")
    return None


def _first_difference(a: bytes, b: bytes) -> int:
    """The number of the first line where `a` and `b` differ."""
    i = next((k for k in range(min(len(a), len(b))) if a[k] != b[k]), min(len(a), len(b)))
    return a[:i].count(b"\n") + 1


def _numbers(data: bytes, name: str) -> dict[str, int]:
    """{version: line number} of a package file that parses."""
    out: dict[str, int] = {}
    for n, raw in enumerate(ix._lines(data.decode("utf-8", errors="replace")), 1):
        if raw.strip():
            try:
                out.setdefault(str(ix.parse_line(raw, "").vers), n)
            except ix.IndexReadError:
                pass
    return out


def package_change(f: FileResult, name: str, before: bytes, after: bytes, url: str) -> list[Added]:
    """The lines a change of package file `f.path` from `before` (b"" for a new file) to `after` adds or yanks, after
    the rule a pull request follows (the module's docstring); what breaks it is a problem of `f`."""
    path = f.path
    try:
        old = ix.parse_file(before, name, f"{path} (at the base)", url) if before else []
    except ix.IndexReadError as e:
        f.problem("base", f"the base's {path} does not read ({e}): it is fixed by the index's owner first, in a pull "
                          "request of its own")
        return []
    try:
        new = ix.parse_file(after, name, path, url)
    except ix.IndexReadError as e:
        f.problem("lines", str(e))
        return []
    now = {x.vers: x for x in new}
    gone = [x for x in old if x.vers not in now]
    if gone:
        f.problem("lines", f"{path}: {', '.join(str(x.vers) for x in gone)} removed: an index keeps every version "
                           "(`pkg yank` marks one yanked)")
        return []
    expect = before
    flipped = []
    numbers = _numbers(before, name) if before else {}
    for x in sorted(old, key=lambda x: numbers.get(str(x.vers), 0)):
        if now[x.vers].yanked != x.yanked:
            try:
                expect = ix.yank_rewrite(expect, name, x.vers, yanked=now[x.vers].yanked, where=path)
            except ix.IndexReadError as e:
                f.problem("lines", f"{path}: {x.label}: cannot be yanked as `pkg yank` does ({e})")
                return []
            flipped.append(now[x.vers])
    if after != expect and expect and not expect.endswith(b"\n"):
        expect += b"\n"                     # a base with no final newline: a line follows it after one
    if not after.startswith(expect):
        f.problem("lines", f"{path}:{_first_difference(after, expect)}: an existing line changed beyond its yanked "
                           "value (or moved, or was removed): a line is never rewritten except `yanked`, as `pkg "
                           "yank` writes it")
        return []
    out: list[Added] = []
    at = _numbers(after, name)
    for line in flipped:
        out.append(Added(at.get(str(line.vers), 0), line, None, "yanked" if line.yanked else "unyanked"))
    tail = after[len(expect):]
    if tail and not tail.endswith(b"\n"):
        f.problem("lines", f"{path}: the file does not end in a newline: each line ends in one")
    first = expect.count(b"\n") + 1
    pieces = tail.split(b"\n") if tail else []
    if tail.endswith(b"\n"):
        pieces.pop()
    for k, raw in enumerate(pieces):
        n = first + k
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            f.problem("lines", f"{path}:{n}: not UTF-8")
            continue
        if not text.strip():
            f.problem("lines", f"{path}:{n}: a blank line: an added line is one version's, as `pkg publish` writes it")
            continue
        if "\r" in text:
            f.problem("lines", f"{path}:{n}: a CR: lines end in \\n alone, as `pkg publish` writes them")
            text = text.replace("\r", "")
        try:
            line = ix.parse_line(text, f"{path}:{n}", url)
        except ix.IndexReadError as e:
            f.problem("lines", str(e))
            continue
        out.append(Added(n, now.get(line.vers, line), text, "added"))
    return out


# ------------------------------------------------------------------ one line


def fetch_report(url: str) -> bytes:
    """The bytes an anonymous https GET of `url` gives (publish.fetch_url: https only, redirects too, at most
    REPORT_MAX); ReportFetchError otherwise, or when nothing is there (404, 410)."""
    from undine.store import publish
    if (why := ix.check_problem({"url": url, "sha256": "0" * 64})) is not None:
        raise ReportFetchError(f"the check {why}")
    try:
        data = publish.fetch_url(url, REPORT_MAX, timeout=60.0)
    except publish.PublishError as e:
        raise ReportFetchError(str(e)) from None
    if data is None:
        raise ReportFetchError("nothing there (HTTP 404 or 410)")
    return data


def url_problem(url: str, index_url: str) -> str | None:
    """Why `url` (a line's git, or a dependency's index) cannot stand in the index at `index_url`, else None: a local
    path unless the index is local too; a user or password; in an index that is not local, a scheme other than https
    (a consumer fetches anonymously, with no key)."""
    from undine.store import publish
    local = publish._local(index_url)
    if publish._local(url):
        return None if local else "a local path: a consumer of the index cannot fetch it"
    if publish._userinfo(url):
        return "holds a user or password: the line is public"
    if local:
        return None
    if "://" not in url:
        return "an scp-style ssh URL: a consumer without keys cannot fetch it: give the https URL"
    scheme = url.split("://", 1)[0].lower()
    if scheme != "https":
        return f"a {scheme}:// URL, not https: a consumer fetches anonymously over https"
    return None


def _source(line: ix.Line, m: mf.Manifest):
    """A pkgsource.Src standing for the line's release, for pkgsource.line_for."""
    prj = types.SimpleNamespace(name=f"{line.git} @ {line.commit[:12]}", meta={})
    lib = types.SimpleNamespace(name=line.subdir or ".")
    return pkgsource.Src(prj, lib, None, line.subdir, m)


def _no_nicknames(r: LineResult, line: ix.Line, m: mf.Manifest, url: str) -> mf.Manifest:
    """The manifest with each dependency's index nickname replaced, so line_for needs no configuration: `undine` is
    the default index; any other is the publisher's own (a warning), taken as the line names it."""
    deps = {}
    by_local = {d.local: d for d in line.deps}
    for local, d in m.dependencies.items():
        if isinstance(d, mf.IndexDep) and d.index and not ix.is_url(d.index):
            if d.index == ix.DEFAULT:
                d = dataclasses.replace(d, index=ix.DEFAULT_URL)
            else:
                r.warn("manifest", f"dependencies.{local}: index nickname {d.index!r} is the publisher's: not "
                                   "compared with the line")
                got = by_local.get(local)
                d = dataclasses.replace(d, index=(got.index if got is not None and got.index else url))
        deps[local] = d
    return dataclasses.replace(m, dependencies=deps)


def manifest_mismatches(line: ix.Line, expected: ix.Line) -> list[str]:
    """How `line` differs from the line `pkg pack` writes from the manifest at its commit (`expected`), key by key."""
    a, b = ix.line_dict(line), ix.line_dict(expected)
    out = []
    for key in ("name", "vers", "git", "pdk", "deps", "exports", "license", "description"):
        x, y = a.get(key), b.get(key)
        if key == "deps":
            x, y = sorted(x or [], key=json.dumps), sorted(y or [], key=json.dumps)
        if x != y:
            what = "repository" if key == "git" else key
            out.append(f"{key}: the line says {json.dumps(x, ensure_ascii=False)}, the manifest's {what} makes it "
                       f"{json.dumps(y, ensure_ascii=False)}")
    return out


def listing_of(files: dict, pdk: dict | None) -> dict:
    """trust.listing of a tree installed into a temporary directory, judged against a PDK root that does not exist
    (VIRTUAL_PDK/<variant>, with the variant's profile's variables): `$PDK_ROOT/$PDK/...` passes as it does against
    a real PDK. Without `pdk`, no root and no variable."""
    from undine.pdks import pdkprofile
    from undine.store import trust
    allowed, env = [], {}
    if pdk and pdk.get("variants"):
        v = pdk["variants"][0]
        allowed, env = checkreport.pdk_env(VIRTUAL_PDK / v, v, pdkprofile.for_pdk(v, pdk.get("family")))
    tmp = Path(tempfile.mkdtemp(prefix="undine-index-check-"))
    try:
        cas.install(files, tmp / "pkg")
        return trust.listing(tmp / "pkg", allowed=allowed, env=env)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _ident(b: dict) -> tuple:
    return tuple(b.get(k) for k in ("file", "cell", "where", "kind", "line", "path"))


def _shown(i: tuple) -> str:
    file, cell, where, kind, line, path = i
    return _safe(" ".join(str(x) for x in (where if where != file else file, f"line {line}", kind,
                                             *([path] if path else []))), 200)


def compare_listing(theirs, ours: dict) -> tuple[list[str], list[str]]:
    """(problems, warnings): the report's code listing against this check's. Blocks compare by (file, cell, where,
    kind, line, path) and RTL files by path, as multisets: a block or file one lists and the other lacks is a problem.
    The texts are not compared (the report's are scrubbed of machine paths); a path the report scrubbed (a
    placeholder) that matches in the rest is a warning; another `refused` judgement (another PDK) is a warning."""
    if not (isinstance(theirs, dict) and isinstance(theirs.get("blocks"), list)
            and isinstance(theirs.get("rtl"), list)):
        return ["the report has no code listing (code: {blocks, rtl})"], []
    problems, warnings = [], []
    tb = [b for b in theirs["blocks"] if isinstance(b, dict)]
    lack = Counter(_ident(b) for b in ours["blocks"]) - Counter(_ident(b) for b in tb)
    extra = Counter(_ident(b) for b in tb) - Counter(_ident(b) for b in ours["blocks"])
    scrubbed = 0
    for e in list(extra.elements()):
        if isinstance(e[5], str) and _PLACEHOLDER.search(e[5]):
            twin = next((x for x in lack if lack[x] > 0 and x[:5] == e[:5]), None)
            if twin is not None:
                lack[twin] -= 1
                extra[e] -= 1
                scrubbed += 1
    lack, extra = +lack, +extra
    if scrubbed:
        warnings.append(f"{scrubbed} path(s) of the report's code listing are scrubbed (a machine path of the "
                        "publisher's): compared without them")
    for what, c in (("lacks", lack), ("lists", extra)):
        if c:
            n = sum(c.values())
            tail = "the tree has" if what == "lacks" else "the tree does not have"
            problems.append(f"the report's code listing {what} {n} block(s) {tail}, the first: "
                            f"{_shown(sorted(c, key=str)[0])}")
    rt = Counter(x.get("path") for x in theirs["rtl"] if isinstance(x, dict))
    ro = Counter(x["path"] for x in ours["rtl"])
    for what, c in (("lacks", ro - rt), ("lists", rt - ro)):
        if c:
            tail = "the tree has" if what == "lacks" else "the tree does not have"
            problems.append(f"the report's code listing {what} {sum(c.values())} RTL file(s) {tail}, the first: "
                            f"{_safe(sorted(c, key=str)[0], 200)}")
    if not problems:
        mine = Counter((_ident(b), bool(b.get("refused"))) for b in ours["blocks"])
        other = Counter((_ident(b), bool(b.get("refused"))) for b in tb)
        mine_r = Counter((x["path"], bool(x.get("refused"))) for x in ours["rtl"])
        other_r = Counter((x.get("path"), bool(x.get("refused"))) for x in theirs["rtl"] if isinstance(x, dict))
        n = sum((mine - other).values()) + sum((mine_r - other_r).values())
        if n and not scrubbed:
            warnings.append(f"{n} block(s) or RTL file(s) judged otherwise by the trust rule here than in the report "
                            "(another PDK root)")
    return problems, warnings


def _report_json(data: bytes) -> dict:
    try:
        rep = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return {}
    return rep if isinstance(rep, dict) else {}


def check_line(line: ix.Line, raw: str | None, *, lines: ix.Lines, url: str, change: str = "added",
               fetch: Fetch | None = None, path: str = "", lineno: int = 0) -> LineResult:
    """The checks of one line of the index at `url` (the module's docstring). `raw`: the line's text in the file
    (None: not compared with line_text); `lines(url, name)`: the index's lines at HEAD, for the dependencies; `fetch`:
    how the report is downloaded (default fetch_report, looked up when called). Always a result: what cannot be read
    is a problem of the line."""
    r = LineResult(path=path, line=lineno, name=line.name, vers=str(line.vers), change=change, git=_safe(line.git),
                   commit=line.commit, yanked=line.yanked, tree={"line": line.tree, "got": None},
                   size={"line": line.size, "got": None})
    try:
        _check_line(r, line, raw, lines=lines, url=url, fetch=fetch or fetch_report)
    except (ix.IndexReadError, ix.SolveError, pkgsource.PackageSourceError, gitsrc.GitSourceError, mf.ManifestError,
            cas.StoreError, ReportFetchError, OSError, ValueError, KeyError, TypeError, RecursionError) as e:
        r.problem("check", f"cannot be checked: {type(e).__name__}: {e}")
    return r


def _check_line(r: LineResult, line: ix.Line, raw: str | None, *, lines: ix.Lines, url: str, fetch: Fetch) -> None:
    from undine.pdks import compat
    from undine.pdks.pdk import family_of
    c12 = line.commit[:12]
    if raw is not None:
        try:
            text = ix.line_text(line)
        except ix.IndexReadError as e:
            text = None
            r.problem("line", str(e))
        if text is not None and text != raw:
            r.problem("line", "not written as pkg publish writes it (compact JSON, its keys in order, no duplicated "
                              "key): an added line is exactly `pkg pack`'s")
    if r.change == "added" and line.yanked:
        r.problem("yanked", "a new version is listed not yanked: yank it in another pull request")
    for what, u in [("git", line.git)] + [(f"deps.{d.local}.index", d.index) for d in line.deps if d.index]:
        if (why := url_problem(u, url)) is not None:
            r.problem("url", f"{what} {checkreport.public_url(u, u)}: {why}")
    fetchable = url_problem(line.git, url) is None       # nothing is fetched from a URL the line may not name
    # the report
    rep: dict = {}
    if line.check is None:
        r.problem("check", "no check: a line links its publisher's check report (`pkg publish` writes it)")
    else:
        r.report = {"url": _safe(line.check["url"], 2048), "sha256": line.check["sha256"], "got": None,
                    "passed": False}
        try:
            data = fetch(line.check["url"])
        except ReportFetchError as e:
            r.problem("report", f"cannot download {line.check['url']}: {e}")
        else:
            r.report["got"] = hashlib.sha256(data).hexdigest()
            bad = checkreport.verify(data, line, line.check["sha256"])
            for x in bad:
                r.problem("report", x)
            r.report["passed"] = not bad
            rep = _report_json(data)
            pkg = rep.get("package") if isinstance(rep.get("package"), dict) else {}
            if rep and pkg.get("subdir") != line.subdir:
                r.problem("report", f"the report is for subdir {pkg.get('subdir')!r}, the line names {line.subdir!r}")
            if rep and not _local_url(line.git) and pkg.get("repository") != line.git:
                r.problem("report", f"the report is for repository {pkg.get('repository')!r}, the line names "
                                    f"{line.git!r}")
            if rep and line.pdk is not None:
                rp = rep.get("pdk") if isinstance(rep.get("pdk"), dict) else {}
                if rp.get("built_with") != line.pdk.get("built_with"):
                    r.problem("report", f"the report was built with PDK {rp.get('built_with')!r}, the line names "
                                        f"{line.pdk.get('built_with')!r}")
    # the tag
    want = line.commit
    pkg = rep.get("package") if isinstance(rep.get("package"), dict) else {}
    tag = pkg.get("tag") if isinstance(pkg.get("tag"), str) else None
    if not fetchable:
        return
    if tag is not None:
        r.tag = _safe(tag, 200)
        if tag not in (f"v{line.vers}", f"{line.name}-v{line.vers}"):
            r.problem("tag", f"the report's tag {tag!r} is neither v{line.vers} nor {line.name}-v{line.vers}")
        else:
            try:
                got = pkgsource.served(line.git, tag)
            except pkgsource.PackageSourceError as e:
                got = None
                r.problem("tag", str(e))
            else:
                if got == line.commit:
                    want = tag
                else:
                    r.problem("tag", f"{line.git} serves {tag} at {got[:12] if got else 'no commit (no such tag)'}, "
                                     f"the line names {c12}: the tag moved or was not pushed")
    elif rep:
        r.problem("tag", "the report names no tag")
    # the tree, as a consumer computes it
    try:
        t = pkgsource.tree(line.git, line.commit, line.subdir, want)
    except (gitsrc.GitSourceError, mf.ManifestError, cas.StoreError) as e:
        r.problem("tree", f"cannot read {line.git} @ {c12}: {e}")
        return
    r.tree["got"], r.size["got"] = t.hash, t.size
    if t.hash != line.tree:
        r.problem("tree", f"the files at {c12} (subdir {line.subdir}) hash to {t.hash}, the line says {line.tree}")
    if line.size is not None and t.size != line.size:
        r.problem("size", f"the files at {c12} are {t.size} bytes, the line says {line.size}")
    # the manifest at that commit, as pkg pack writes the line from it
    entry = t.files.get(mf.MANIFEST)
    if entry is None:
        r.problem("manifest", f"{line.git} @ {c12}: no {mf.MANIFEST} (subdir {line.subdir}): a published package has "
                              "one")
    else:
        where = f"{line.git} @ {c12}: {mf.MANIFEST}"
        try:
            m = mf.parse(cas.object_path(entry[1]).read_bytes(), where, strict=True)
            mf.check_files(m, list(t.files), where, strict=True)
            expected = pkgsource.line_for(_source(line, _no_nicknames(r, line, m, url)), line.commit, t, url,
                                          line.check)
        except (mf.ManifestError, pkgsource.PackageSourceError, ix.IndexReadError) as e:
            r.problem("manifest", str(e))
        else:
            for x in manifest_mismatches(line, expected):
                r.problem("manifest", x)
    # the dependencies on this index, from its lines at HEAD
    own = [d for d in line.deps if d.index is None or same_url(d.index, url)]
    for d in line.deps:
        if d not in own:
            r.warn("deps", f"{d.text()} from {d.index}: another index: not checked here")
    if own:
        target = None
        if line.pdk and line.pdk.get("variants"):
            v = line.pdk["variants"][0]
            target = compat.Target(family_of(v), v, line.pdk.get("built_with"))

        def pdk_check(x: ix.Line) -> str | None:
            req = x.pdk_req()
            return None if req is None or target is None else compat.check(req, target)
        try:
            ix.solve([ix.Want(d.local, d.package, d.req, url, (line.label,)) for d in own], lines, pdk_check=pdk_check)
        except ix.SolveError as e:
            for p in e.problems:
                r.problem("deps", p.message)
    # the code listing
    ours = listing_of(t.files, line.pdk)
    refused = [b for b in ours["blocks"] if b["refused"]] + [x for x in ours["rtl"] if x["refused"]]
    r.code = {"blocks": len(ours["blocks"]), "rtl": len(ours["rtl"]), "refused": len(refused),
              "refused_items": [{k: _safe(v, 200) if isinstance(v, str) else v for k, v in x.items()
                                 if k != "findings"} for x in refused[:LISTED]]}
    for x in refused[:LISTED]:
        if "file" in x:
            what = _shown(_ident(x))
        else:
            what = _safe(f"{x['path']} ({', '.join(f['kind'] for f in x['findings'][:3])})", 200)
        r.warn("code", f"{what}: the trust rule refuses it in a consumer until trusted")
    if len(refused) > LISTED:
        r.warn("code", f"and {len(refused) - LISTED} more the trust rule refuses")
    if rep:
        problems, warnings = compare_listing(rep.get("code"), ours)
        for x in problems:
            r.problem("code", x)
        for x in warnings:
            r.warn("code", x)


def _normal_url(url: str) -> str:
    """`url` as two spellings of one git URL compare: no trailing `/` or `.git`, the scheme and host in lower case."""
    u = url.strip().rstrip("/")
    u = u[: -len(".git")] if u.endswith(".git") else u
    if "://" in u:
        scheme, _, rest = u.partition("://")
        host, sep, tail = rest.partition("/")
        u = f"{scheme.lower()}://{host.lower()}{sep}{tail}"
    return u


def same_url(a: str, b: str) -> bool:
    """Whether `a` and `b` name one git repository (_normal_url)."""
    return _normal_url(a) == _normal_url(b)


def _local_url(url: str) -> bool:
    from undine.store import publish
    return publish._local(url)


# ------------------------------------------------------------------ the run


def run(d: Path, *, base: str | None = None, every: bool = False, url: str | None = None,
        fetch: Fetch | None = None) -> Result:
    """The index CI over the checkout `d`: with `base`, the lines HEAD adds or yanks since its merge base with `base`;
    with `every`, every line at HEAD. `url`: the index's public URL (default: the checkout's remote origin, else its
    path): a dependency without `index` is on it, and a local path in a line is accepted only when it is local."""
    if bool(base) == bool(every):
        raise IndexCheckError("give --base REV (the branch the pull request goes into) or --all")
    co = open_checkout(Path(d))
    self_url = url or pkgsource.origin_url(co.top) or str(co.top)
    if same_url(self_url, ix.DEFAULT_URL):
        self_url = ix.DEFAULT_URL            # a clone's origin without .git: the default index as a line names it
    try:
        ix._check_url(self_url)
    except ix.IndexReadError as e:
        raise IndexCheckError(f"--url: {e}") from None
    fetch = fetch or fetch_report
    res = Result(top=str(co.top), url=_safe(self_url, 2048), head=co.head, mode="all" if every else "changes")
    at_head = Listed(co, co.head, self_url)

    def lines(u: str, name: str) -> list[ix.Line]:
        if not same_url(u, self_url):
            return []
        try:
            got = at_head.versions(name)
        except ix.IndexReadError:
            return []
        return [dataclasses.replace(x, deps=tuple(dp for dp in x.deps if dp.index is None
                                                  or same_url(dp.index, self_url)))
                for x in got]
    heads = co.entries(co.head)
    todo: list[tuple[FileResult, str, Added, ix.Line | None]] = []
    before = at_head                                   # --all: the name rules read what HEAD lists
    if every:
        for path, (mode, _) in sorted(heads.items()):
            f = FileResult(path=path)
            name = _path_rule(f, path, changed=False)
            if name is None and path.endswith(".jsonl"):
                res.files.append(f)
                continue
            if name is None:
                continue
            if mode != "100644":
                f.problem("path", f"{path} is {_KINDS.get(mode, 'mode ' + mode)}, not a regular file")
                res.files.append(f)
                continue
            data = co.read(co.head, path) or b""
            try:
                listed = ix.parse_file(data, name, path, self_url)
            except ix.IndexReadError as e:
                f.problem("lines", str(e))
                res.files.append(f)
                continue
            res.files.append(f)
            numbers = _numbers(data, name)
            raws = {n: x for n, x in enumerate(ix._lines(data.decode("utf-8", errors="replace")), 1)}
            for x in sorted(listed, key=lambda x: numbers.get(str(x.vers), 0)):
                n = numbers.get(str(x.vers), 0)
                todo.append((f, path, Added(n, x, raws.get(n), "listed"), None))
    else:
        mb = merge_base(co, base)
        res.base = mb
        before = Listed(co, mb, self_url)
        olds = co.entries(mb)
        for status, path in changes(co, mb):
            if mb is None and (path == CONFIG or path.startswith(".github/")):
                continue                     # every file new: the index's own files were there before it
            f = FileResult(path=_safe(path, 500), status={"A": "added", "M": "modified", "D": "deleted",
                                                        "T": "type"}.get(status, status))
            res.files.append(f)
            name = _path_rule(f, path, changed=True)
            if name is None:
                continue
            if status == "D" or path not in heads:
                f.problem("path", f"{path}: deleted: an index keeps every package file")
                continue
            mode = heads[path][0]
            if status == "T" or mode != "100644" or (path in olds and olds[path][0] != "100644"):
                f.problem("path", f"{path} is {_KINDS.get(mode, 'mode ' + mode)}, not a regular file"
                          if mode != "100644" else f"{path} changed its type: a package file stays a regular file")
                continue
            old = co.read(mb, path) or b""
            new = co.read(co.head, path) or b""
            added = package_change(f, name, old, new, self_url)
            earlier = before.versions(name)
            for a in added:
                todo.append((f, path, a, earlier[0] if earlier else None))
    for f, path, a, earlier in todo:
        if a.change in ("yanked", "unyanked"):
            lr = LineResult(path=path, line=a.lineno, name=a.line.name, vers=str(a.line.vers), change=a.change,
                            git=_safe(a.line.git), commit=a.line.commit, yanked=a.line.yanked,
                            tree={"line": a.line.tree, "got": None}, size={"line": a.line.size, "got": None})
            if a.change == "unyanked":
                lr.warn("yanked", "un-yanked: resolution may choose this version again")
            res.lines.append(lr)
            continue
        lr = check_line(a.line, a.raw, lines=lines, url=self_url, change=a.change, fetch=fetch, path=path,
                        lineno=a.lineno)
        _name_rules(lr, a.line, earlier, before, a.change)
        if every and a.line.yanked:
            lr.warnings += [{**p, "message": f"(yanked) {p['message']}"} for p in lr.problems]
            lr.problems = []
        res.lines.append(lr)
    return res


def _name_rules(r: LineResult, line: ix.Line, earlier: ix.Line | None, listed: Listed, change: str) -> None:
    """The index's name rule (index.name_problem: a reserved name, one too close to another repository's) and, for a
    new version of a listed package, its repository: another than the newest listed version's is a problem (a
    takeover, until the index's owner merges it knowing), another subdir a warning."""
    if change == "added":
        why, _ = ix.name_problem(line.name, line.git, listed)
        if why is not None:
            r.problem("name", why)
    elif line.name.casefold() in ix.reserved_names():
        r.problem("name", f"{line.name} is reserved ({ix.reserved_names()[line.name.casefold()]})")
    if earlier is not None and change == "added":
        if earlier.git != line.git:
            r.problem("repository", f"{earlier.label} comes from {checkreport.public_url(earlier.git, earlier.git)}, "
                                    f"this version from {checkreport.public_url(line.git, line.git)}: a package "
                                    "keeps its repository; a move is merged by the index's owner, by hand")
        elif earlier.subdir != line.subdir:
            r.warn("repository", f"{earlier.label} is in subdir {earlier.subdir}, this version in {line.subdir}")


# ------------------------------------------------------------------ what is printed


def text_lines(r: Result, d: str) -> list[str]:
    """The text `pkg index check` prints. No line starts with a text the index or a package supplies (GitHub runs a
    log line starting `::` as a command): each starts with a word of its own or a mark. No line holds `##[` (the
    runner's legacy command form, run wherever it is in a line): each line goes through _no_command, URLs too."""
    added = sum(1 for x in r.lines if x.change == "added")
    yanked = sum(1 for x in r.lines if x.change == "yanked")
    unyanked = sum(1 for x in r.lines if x.change == "unyanked")
    if r.mode == "all":
        head = f"index {_safe(d)} at {r.head[:12]}: every line, {len(r.lines)} version(s)"
    else:
        head = (f"index {_safe(d)} at {r.head[:12]}: {added} line(s) added, {yanked} yanked, {unyanked} un-yanked "
                f"since {r.base[:12] if r.base else 'nothing (every file new)'}")
    out = [head]
    for f in r.files:
        for p in f.problems:
            out.append(f"! {p['check']}: {_safe(p['message'], 2000)}")
        for w in f.warnings:
            out.append(f"~ {w['check']}: {_safe(w['message'], 2000)}")
    for x in r.lines:
        out.append(f"line {x.path}:{x.line} {x.name} {x.vers} ({x.change})"
                   + (": only yanked changed" if x.change in ("yanked", "unyanked") else ""))
        if x.change not in ("yanked", "unyanked"):
            out.append(f"  git      {x.git} @ {x.commit[:12]}" + (f", tag {x.tag}" if x.tag else ""))
            got = x.tree.get("got")
            out.append(f"  tree     {x.tree.get('line')} " + ("matches" if got == x.tree.get("line")
                                                              else f"(got {got})" if got else "(not read)"))
            if x.report is not None:
                rp = x.report
                state = ("sha256 matches" if rp["got"] == rp["sha256"] else "not downloaded" if rp["got"] is None
                         else "sha256 differs")
                out.append(f"  report   {rp['url']}: {state}" + (", passes" if rp["passed"] else ""))
            if x.code is not None:
                c = x.code
                out.append(f"  code     {c['blocks']} block(s), {c['rtl']} RTL file(s), {c['refused']} the trust rule "
                           "refuses")
        for w in x.warnings:
            out.append(f"  ~ {w['check']}: {_safe(w['message'], 2000)}")
        for p in x.problems:
            out.append(f"  ! {p['check']}: {_safe(p['message'], 2000)}")
    for w in r.warnings:
        out.append(f"~ {w['check']}: {_safe(w['message'], 2000)}")
    for p in r.problems:
        out.append(f"! {p['check']}: {_safe(p['message'], 2000)}")
    out.append("passes" if r.passed else f"{r.count()} problem(s): the index CI does not pass")
    return [_no_command(x) for x in out]


SUMMARY_ROWS = 200
SUMMARY_MAX = 900_000                          # GitHub keeps at most 1 MiB of a step's summary


def summary_markdown(r: Result) -> str:
    """The Markdown for $GITHUB_STEP_SUMMARY: a table of the lines, then each problem and warning. Every text the index
    or a package supplies is an inline code span (checkreport._code: no link, image, HTML or mention, `|` escaped in
    the table, line breaks spaces), at most SUMMARY_ROWS rows and SUMMARY_MAX characters."""
    code = checkreport._code
    out = ["## Undine index check", "",
           ("**Passes.**" if r.passed else f"**{r.count()} problem(s): the index CI does not pass.**"), "",
           f"Index {code(r.url)} at `{r.head[:12]}`, "
           + ("every line." if r.mode == "all" else f"the changes since `{r.base[:12]}`." if r.base
              else "every file new."), ""]
    if r.lines:
        out += ["| package | version | change | tree | report | refused code | result |",
                "|---|---|---|---|---|---|---|"]
        for x in r.lines[:SUMMARY_ROWS]:
            tree = ("-" if x.change in ("yanked", "unyanked") else "matches" if x.tree.get("got") == x.tree.get("line")
                    else "differs" if x.tree.get("got") else "not read")
            rep = "-" if x.report is None else "passes" if x.report["passed"] else "refused"
            refused = str(x.code["refused"]) if x.code else "-"
            out.append(f"| {code(x.name, True)} | {code(x.vers, True)} | {x.change} | {tree} | {rep} | {refused} | "
                       f"{'passed' if x.passed else 'failed'} |")
        if len(r.lines) > SUMMARY_ROWS:
            out.append(f"\nand {len(r.lines) - SUMMARY_ROWS} more line(s)")
        out.append("")
    found = []
    for f in r.files:
        found += [("problem", code(f.path), p) for p in f.problems] + [("warning", code(f.path), w) for w in f.warnings]
    for x in r.lines:
        at = code(f"{x.name} {x.vers}")
        found += [("problem", at, p) for p in x.problems] + [("warning", at, w) for w in x.warnings]
    found += [("problem", "-", p) for p in r.problems] + [("warning", "-", w) for w in r.warnings]
    if found:
        out += ["### Problems and warnings", ""]
        for kind, at, p in found:
            out.append(f"- {kind} {at} {p['check']}: {code(p['message'], limit=1000)}")
    text = "\n".join(out) + "\n"
    if len(text) > SUMMARY_MAX:
        text = text[:SUMMARY_MAX].rsplit("\n", 1)[0] + "\n\n(cut: the rest is in the log)\n"
    return text
