"""The semver report of `pkg check` (docs/design/packages.md, Publishing: against the previous version): which version
came before this one, what changed in the exported cells since (store/semverdiff.py), the part of the version those
changes need raised, and the spec results that changed. Needs no PDK installation, so it runs with --no-run too.

    given(text, version)             --previous parsed and checked (PreviousError, before any run)
    find_previous(...)               the version to compare with: --previous, else the index's newest lower version
                                     that is not yanked nor a pre-release, else the newest lower release tag
                                     that is not of a version the index lists as yanked
    report(r, src, version, ...)     the report's semver field (r: checkreport's problems and warnings)
    add_specs(field, ...)            its spec part, once the runs have filled the cells
    specs_changed(before, after)     the spec results that differ, per (cell, spec id)

The previous version's tree is read from the store when it holds it, else from the publisher's own repository when
it has the commit (no network), else from the index line's repository, and must hash to the line's tree. An index line
of this name from another repository is never fetched: the index's name rule decides who may publish a name.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from undine.store import cas, gitsrc
from undine.store import manifest as mf
from undine.store import semver
from undine.store.semver import Version


class PreviousError(Exception):
    """--previous names no version that can be compared: refused before any report is written."""


@dataclass
class Previous:
    version: Version
    source: str                          # index | tag | option
    commit: str
    tree: str                            # sha256:...
    files: dict
    manifest: mf.Manifest | None
    tag: str | None = None
    index: str | None = None             # the index URL, for a line from an index


def given(text: str | None, version: Version) -> Version | str | None:
    """--previous: None (not given), "none" (a first release) or the version, which must be below this one."""
    if text is None or text == "none":
        return text
    try:
        v = Version.parse(text)
    except semver.SemverError as e:
        raise PreviousError(f"--previous: {e} (or none, for a first release)") from None
    if not v < version:
        raise PreviousError(f"--previous {v} is not below this version {version}")
    return v


# ------------------------------------------------------------------ where the previous version is


def release_tags(src) -> list[tuple[Version, str, str]]:
    """(version, tag, commit) of the repository's release tags of either form (v<version>, <name>-v<version>, the
    manifest's name), highest version first and, for one version, the <name>-v form first; the commit is the tag's
    peeled one. Tags that are not a version, or that git would not take as a revision, are left out."""
    from undine.store import pkgsource
    name = src.manifest.name
    try:
        out = pkgsource._git(src.top, "for-each-ref", "--format=%(refname:strip=2)%09%(*objectname)%09%(objectname)",
                             "refs/tags")
    except gitsrc.GitSourceError:
        return []
    rows = []
    for line in out.splitlines():
        tag, _, rest = line.partition("\t")
        peeled, _, obj = rest.partition("\t")
        if not gitsrc._REV.match(tag):
            continue
        for prefix, rank in ((f"{name}-v", 0), ("v", 1)):
            if tag.startswith(prefix):
                try:
                    v = Version.parse(tag[len(prefix):])
                except semver.SemverError:
                    continue
                rows.append((v, rank, tag, peeled.strip() or obj.strip()))
                break
    rows.sort(key=lambda x: (x[0], -x[1]), reverse=True)
    return [(v, tag, commit) for v, _, tag, commit in rows]


def _same_repository(a: str | None, b: str | None) -> bool:
    """Whether two repository URLs or paths name one repository: user and password, a trailing / and .git and a
    file:// prefix aside; local paths resolved."""
    from undine.store.checkreport import _ANY_USERINFO

    def norm(u: str) -> str:
        u = _ANY_USERINFO.sub(r"\1", u.strip()).rstrip("/").removesuffix(".git")
        u = u.removeprefix("file://")
        if u.startswith(("/", "~", ".")):
            try:
                return str(Path(u).expanduser().resolve())
            except OSError:
                return u
        return u.lower() if "://" in u else u
    return bool(a) and bool(b) and (a == b or norm(a) == norm(b))


def _tag_previous(r, src, below: Version, tags, want: Version | None = None, yanked=()) -> Previous | None:
    """The newest release tag below `below` (or exactly `want`) that is not a pre-release (unless wanted), nor of a
    version the index lists as yanked (`yanked`, unless wanted), and whose tree holds a manifest of this package at
    the tag's version; tags without one, of another version, and yanked ones, are skipped with a warning."""
    from undine.store import pkgsource
    name = src.manifest.name
    for v, tag, commit in tags:
        if want is not None and v != want or want is None and (v.pre or not v < below):
            continue
        if want is None and any(v == y for y in yanked):
            r.warn("semver", f"tag {tag} is of {name} {v}, which the index lists as yanked: skipped")
            continue
        try:
            t = pkgsource.tree(str(src.top), commit, src.subdir, tag)
            m = mf.from_files(t.files, f"{tag}:{src.subdir or '.'}")
        except (gitsrc.GitSourceError, mf.ManifestError, cas.StoreError) as e:
            r.warn("semver", f"tag {tag} cannot be read ({e}): skipped")
            continue
        if m is None or m.name != name:
            r.warn("semver", f"tag {tag} holds no manifest of {name} at {src.subdir or 'the repository top'}: skipped")
            continue
        if m.version != v:
            r.warn("semver", f"tag {tag} holds {name} {m.version}, not {v}: skipped")
            continue
        return Previous(v, "tag", commit, t.hash, t.files, m, tag=tag)
    return None


def _line_tree(src, line, offline: bool) -> tuple[str, dict]:
    """(tree hash, files) of an index line's commit: the store's record when every object is there, else the
    publisher's repository when it has the commit (no network), else the line's repository (not with --offline)."""
    from undine.store import pkgsource
    files = cas.read_tree(line.tree)
    if files is not None and not cas.missing_objects(files):
        return line.tree, files
    if src.top is not None and pkgsource._rev(src.top, line.commit) is not None:
        t = pkgsource.tree(str(src.top), line.commit, line.subdir, line.commit)
    else:
        t = pkgsource.tree(line.git, line.commit, line.subdir, line.commit, network=not offline)
    return t.hash, t.files


def _index_previous(r, src, line, offline: bool, source: str) -> Previous | str:
    """The Previous of an index line, or the problem why it cannot be compared."""
    from undine.store.checkreport import public_url
    name = src.manifest.name
    where = f"{line.commit[:12]}"
    try:
        got, files = _line_tree(src, line, offline)
    except (gitsrc.GitSourceError, cas.StoreError) as e:
        return f"{name} {line.vers} of the index cannot be read at {where} ({e}): the previous version is not known"
    if got != line.tree:
        return (f"the index line of {name} {line.vers} names tree {line.tree}, its repository serves {got} at "
                f"{where}: the previous version cannot be compared")
    try:
        m = mf.from_files(files, f"{name} {line.vers}")
    except mf.ManifestError as e:
        return f"{name} {line.vers} of the index: its manifest cannot be read ({e}): the previous version is not known"
    return Previous(line.vers, source, line.commit, line.tree, files, m, index=public_url(line.index or ""))


def _msg(e, url: str) -> str:
    """An index error's text for the published report: the index's URL in it (a local path, a credentialed URL)
    replaced by its public_url."""
    from undine.store.checkreport import public_url
    text, pub = str(e), public_url(url)
    for u in dict.fromkeys((url, url.removeprefix("file://"))) if url else ():
        text = text.replace(u, pub)
    return text


def _own_lines(r, src, idx) -> list | None:
    """The index's lines of this package from its own repository, newest first (lines from another repository warned
    of and left out); None when the index cannot be read."""
    from undine.store import index as ix
    from undine.store.checkreport import public_url
    m = src.manifest
    try:
        lines = idx.versions(m.name)
    except ix.IndexReadError as e:
        r.warn("semver", f"the index {public_url(idx.url)} cannot be read ({_msg(e, idx.url)}): the previous version is "
                         "taken from the repository's tags")
        return None
    own = []
    for line in lines:
        if _same_repository(line.git, m.repository):
            own.append(line)
        else:
            r.warn("semver", f"the index lists {m.name} {line.vers} from another repository "
                             f"({public_url(line.git, '<local repository>')}): not compared with it (the index's "
                             "name rule decides who may publish a name)")
    return own


def _index(r, url: str, indexes: dict, unread: set, offline: bool):
    """The index copy semver reads, or None (with a warning saying why and that the tags are read instead). The copy
    the dependencies' solve updated in this run is used as it is; otherwise an existing copy is updated (not with
    --offline), and a local index with no copy is fetched; a remote one with no copy is not (pkg index update
    fetches it): checking a package with no dependencies reaches no index on the network."""
    from undine.store import index as ix
    from undine.store.checkreport import public_url
    pub = public_url(url)
    fallback = ": the previous version is taken from the repository's tags, and a version published but not tagged " \
               "there is missed"
    if url in unread:
        r.warn("semver", f"the index {pub} could not be read (see dependencies){fallback}")
        return None
    if url in indexes:
        return indexes[url]
    try:
        i = ix.Index(url)
    except ix.IndexReadError as e:
        r.warn("semver", f"{_msg(e, url)}{fallback}")
        return None
    local = url.startswith(("/", "~", ".", "file:"))     # an scp-style git@host:path is remote
    if offline:
        if not i.fetched():
            r.warn("semver", f"the index {pub} has no local copy (--offline){fallback}")
            return None
        return i
    if not i.fetched() and not local:
        r.warn("semver", f"the index {pub} has no local copy here (`python -m undine pkg index update` fetches "
                         f"it){fallback}")
        return None
    try:
        i.update()
    except ix.IndexReadError as e:
        if not i.fetched():
            r.warn("semver", f"the index {pub} cannot be read ({_msg(e, url)}){fallback}")
            return None
        r.warn("semver", f"the index {pub} could not be updated ({_msg(e, url)}): its local copy is read")
    return i


def find_previous(r, src, version: Version, want, *, index_url: str, indexes: dict, unread: set,
                  offline: bool) -> tuple[Previous | None, str | None, str | None]:
    """(previous, why there is none, the problem that stops the comparison). `want` is given()'s result. Rules:
    --previous none: a first release; --previous VERSION: the index's line of it (yanked too) else its release tag,
    PreviousError when neither has it; by default the index's newest lower version that is not yanked nor a
    pre-release, else (the index lists none, or cannot be read) the newest lower release tag, never one of a version
    the index lists as yanked."""
    from undine.store.checkreport import public_url
    if want == "none":
        return None, "--previous none", None
    m = src.manifest
    idx = _index(r, index_url, indexes, unread, offline)
    lines = _own_lines(r, src, idx) if idx is not None else None
    tags = release_tags(src) if src.top is not None else []
    if isinstance(want, Version):
        line = next((x for x in lines or [] if x.vers == want), None)
        if line is not None:
            got = _index_previous(r, src, line, offline, "option")
            return (got, None, None) if isinstance(got, Previous) else (None, None, got)
        p = _tag_previous(r, src, version, tags, want=want)
        if p is None:
            raise PreviousError(f"--previous {want}: neither the index {public_url(index_url)} nor the repository's "
                                f"tags (v{want}, {m.name}-v{want}) have it")
        p.source = "option"
        return p, None, None
    line = next((x for x in lines or [] if not x.yanked and not x.vers.pre and x.vers < version), None)
    if line is not None:
        got = _index_previous(r, src, line, offline, "index")
        return (got, None, None) if isinstance(got, Previous) else (None, None, got)
    p = _tag_previous(r, src, version, tags, yanked=[x.vers for x in lines or [] if x.yanked])
    if p is not None:
        return p, None, None
    return None, f"the index and the repository's tags list no version below {version}", None


# ------------------------------------------------------------------ the field


def report(r, src, version: Version, tree, *, want, index_url: str, indexes: dict, unread: set,
           offline: bool) -> dict:
    """The semver field (its spec part is add_specs'), problems and warnings into `r` under check "semver". A bump
    smaller than the changes need is a problem, saying the version to use; so are a previous version that cannot be
    read and layouts that cannot be compared. With this version's tree unread (see files) the state is error and no
    second problem is added."""
    out: dict = {"state": "first", "previous": None, "renames": {}, "actual": None, "required": None, "next": None,
                 "changes": [], "specs": {"state": "not_run", "report": None}, "specs_changed": [], "passed": True}
    if tree is None:
        return out | {"state": "error", "why": "this version's tree could not be read (see files)", "passed": False}
    # the previous tree is no live tree (no lock or install names it): the store stays locked shared from reading it
    # through the comparison, so a concurrent gc cannot delete its objects in between
    with cas.store_lock(shared=True):
        return _report(r, src, version, tree, out, want=want, index_url=index_url, indexes=indexes, unread=unread,
                       offline=offline)


def _report(r, src, version: Version, tree, out: dict, *, want, index_url: str, indexes: dict, unread: set,
            offline: bool) -> dict:
    from undine.store import semverdiff
    prev, why, problem = find_previous(r, src, version, want, index_url=index_url, indexes=indexes, unread=unread,
                                       offline=offline)
    if problem is not None:
        r.problem("semver", problem)
        return out | {"state": "error", "why": problem, "passed": False}
    if prev is None:
        return out | {"why": why}
    out["previous"] = {"version": str(prev.version), "source": prev.source, "commit": prev.commit, "tree": prev.tree,
                       "tag": prev.tag, "index": prev.index}
    out["_prev"] = prev                                     # for add_specs; dropped there
    a = semverdiff.Side(prev.version, prev.files, prev.manifest)
    b = semverdiff.Side(version, tree.files, src.manifest)
    changes, warnings, problems = semverdiff.compare(a, b)
    for w in warnings:
        r.warn("semver", w)
    out["renames"] = mf.renames_between(src.manifest, prev.version, version)
    # the renames compare paired (a swap, or an old name still a cell, is compared as itself): add_specs pairs the
    # spec results the same way; dropped there
    out["_paired"] = {c.was: c.cell for c in changes if c.kind == "renamed" and c.was}
    out["changes"] = [c.as_dict(prev.version) for c in changes]
    needs = [c["needs"] for c in out["changes"]] or ["patch"]
    required = max(needs, key=semver.PARTS.index)
    actual = semver.bump_part(prev.version, version)
    nxt = semver.next_version(prev.version, required)
    out.update({"state": "done", "actual": actual, "required": required, "next": str(nxt),
                "passed": semver.enough(prev.version, version, required) and not problems})
    for p in problems:
        r.problem("semver", p)
    if problems:
        out.update({"state": "error", "why": problems[0]})
    if not semver.enough(prev.version, version, required):
        big = [(f"{c['cell']}: " if c["cell"] else "") + c["detail"] for c in out["changes"] if c["needs"] == required]
        shown = "; ".join(big[:3])
        more = f" and {len(big) - 3} more" if len(big) > 3 else ""
        note = " (breaking before 1.0: the minor part)" if prev.version.major == 0 and required == "minor" else ""
        r.problem("semver", f"{version} after {prev.version} ({prev.source}) raises the {actual} part, but the changes "
                            f"need a {required} version ({nxt}){note}: {shown}{more}: raise "
                            "[package] version, or undo the change")
    return out


# ------------------------------------------------------------------ spec results


_ROW_KEYS = ("status", "value", "margin")


def _clean_result(s) -> dict | None:
    """A spec result as the semver field copies it: status a short string, value and margin numbers or null."""
    if not isinstance(s, dict) or not isinstance(s.get("id"), str):
        return None
    num = (lambda v: v if isinstance(v, (int, float)) and not isinstance(v, bool) else None)
    st = s.get("status")
    return {"status": st[:120] if isinstance(st, str) else None, "value": num(s.get("value")),
            "margin": num(s.get("margin"))}


def _results(cells) -> dict[tuple[str, str], dict]:
    """{(cell, spec id): cleaned result} of a report's cells (anything not shaped like one left out)."""
    out = {}
    if not isinstance(cells, dict):
        return out
    for c, e in cells.items():
        specs = e.get("specs") if isinstance(e, dict) else None
        results = specs.get("results") if isinstance(specs, dict) else None
        for s in results if isinstance(results, list) else []:
            row = _clean_result(s)
            if row is not None:
                out[(c, s["id"])] = row
    return out


def specs_changed(before: dict, after: dict, renames: dict[str, str] | None = None) -> list[dict]:
    """A row {cell, id, before, after} per (cell, spec id) whose status, value or margin differs between two reports'
    cells (the margin alone: the limit moved), ids added (before null) or removed (after null) too; a renamed cell's
    results count under its new name. `renames` are the renames semverdiff.compare paired ({old: new}, the old name
    no cell of the new version, the new name none of the old): any other cell is compared as itself."""
    renames = renames or {}
    a = {(renames.get(c, c), i): v for (c, i), v in _results(before).items()}
    b = _results(after)
    out = []
    for key in sorted(set(a) | set(b)):
        x, y = a.get(key), b.get(key)
        if x != y:
            out.append({"cell": key[0], "id": key[1], "before": x, "after": y})
    return out


def _read_report(path: Path, nofollow: bool = False) -> dict | None:
    """The report at `path` (`nofollow`: not through a link as its last part), None when it is no check report."""
    import os

    from undine.store.checkreport import REPORT_MAX
    try:
        fd = os.open(path, os.O_RDONLY | (getattr(os, "O_NOFOLLOW", 0) if nofollow else 0))
        with os.fdopen(fd, "rb") as f:
            data = f.read(REPORT_MAX + 1)
    except OSError:
        return None
    if len(data) > REPORT_MAX:
        return None
    try:
        rep = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    return rep if isinstance(rep, dict) else None


def _identity(rep: dict, prev: Previous, name: str) -> str | None:
    pkg = rep.get("package") if isinstance(rep.get("package"), dict) else {}
    for key, want in (("name", name), ("version", str(prev.version)), ("commit", prev.commit), ("tree", prev.tree)):
        if pkg.get(key) != want:
            return f"it is for {key} {pkg.get(key)!r}, the previous version's is {want!r}"
    return None


def add_specs(field: dict, r, src, cells: dict, *, ran: bool, previous_report: Path | None) -> dict:
    """The spec part of the field: with the runs done, the results that changed since the previous version's report
    (--previous-report FILE, else <project>/.undine/check/<name>-<previous>/undine-check.json, which is not read
    through a link: a clone can carry any), one that is for another package, version, commit or tree warned of and
    not used. Information only."""
    from undine.store import checkreport
    prev = field.pop("_prev", None)
    paired = field.pop("_paired", {})
    if prev is None:
        return field
    # the option's file is named by its file name only (the report is published; the path can be anywhere)
    label = {Path(previous_report): f"<--previous-report {Path(previous_report).name}>"} if previous_report else {}
    if previous_report is not None and not Path(previous_report).is_file():
        r.warn("semver", f"--previous-report {Path(previous_report).name}: no such file")
    if not ran:
        return field
    name = src.manifest.name
    tries = [(Path(previous_report), "option")] if previous_report is not None else []
    try:
        tries.append((checkreport.check_dir(src, prev.version) / checkreport.FILE, "local"))
    except checkreport.CheckDirError as e:
        # the directory by its path in the project; not the target of a link, which can be anywhere
        why = str(e).partition(": remove it")[0].partition(" (")[0]
        r.warn("semver", f"the previous version's report is not read: {why}")
    for path, source in tries:
        if source == "local" and path.is_symlink():
            r.warn("semver", f"the previous report {path} is not used: it is a link")
            continue
        if not path.is_file():
            continue
        rep = _read_report(path, nofollow=source == "local")
        why = "not a check report (JSON, at most REPORT_MAX bytes)" if rep is None else _identity(rep, prev, name)
        if why is not None:
            r.warn("semver", f"the previous report {label.get(path, path)} is not used: {why}")
            continue
        field["specs"] = {"state": "done", "report": source}
        field["specs_changed"] = specs_changed(rep.get("cells"), cells, paired)
        return field
    field["specs"] = {"state": "no_previous_report", "report": None}
    return field
