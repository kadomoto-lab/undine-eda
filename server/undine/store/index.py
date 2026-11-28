"""Package indexes (docs/design/packages.md, Index and Resolution 2-3): git repositories with one JSON line per version
of a package, read from a local copy, and the choice of one version per package that every requirement accepts.

An index is a git repository:

    config.json                      {"name": "undine", "format": 1}
    an/al/analog_ip.jsonl            one line per version, appended, never rewritten (except "yanked")
    3/i/inv.jsonl                    names of three letters: 3/<first letter>/
    2/op.jsonl                       names of one or two letters: 1/ or 2/

Each index is fetched into store/index/<sha256 of URL>.git, a bare repository whose ref refs/undine/index is the
index as last fetched; it is fetched on first use and then only on request (`pkg index update`, `pkg update`, or a
resolution that finds no version it needs, once). Every file is read from that ref with git cat-file, never checked
out. An index is known by its URL; a nickname (`undine`, or one from $UNDINE_HOME/config.toml or project.json's
`indexes`) is local to the machine or the project.

solve() chooses the versions: for each (index URL, package) the highest version that is not yanked (unless the lock
has it), fits the project's PDK and that every requirement on it accepts, its own dependencies resolving too
(depth-first with backtracking: the graphs are small). One version per package name, and one index per package name.
It is pure: the deps layer gives it the index lines and turns its choice into git requirements pinned at the commits
the index names (store/deps.py), which store/resolve.py walks as any other.

line_text() writes a line as `pkg pack` prints it and `pkg publish` appends it with append_line() (phase 5);
yank_rewrite() marks one version yanked by rewriting its line in place; name_problem() is the index's name rule for a
new version."""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import tomllib
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from undine.home import home, store_root
from undine.store import gitsrc
from undine.store import manifest as mf
from undine.store.semver import Req, SemverError, Version

DEFAULT = "undine"
DEFAULT_URL = "https://github.com/kadomoto-lab/undine-index.git"
FORMAT = 1
REF = "refs/undine/index"
MAX_LINE = 64 * 1024                     # one version's line; a package file is a few of them
MAX_FILE = 16 * 1024 * 1024
_STEPS = 50_000                          # solve's search: far above any real graph, a bound on a pathological one
_HEX = re.compile(r"^[0-9a-f]{64}$")
_COMMIT = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")
_NICK = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
_LINE_KEYS = {"name", "vers", "git", "subdir", "commit", "tree", "pdk", "deps", "exports", "license", "size",
              "check", "yanked", "description"}
_DEP_KEYS = {"name", "package", "req", "index"}


class IndexReadError(Exception):
    """An index that cannot be read, or a line or a requirement that is not what the index format says."""


class IndexNotFetched(IndexReadError):
    """A read over HTTP of an index that has no local copy (phase 4): only a person's refresh, with a confirmation
    token of kind 'index', fetches one. `name`: its nickname where the caller knows it, else the URL."""

    def __init__(self, url: str, name: str | None = None):
        super().__init__(f"index {name or url} has not been fetched on this machine: a person refreshes it (the "
                         "Packages dialog's refresh, or `python -m undine pkg index update`) before it is read")
        self.url, self.name = url, name or url


# ------------------------------------------------------------------ names and URLs


def rel_path(name: str) -> str:
    """The file of package `name` in an index, after crates.io-index: 1/<n>, 2/<n>, 3/<first letter>/<n>, else
    <first two letters>/<next two>/<n>, with .jsonl."""
    if not mf.NAME.match(name or ""):
        raise IndexReadError(f"{name!r} is not a package name ({mf._NAME_FIX})")
    if len(name) <= 2:
        return f"{len(name)}/{name}.jsonl"
    if len(name) == 3:
        return f"3/{name[0]}/{name}.jsonl"
    return f"{name[:2]}/{name[2:4]}/{name}.jsonl"


def is_url(s: str) -> bool:
    """A repository URL or path rather than an index nickname."""
    return isinstance(s, str) and ("://" in s or s.startswith(("/", "~", ".")) or re.match(r"^[\w.-]+@[\w.-]+:", s)
                                   is not None)


def _check_url(url) -> str:
    if not isinstance(url, str) or not is_url(url) or url.startswith("-") or "\0" in url or "\n" in url:
        raise IndexReadError(f"not an index URL: {url!r} (a git URL such as https://github.com/acme/undine-index.git)")
    return url


def configured() -> dict[str, str]:
    """{nickname: URL} of this machine: `undine` (the default index), then $UNDINE_HOME/config.toml's [indexes]
    (which may give `undine` another URL, a mirror)."""
    out = {DEFAULT: DEFAULT_URL}
    p = home() / "config.toml"
    if p.is_file():
        try:
            data = tomllib.loads(p.read_text())
        except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
            raise IndexReadError(f"{p}: not TOML: {e}") from None
        t = data.get("indexes", {})
        if not isinstance(t, dict):
            raise IndexReadError(f"{p}: [indexes] is not a table of nickname = \"URL\"")
        for k, v in t.items():
            if not _NICK.match(k):
                raise IndexReadError(f"{p}: indexes.{k}: not a nickname (lower-case letters, digits, _ and -)")
            out[k] = _check_url(v)
    return out


def add_configured(name: str, url: str) -> bool:
    """Adds `name = "url"` to $UNDINE_HOME/config.toml's [indexes] (`pkg index add`), the rest of the file kept as
    written: its line endings, its mode, and a symbolic link (the file it points to is written). False when it is there
    already with that URL. Refused (IndexReadError) for a name that is no nickname, a URL that is no index URL, or a
    name the file gives another URL. One writer at a time (an flock beside the file); the text is parsed again before
    it is written and must then give exactly what it gave plus the new entry."""
    if not _NICK.match(name or ""):
        raise IndexReadError(f"{name!r}: not a nickname (lower-case letters, digits, _ and -)")
    url = _check_url(url)
    p = home() / "config.toml"
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p.parent / ".config.toml.lock", "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        configured()                                     # a config.toml it cannot read: refused first
        target = p.resolve() if p.is_symlink() else p
        old = target.read_bytes().decode("utf-8") if target.is_file() else ""
        mine = tomllib.loads(old).get("indexes", {}) if old else {}
        if name in mine:
            if mine[name] == url:
                return False
            raise IndexReadError(f"{p}: indexes.{name} is {mine[name]} already: edit the file to change it")
        eol = "\r\n" if "\r\n" in old else "\n"
        line = f"{name} = {json.dumps(url)}{eol}"
        lines = old.splitlines(keepends=True)
        head = next((i for i, x in enumerate(lines) if re.match(r"^\s*\[indexes\]\s*(#.*)?\r?$", x.rstrip("\n"))),
                    None)
        if head is None:
            sep = ("" if not old or old.endswith("\n") else eol) + (eol if old.strip() else "")
            text = old + sep + "[indexes]" + eol + line
        else:
            end = next((i for i in range(head + 1, len(lines)) if re.match(r"^\s*\[", lines[i])), len(lines))
            while end > head + 1 and not lines[end - 1].strip():
                end -= 1                                 # after the table's last entry, before blank lines
            if end > 0 and not lines[end - 1].endswith("\n"):
                lines[end - 1] += eol
            text = "".join(lines[:end] + [line] + lines[end:])
        try:
            parsed = tomllib.loads(text)
        except tomllib.TOMLDecodeError as e:
            raise IndexReadError(f"{p}: cannot add {name} without breaking the file ({e}): add it by hand") from None
        before = tomllib.loads(old) if old else {}

        def rest(d: dict) -> dict:
            return {k: v for k, v in d.items() if k != "indexes"}
        if parsed.get("indexes", {}) != {**mine, name: url} or rest(parsed) != rest(before):
            raise IndexReadError(f"{p}: cannot add {name} to [indexes] as written: add it by hand")
        mode = stat.S_IMODE(target.stat().st_mode) if target.exists() else None
        fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".config.toml.", suffix=".new")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(text.encode("utf-8"))
            if mode is not None:
                os.chmod(tmp, mode)
            os.replace(tmp, target)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
    return True


def project_indexes(meta: dict) -> dict[str, str]:
    """project.json's `indexes`, {nickname: URL}, checked."""
    t = meta.get("indexes", {}) if isinstance(meta, dict) else {}
    if not isinstance(t, dict):
        raise IndexReadError("project.json: indexes is not an object of nickname: URL")
    out = {}
    for k, v in t.items():
        if not (isinstance(k, str) and _NICK.match(k)):
            raise IndexReadError(f"project.json: indexes.{k}: not a nickname (lower-case letters, digits, _ and -)")
        try:
            out[k] = _check_url(v)
        except IndexReadError as e:
            raise IndexReadError(f"project.json: indexes.{k}: {e}") from None
    return out


def known(meta: dict | None = None) -> dict[str, str]:
    """Every nickname a project can use: this machine's, then project.json's (which win: a clone of the project
    finds the same indexes)."""
    return configured() | project_indexes(meta or {})


def url_of(name: str | None, meta: dict | None = None, default: str | None = None) -> str:
    """The URL an `index` value means: a URL as written, a nickname looked up, None the `default` (else the default
    index's URL)."""
    if name is None:
        return default or known(meta)[DEFAULT]
    if is_url(name):
        return _check_url(name)
    k = known(meta)
    if name not in k:
        raise IndexReadError(f"no index is named {name!r} (known: {', '.join(sorted(k))}): add it to project.json's "
                          f"\"indexes\" or to {home() / 'config.toml'} [indexes], or give its URL")
    return k[name]


def nickname(url: str, meta: dict | None = None) -> str:
    """The nickname of `url` here, else the URL itself."""
    for k, v in known(meta).items():
        if v == url:
            return k
    return url


# ------------------------------------------------------------------ lines


@dataclass(frozen=True)
class Dep:
    """One requirement of an index line: local name, package, requirement, and the index URL (None: the line's
    own index, cargo's rule)."""
    local: str
    package: str
    req: Req
    index: str | None = None

    def text(self) -> str:
        alias = f" as {self.local}" if self.local != self.package else ""
        return f"{self.package} {self.req}{alias}"


@dataclass(frozen=True)
class Line:
    """One version of a package in an index (`index`: its URL)."""
    name: str
    vers: Version
    git: str
    commit: str
    tree: str
    index: str = ""
    subdir: str | None = None
    pdk: dict | None = None
    deps: tuple[Dep, ...] = ()
    exports: tuple[str, ...] | None = None
    license: str | None = None
    size: int | None = None
    check: dict | None = None
    yanked: bool = False
    description: str | None = None

    @property
    def label(self) -> str:
        return f"{self.name} {self.vers}"

    def pdk_req(self) -> mf.PdkReq | None:
        if not self.pdk:
            return None
        p = self.pdk
        return mf.PdkReq(p["family"], tuple(p.get("variants") or ()), tuple(p.get("commits") or ()),
                         tuple(p.get("compat") or ()), p.get("built_with"))


def parse_line(text: str, where: str, index: str = "") -> Line:
    """One JSON line of a package file, checked: what a later step hands to git (git, subdir, commit) and to the
    store (tree) is refused here unless it is exactly what the format allows."""
    if len(text) > MAX_LINE:
        raise IndexReadError(f"{where}: a line of {len(text)} bytes, more than {MAX_LINE}")
    try:
        d = json.loads(text)
    except json.JSONDecodeError as e:
        raise IndexReadError(f"{where}: not JSON: {e.msg}") from None
    except RecursionError:
        raise IndexReadError(f"{where}: not JSON: nested too deeply") from None
    if not isinstance(d, dict):
        raise IndexReadError(f"{where}: not a JSON object")
    unknown = sorted(set(d) - _LINE_KEYS)
    if unknown:
        raise IndexReadError(f"{where}: unknown key {unknown[0]!r} (made by a newer Undine?)")

    def string(k: str, required: bool = True) -> str | None:
        v = d.get(k)
        if v is None and not required:
            return None
        if not isinstance(v, str) or not v:
            raise IndexReadError(f"{where}: {k} is {'missing' if v is None else 'not a string'}")
        return v
    name = string("name")
    if not mf.NAME.match(name):
        raise IndexReadError(f"{where}: name {name!r} is not a package name")
    try:
        vers = Version.parse(string("vers"))
    except SemverError as e:
        raise IndexReadError(f"{where}: vers: {e}") from None
    git = string("git")
    try:
        gitsrc._check_url(git)
        sub = string("subdir", False)
        sub = gitsrc._subdir(sub) or None if sub is not None else None
    except gitsrc.GitSourceError as e:
        raise IndexReadError(f"{where}: {e}") from None
    commit = string("commit")
    if not _COMMIT.match(commit):
        raise IndexReadError(f"{where}: commit {commit!r} is not a full commit id")
    tree = string("tree")
    if not (tree.startswith("sha256:") and _HEX.match(tree[7:])):
        raise IndexReadError(f"{where}: tree {tree!r} is not a tree hash (sha256:<64 hex>)")
    pdk = d.get("pdk")
    if pdk is not None:
        if not (isinstance(pdk, dict) and isinstance(pdk.get("family"), str)):
            raise IndexReadError(f"{where}: pdk is not an object with a family")
        for k in ("variants", "commits", "compat"):
            if not (pdk.get(k) is None or isinstance(pdk[k], list) and all(isinstance(x, str) for x in pdk[k])):
                raise IndexReadError(f"{where}: pdk.{k} is not a list of strings")
    deps = []
    for i, x in enumerate(d.get("deps") or []):
        at = f"{where}: deps[{i}]"
        if not isinstance(x, dict) or set(x) - _DEP_KEYS:
            raise IndexReadError(f"{at}: not an object of name, package, req and index")
        local, pkg = x.get("name"), x.get("package", x.get("name"))
        if not (isinstance(local, str) and mf.NAME.match(local) and isinstance(pkg, str) and mf.NAME.match(pkg)):
            raise IndexReadError(f"{at}: name and package must be package names")
        try:
            req = Req.parse(x.get("req", "*"))
        except SemverError as e:
            raise IndexReadError(f"{at}: req: {e}") from None
        idx = x.get("index")
        if idx is not None:
            try:
                idx = _check_url(idx)
            except IndexReadError as e:
                raise IndexReadError(f"{at}: {e}") from None
        deps.append(Dep(local, pkg, req, idx))
    exports = d.get("exports")
    if exports is not None and not (isinstance(exports, list) and all(isinstance(x, str) for x in exports)):
        raise IndexReadError(f"{where}: exports is not a list of cell names")
    size = d.get("size")
    if size is not None and not (isinstance(size, int) and not isinstance(size, bool) and size >= 0):
        raise IndexReadError(f"{where}: size is not a number of bytes")
    check = d.get("check")
    if check is not None:
        if (problem := check_problem(check)) is not None:
            raise IndexReadError(f"{where}: check {problem}")
    yanked = d.get("yanked", False)
    if not isinstance(yanked, bool):
        raise IndexReadError(f"{where}: yanked is not true or false")
    lic = d.get("license")
    desc = d.get("description")
    return Line(name, vers, git, commit, tree, index, sub, pdk, tuple(deps),
                tuple(exports) if exports is not None else None, lic if isinstance(lic, str) else None, size, check,
                yanked, desc if isinstance(desc, str) else None)


def _lines(text: str) -> list[str]:
    """A package file's lines: split at "\\n" only (a JSON string may hold U+2028, U+0085 and the like, at which
    str.splitlines would split), a "\\r" before it dropped."""
    out = text.split("\n")
    if out and out[-1] == "":
        out.pop()
    return [x[:-1] if x.endswith("\r") else x for x in out]


def parse_file(data: bytes, name: str, where: str, index: str = "") -> list[Line]:
    """The lines of one package file. Every version once (the first of two lines for one version stands: a yank is
    a rewrite of that line, never a second line); a line naming another package is refused."""
    if len(data) > MAX_FILE:
        raise IndexReadError(f"{where}: {len(data)} bytes, more than {MAX_FILE}")
    out: dict[Version, Line] = {}
    for n, raw in enumerate(_lines(data.decode("utf-8", errors="replace")), 1):
        if not raw.strip():
            continue
        line = parse_line(raw, f"{where}:{n}", index)
        if line.name != name:
            raise IndexReadError(f"{where}:{n}: a line for {line.name} in the file of {name}")
        if line.vers in out:
            raise IndexReadError(f"{where}:{n}: {name} {line.vers} is listed twice")
        out[line.vers] = line
    return sorted(out.values(), key=lambda x: x.vers, reverse=True)


def check_problem(check) -> str | None:
    """What is wrong with a line's `check` (the link to the publisher's check report), or None: it is exactly
    {url: an https URL, sha256: 64 lower-case hex characters}."""
    if not isinstance(check, dict) or set(check) != {"url", "sha256"}:
        return "is not an object of exactly url and sha256"
    url = check["url"]
    if not isinstance(url, str) or len(url) > 2048 or re.search(r"[\s\x00-\x1f\x7f]", url):
        return "url is not a URL"
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        return f"url {url!r} is not an https URL (https://host/path, with no user or password in it)"
    if not (isinstance(check["sha256"], str) and _HEX.match(check["sha256"])):
        return "sha256 is not 64 lower-case hex characters"
    return None


# ------------------------------------------------------------------ writing lines

_ORDER = ("name", "vers", "git", "subdir", "commit", "tree", "pdk", "deps", "exports", "license", "description",
          "size", "check", "yanked")
_PDK_ORDER = ("family", "variants", "commits", "compat", "built_with")


def line_dict(line: Line) -> dict:
    """A line as the object line_text writes: the keys in the order of the design's example (docs/design/packages.md,
    Index), an absent value left out, `deps` always and `yanked` always."""
    pdk = None
    if line.pdk is not None:
        pdk = {k: line.pdk[k] for k in _PDK_ORDER if line.pdk.get(k) is not None}
        pdk |= {k: v for k, v in line.pdk.items() if k not in pdk and v is not None}
    deps = [{"name": d.local, **({"package": d.package} if d.package != d.local else {}), "req": str(d.req),
             **({"index": d.index} if d.index else {})} for d in line.deps]
    check = {"url": line.check["url"], "sha256": line.check["sha256"]} if line.check is not None else None
    values = {"name": line.name, "vers": str(line.vers), "git": line.git, "subdir": line.subdir,
              "commit": line.commit, "tree": line.tree, "pdk": pdk, "deps": deps,
              "exports": list(line.exports) if line.exports is not None else None, "license": line.license,
              "description": line.description, "size": line.size, "check": check, "yanked": line.yanked}
    return {k: values[k] for k in _ORDER if values[k] is not None}


def _escape_breaks(text: str) -> str:
    """U+0085, U+2028 and U+2029 written as \\u escapes: JSON leaves them raw, and editors and other readers take
    them for line breaks."""
    return text.replace("\x85", "\\u0085").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def line_text(line: Line) -> str:
    """One canonical JSON line of a package file, without its newline: compact, UTF-8 as it is (no \\u escapes for
    letters), the keys in line_dict's order. parse_line reads it back to the same Line; refused (IndexReadError) when
    it would not, or when it is longer than a line may be."""
    text = _escape_breaks(json.dumps(line_dict(line), ensure_ascii=False, separators=(",", ":")))
    back = parse_line(text, f"{line.label}: the line written", line.index)
    if back != line:
        raise IndexReadError(f"{line.label}: the line written does not read back as the same line")
    return text


def yank_rewrite(data: bytes, name: str, vers: Version | str, yanked: bool = True, where: str = "") -> bytes:
    """The package file `data` with version `vers`'s line marked yanked (or not): that one line rewritten in place,
    every other byte kept, never a line appended. The line keeps its keys in their order and their values,
    written compactly (a line line_text wrote changes only in its yanked value); `yanked` stays where it was, or goes
    last. Refused (IndexReadError) when the file does not parse, lists no such version, or has it yanked (or not)
    already."""
    v = vers if isinstance(vers, Version) else Version.parse(vers)
    where = where or rel_path(name)
    parse_file(data, name, where)                            # a file that does not read is not rewritten
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as e:
        raise IndexReadError(f"{where}: not UTF-8 (byte {e.start}): a file that is not cannot be rewritten "
                             "byte for byte") from None
    lines = text.split("\n")                                 # as parse_file splits: at "\n" only
    for i, raw in enumerate(lines):
        body = raw[:-1] if raw.endswith("\r") else raw
        if not body.strip():
            continue
        line = parse_line(body, f"{where}:{i + 1}")
        if line.vers != v:
            continue
        if line.yanked == yanked:
            raise IndexReadError(f"{name} {v} is {'yanked' if yanked else 'not yanked'} already")
        d = json.loads(body)
        d["yanked"] = yanked
        lines[i] = _escape_breaks(json.dumps(d, ensure_ascii=False, separators=(",", ":"))) + raw[len(body):]
        out = "\n".join(lines).encode("utf-8")
        after = {x.vers: x for x in parse_file(out, name, where)}
        if after[v].yanked != yanked:
            raise IndexReadError(f"{where}: {name} {v}: the rewritten line does not say yanked {yanked}")
        return out
    raise IndexReadError(f"{where}: no line for {name} {v}: only a listed version is yanked")


def append_line(data: bytes | None, line: Line, where: str = "") -> bytes:
    """The package file `data` (None: no file yet) with `line` appended as line_text writes it, every byte before it
    kept: a "\n" added first when the file does not end in one, the line ending in "\n". Refused (IndexReadError)
    when the file does not parse, lists that version already, or `line` is for another package; the result is parsed
    again and must list the new version as `line`."""
    where = where or rel_path(line.name)
    old = data or b""
    listed = parse_file(old, line.name, where, line.index) if old else []
    same = next((x for x in listed if x.vers == line.vers), None)
    if same is not None:
        raise IndexReadError(f"{where}: {line.label} is listed already" + (" (yanked)" if same.yanked else "")
                             + ": a version is never replaced")
    text = line_text(line).encode("utf-8")
    out = old + (b"\n" if old and not old.endswith(b"\n") else b"") + text + b"\n"
    after = {x.vers: x for x in parse_file(out, line.name, where, line.index)}
    if after.get(line.vers) != line or len(after) != len(listed) + 1:
        raise IndexReadError(f"{where}: {line.label}: the file with the line appended does not read back as it")
    return out


def reserved_names() -> dict[str, str]:
    """{name: what it is} that no package of an index may be named: Xschem's `devices` (every project has it), and
    what the built-in PDK profiles name: each family (sky130, gf180mcu, ihp_sg13g2, ...), its PCell library and its
    standard-cell libraries written without a pattern. The PDK's own Xschem libraries (sky130_fd_pr, ...) are known
    only where the PDK is installed: there a consumer's resolution refuses them as local names (Resolution 5)."""
    out = {"devices": "Xschem's devices library"}
    try:
        from undine.pdks import pdkprofile
        profiles = pdkprofile.profiles()
    except Exception:                                    # a profile that does not load: the rest of the rule stands
        profiles = {}
    for fam, p in profiles.items():
        out.setdefault(fam.replace("-", "_").casefold(), f"the PDK family {fam}")
        if p.pcell_lib is not None:
            out.setdefault(p.pcell_lib.library.casefold(), f"the PCell library of {fam}")
        for _, lib in p.stdcells:
            if "\\" not in lib:
                out.setdefault(lib.casefold(), f"a standard-cell library of {fam}")
    return out


def _squashed(name: str) -> str:
    return name.replace("_", "")


def name_problem(name: str, git: str, idx: "Index") -> tuple[str | None, list[str]]:
    """The index's name rule for a new version of `name` from repository `git` (pkg publish; the index CI shares it):
    (why it may not be listed, or None; warnings). Refused: not a package name, a reserved name (reserved_names), and a
    name not listed yet that equals a listed one once its '_' are removed (analogip, analog_ip) when that one comes
    from another repository. Warned: the newest listed version comes from another repository."""
    if not mf.NAME.match(name or ""):
        return f"{name!r} is not a package name ({mf._NAME_FIX})", []
    why = reserved_names().get(name.casefold())
    if why is not None:
        return f"{name} is reserved ({why}): a package of that name would be mistaken for it; choose another name", []
    listed = idx.versions(name)
    if listed:
        if listed[0].git != git:
            return None, [f"the repository changed: {listed[0].label} comes from {listed[0].git}, this version from "
                          f"{git}"]
        return None, []
    for other in idx.names():
        if other != name and _squashed(other) == _squashed(name):
            vs = idx.versions(other)
            if vs and vs[0].git != git:
                return (f"{name} is too close to {other}, which the index lists from another repository "
                        f"({vs[0].git}): names that differ only in '_' would be mistaken for each other; choose "
                        "another name"), []
    return None, []


# ------------------------------------------------------------------ local copies


def _dir(url: str) -> Path:
    return store_root() / "index" / f"{hashlib.sha256(url.encode('utf-8', 'surrogateescape')).hexdigest()}.git"


@contextlib.contextmanager
def _lock(repo: Path, shared: bool):
    repo.parent.mkdir(parents=True, exist_ok=True)
    with open(repo.with_name(repo.name + ".lock"), "a") as f:
        fcntl.flock(f, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


class Index:
    """The local copy of one index, by URL. `source`: what git fetches from (over HTTP, deps._source's checked git
    directory for a local index), else the URL."""

    def __init__(self, url: str, source: str | None = None, fetch: bool = True):
        self.url = _check_url(url)
        self.source = source
        self.fetch = fetch                     # False (HTTP, phase 4): a read with no local copy is IndexNotFetched
        self.repo = _dir(self.url)
        self._files: dict[str, list[Line]] = {}
        self._names: list[str] | None = None

    # -- the copy

    def fetched(self) -> bool:
        return (self.repo / "HEAD").is_file() and self._commit() is not None

    def _commit(self) -> str | None:
        try:
            return gitsrc._git(self.repo, "rev-parse", "--verify", "--quiet", f"{REF}^{{commit}}") or None
        except gitsrc.GitSourceError:
            return None

    def commit(self) -> str | None:
        """The index commit read, None before the first fetch."""
        return self._commit() if (self.repo / "HEAD").is_file() else None

    def update(self) -> str:
        """Fetches the index's HEAD into the local copy; returns its commit. The index must say format 1. A fetch past
        UNDINE_FETCH_MAX is stopped and the local copy removed (gitsrc._fetch_git)."""
        src = self.source or gitsrc._plain(self.url)
        with _lock(self.repo, shared=False):
            if not (self.repo / "HEAD").is_file():
                shutil.rmtree(self.repo, ignore_errors=True)
                tmp = Path(tempfile.mkdtemp(dir=self.repo.parent, prefix=".new-"))
                try:
                    gitsrc._git(None, "init", "-q", "--bare", "--template=", str(tmp))
                    os.replace(tmp, self.repo)
                except BaseException:
                    shutil.rmtree(tmp, ignore_errors=True)
                    raise
            gitsrc._clear_stale_locks(self.repo)
            try:
                gitsrc._fetch_git(self.repo, self.url, "--no-tags", "--end-of-options", src, "HEAD")
                got = gitsrc._git(self.repo, "rev-parse", "--verify", "FETCH_HEAD^{commit}")
            except gitsrc.GitSourceError as e:
                raise IndexReadError(f"index {self.url}: {e}") from None
            cfg = self._read(got, "config.json")
            try:
                fmt = json.loads(cfg).get("format") if cfg is not None else None
            except (json.JSONDecodeError, AttributeError):
                fmt = None
            if fmt != FORMAT:
                raise IndexReadError(f"index {self.url}: its config.json says format {fmt!r}, this Undine reads format "
                                  f"{FORMAT}" + (" (made by a newer Undine?)" if isinstance(fmt, int) and fmt > FORMAT
                                                 else ": is it a package index?"))
            gitsrc._git(self.repo, "update-ref", REF, got)
        self._files.clear()
        self._names = None
        return got

    def ensure(self) -> None:
        """Fetches the index once, when there is no local copy yet; with fetch False, IndexNotFetched instead."""
        if not self.fetched():
            if not self.fetch:
                raise IndexNotFetched(self.url)
            self.update()

    def raw(self, path: str) -> bytes | None:
        """The bytes of `path` in the local copy as last fetched (REF), None when the index has no such file. The copy
        must exist (ensure or update first)."""
        with _lock(self.repo, shared=True):
            return self._read(REF, path)

    def _read(self, commit: str, path: str) -> bytes | None:
        try:
            return gitsrc._run(self.repo, "cat-file", "blob", f"{commit}:{path}")
        except gitsrc.GitSourceError:
            return None

    # -- reading

    def versions(self, name: str) -> list[Line]:
        """Every version of package `name` the local copy lists, newest first ([] when it lists none)."""
        if name not in self._files:
            self.ensure()
            path = rel_path(name)
            with _lock(self.repo, shared=True):
                data = self._read(REF, path)
            self._files[name] = [] if data is None else parse_file(data, name, f"{self.url}:{path}", self.url)
        return self._files[name]

    def names(self) -> list[str]:
        """Every package name the local copy lists."""
        if self._names is None:
            self.ensure()
            with _lock(self.repo, shared=True):
                out = gitsrc._git(self.repo, "ls-tree", "-r", "--name-only", REF)
            self._names = sorted({Path(p).stem for p in out.splitlines() if p.endswith(".jsonl")
                                  and mf.NAME.match(Path(p).stem) and rel_path(Path(p).stem) == p})
        return self._names

    def search(self, query: str) -> list[Line]:
        """The newest version that is not yanked of each package whose name (or description) holds `query`."""
        q = (query or "").lower()
        out = []
        for n in self.names():
            if q in n or not q:
                vs = [v for v in self.versions(n) if not v.yanked] or self.versions(n)
                if vs:
                    out.append(vs[0])
            else:
                vs = self.versions(n)
                if vs and vs[0].description and q in vs[0].description.lower():
                    out.append(next((v for v in vs if not v.yanked), vs[0]))
        return out


# ------------------------------------------------------------------ the choice of versions


@dataclass
class Want:
    """A requirement on an index package: local name, package, requirement, index URL, and the chain that asks for
    it ([project, 'analog_ip 1.2.0', ...] as text)."""
    local: str
    package: str
    req: Req
    index: str
    chain: tuple[str, ...]

    def text(self) -> str:
        return " -> ".join([*self.chain, f"{self.local} {self.req}" if self.local == self.package
                            else f"{self.local} ({self.package} {self.req})"])


@dataclass
class Unsolved:
    code: str
    message: str
    chains: list[str] = field(default_factory=list)


class SolveError(Exception):
    def __init__(self, problems: list[Unsolved]):
        self.problems = problems
        super().__init__("; ".join(p.message for p in problems))


Lines = Callable[[str, str], list[Line]]


def solve(wants: list[Want], lines: Lines, *, held: dict[tuple[str, str], Version] | None = None,
          prefer: dict[tuple[str, str], Version] | None = None, locked: set[tuple[str, str, Version]] | None = None,
          pdk_check: Callable[[Line], str | None] | None = None) -> dict[tuple[str, str], Line]:
    """The version of each index package the requirements `wants` (and, through the index lines, their own
    dependencies) reach: {(index URL, package): Line}. lines(url, package): its versions, newest first. held: packages
    that must stay at their locked version (an operation about another dependency). prefer: locked versions tried
    first, so a resolution moves nothing it does not have to. locked: (url, package, version) the lock has, which may
    be yanked. pdk_check(line): why a version does not fit the project's PDK, or None. Raises SolveError naming the
    requirements that cannot all be met."""
    held, prefer, locked = held or {}, prefer or {}, locked or set()
    failures: list[tuple[int, Unsolved]] = []
    steps = [0]

    def candidates(key: tuple[str, str], reqs: list[Want]) -> list[Line]:
        url, name = key
        out = []
        for line in lines(url, name):
            if line.yanked and (url, name, line.vers) not in locked:
                continue
            if key in held and line.vers != held[key]:
                continue
            if all(w.req.matches(line.vers) for w in reqs):
                out.append(line)
        if key in prefer:
            out.sort(key=lambda x: x.vers != prefer[key])            # the locked one first, then newest first
        return out

    def fail(depth: int, u: Unsolved) -> None:
        failures.append((depth, u))

    def explain(key: tuple[str, str], reqs: list[Want], depth: int) -> None:
        url, name = key
        every = lines(url, name)
        asks = " and ".join(f"{w.text()}" for w in reqs)
        if not every:
            fail(depth, Unsolved("no_package", f"{asks}: index {url} lists no package {name}"
                                 " (`pkg index update` fetches it again, `pkg search` looks for a name)",
                                 [w.text() for w in reqs]))
            return
        if key in held and not any(line.vers == held[key] for line in every):
            fail(depth, Unsolved("held", f"{asks}: {name} is locked at {held[key]}, which {url} no longer lists",
                                 [w.text() for w in reqs]))
            return
        match = [x for x in every if all(w.req.matches(x.vers) for w in reqs)]
        if key in held:
            if all(w.req.matches(held[key]) for w in reqs):
                return
            fail(depth, Unsolved("held", f"{asks}: {name} is locked at {held[key]}: `pkg update {name}` moves it",
                                 [w.text() for w in reqs]))
            return
        if not match:
            listed = ", ".join(str(x.vers) + (" (yanked)" if x.yanked else "") for x in every[:12])
            code = "conflict" if len(reqs) > 1 and all(any(w.req.matches(x.vers) for x in every) for w in reqs) \
                else "no_version"
            why = "no version meets all of them" if code == "conflict" else "no version matches"
            fail(depth, Unsolved(code, f"{name}: {why}: {asks}; {url} lists {listed}"
                                 + (" (one version per package)" if code == "conflict" else ""),
                                 [w.text() for w in reqs]))
            return
        live = [x for x in match if not x.yanked or (url, name, x.vers) in locked]
        if not live:
            fail(depth, Unsolved("yanked", f"{asks}: every {name} version that matches is yanked "
                                 f"({', '.join(str(x.vers) for x in match)})", [w.text() for w in reqs]))
            return
        if pdk_check is not None:
            why = [f"{x.vers}: {pdk_check(x)}" for x in live if pdk_check(x)]
            if len(why) == len(live):
                fail(depth, Unsolved("pdk", f"{asks}: no {name} version that matches fits this project's PDK ("
                                     + "; ".join(why[:4]) + ")", [w.text() for w in reqs]))

    def search(assign: dict, reqs: dict, pending: list[Want], depth: int) -> dict | None:
        steps[0] += 1
        if steps[0] > _STEPS:
            raise SolveError([Unsolved("too_complex", f"the package requirements did not resolve within {_STEPS} "
                                       "steps: pin some of them (=x.y.z) and try again")])
        if not pending:
            return assign
        w, rest = pending[0], pending[1:]
        key = (w.index, w.package)
        other = next((k for k in assign if k[1] == w.package and k[0] != w.index), None)
        if other is not None:
            fail(depth, Unsolved("two_indexes", f"{w.package}: from two indexes, {other[0]} ({' and '.join(x.text() for x in reqs[other])}) "
                                 f"and {w.index} ({w.text()}): one index per package name",
                                 [*(x.text() for x in reqs[other]), w.text()]))
            return None
        now = [*reqs.get(key, []), w]
        if key in assign:
            if w.req.matches(assign[key].vers):
                return search(assign, {**reqs, key: now}, rest, depth + 1)
            explain(key, now, depth)
            return None
        cands = candidates(key, now)
        if pdk_check is not None:
            cands = [c for c in cands if not pdk_check(c)]
        if not cands:
            explain(key, now, depth)
            return None
        for line in cands:
            more = [Want(d.local, d.package, d.req, d.index or w.index, (*w.chain, line.label)) for d in line.deps]
            got = search({**assign, key: line}, {**reqs, key: now}, rest + more, depth + 1)
            if got is not None:
                return got
        if not any(d >= depth for d, _ in failures):
            explain(key, now, depth)
        return None

    got = search({}, {}, list(wants), 0)
    if got is None:
        deepest = max(d for d, _ in failures) if failures else 0
        seen, out = set(), []
        for d, u in sorted(failures, key=lambda x: -x[0]):
            if d == deepest and u.message not in seen:
                seen.add(u.message)
                out.append(u)
        raise SolveError(out or [Unsolved("unsolved", "the package requirements cannot all be met")])
    return got
