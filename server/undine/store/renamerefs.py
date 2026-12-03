"""References to cells a dependency renamed, and rewriting them (docs/design/packages.md, Cells across versions;
phase 5).

A package's [renames] says which cell became which in a version. After an update, a schematic of the project that
still places `ip/comp/comp.sym` names a symbol the locked tree no longer has; the rewrite sets those instances' symbol to
`ip/comparator/comparator.sym` and changes nothing else. It works from the state, not from the update: `plan` finds the
references the locked manifest's [renames] explains (every version up to the locked one, composed) and that the
locked tree no longer has, so it works after the fact (`pkg renames`), for a dry run against a preview lock and in a
changeset. `before` (the lock before an update, or each lock before one of a changeset's dependency operations, in
order) adds a downgrade's renames (the older manifest's, inverted) and lets each reference say whether the new symbol's
pins differ from the old one's.

    plan(prj, names, lock, before)    Plan: refs (rewritten), unknown (a rename to a cell the package lacks: not
                                      rewritten), other (an intent naming the old cell, a layout copy of it: listed)
    rewritten(text, refs)             the schematic with those instances' symbol set to the new one
    apply_direct(prj, plan, ...)      the command line's rewrite in the project itself
    write(editors, plan, ...)         the files and their records written together (the changeset's and the CLI's)

Only the project's own libraries' schematics are rewritten. Dependencies' schematics, embedded symbols, symbols,
intents and layouts are never touched. Each rewritten schematic gets one `rewrite_refs` record in its library's
operation log (one per file: Undo takes one schematic's rewrite back), all written in one operation.
"""
from __future__ import annotations

import re
import uuid
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path

from undine.store import cellpath

OP = "rewrite_refs"
LISTED = 20               # references a listing names (the rest counted)


@dataclass(frozen=True)
class Ref:
    lib: str
    cell: str
    path: Path
    instance: str                      # the instance's id, as xschem.comp_ids gives it
    dep: str                           # the local name it is placed by
    old: str
    new: str
    version: str | None                # the locked version
    pins_differ: bool | None           # None: the old symbol is not known here (no `before`)
    pins: str = ""                     # celldiff.pins_text of the change

    def public(self) -> dict:
        d = asdict(self)
        d.pop("path")
        return {"lib": d["lib"], "cell": d["cell"], "instance": d["instance"], "dep": d["dep"], "from": d["old"],
                "to": d["new"], "version": d["version"], "pins_differ": d["pins_differ"],
                **({"pins": d["pins"]} if d["pins"] else {})}


@dataclass
class Plan:
    refs: list[Ref] = field(default_factory=list)
    unknown: list[dict] = field(default_factory=list)    # {dep, from, to, why}: placed, not rewritten
    other: list[dict] = field(default_factory=list)      # {lib, cell, where, text}: listed, not rewritten

    def public(self, n: int = LISTED) -> dict:
        """The plan as data a person or an agent reads: bounded, the package's text through depreview.data."""
        return _clean({"refs": [r.public() for r in self.refs[:n]], "refs_more": max(0, len(self.refs) - n),
                       "unknown": self.unknown[:n], "other": self.other[:n]})


def _clean(v):
    from undine.store import depreview
    if isinstance(v, str):
        return depreview.data(v)
    if isinstance(v, dict):
        return {k: _clean(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_clean(x) for x in v]
    return v


def _files(entry: dict) -> dict[str, str] | None:
    from undine.store import locked
    got = locked._stored(entry or {})
    return {p: h for p, (_, h) in got.items()} if got is not None else None


def _manifest(prj_path: Path, name: str, entry: dict):
    from undine.store import locked
    from undine.store import manifest as mf
    try:
        return locked.manifest_of(prj_path, name, entry)
    except (locked.NotAvailable, mf.ManifestError, OSError):
        return None


def _befores(before) -> list[dict]:
    """`before` as a list: None, one lock (entry) or several, oldest first."""
    if before is None:
        return []
    return [b for b in (before if isinstance(before, list) else [before]) if b is not None]


def every_name(man, version: str | None) -> dict[str, str]:
    """{name: newest name} of every name a cell had in `man`'s [renames] for the versions up to `version`, composed
    from each version on (a -> b at 1.1.0 then b -> c at 1.2.0 gives {a: c, b: c}: a schematic may place b, placed
    while 1.1.0 was locked). A name used twice (a -> b at 1.1.0, a new a -> x at 1.2.0) keeps its oldest meaning;
    `pkg renames NAME --from VERSION` tells the newer one. Reference rewriting only: the semver and update reports
    compare two fixed versions (celldiff.renames_between)."""
    from undine.store import celldiff
    out: dict[str, str] = {}
    starts = [None] + [str(v) for v in sorted((man.renames or {}) if man is not None else {})]
    for start in starts:
        for old, new in celldiff.renames_between(None, man, start, version).items():
            out.setdefault(old, new)
    return out


def renames_locked(prj_path: Path, name: str, entry: dict, before: dict | list[dict] | None = None
                   ) -> tuple[dict[str, str], dict[str, str], str | None]:
    """({old: new} the references to which are broken and can be rewritten, {old: new} whose new cell the locked tree
    lacks, the locked version) for dependency `name` locked as `entry`: every name the locked manifest's [renames]
    gave a cell up to its own version, to its newest name (every_name), and, for each of `before` (older lock entries, oldest first: a changeset's update
    and then its downgrade back) that is a newer version (a downgrade), the renames between it and the locked one, a
    later one's winning; kept where the tree has no `old` symbol."""
    from undine.store import celldiff
    from undine.store import locked
    man = _manifest(prj_path, name, entry)
    version = str(man.version) if man is not None else entry.get("version")
    ren = every_name(man, version) if man is not None else {}
    for b in _befores(before):
        if b == entry:
            continue
        man_b = _manifest(prj_path, name, b)
        vb = str(man_b.version) if man_b is not None else b.get("version")
        ren = {**ren, **celldiff.renames_between(man_b, man, vb, version)}
    if not ren:
        return {}, {}, version
    try:
        files = set(locked.files_of(prj_path, name, entry))
    except locked.NotAvailable:
        return {}, {}, version
    ok, missing = {}, {}
    for old, new in ren.items():
        if cellpath.cell_rel(old, cellpath.SYMBOL) in files:
            continue                                   # the old symbol is still there: nothing is broken
        (ok if cellpath.cell_rel(new, cellpath.SYMBOL) in files else missing)[old] = new
    return ok, missing, version


def _own_schematics(prj) -> list[tuple[str, str, Path]]:
    """(library, cell, schematic file) of the project's own writable libraries' schematics (their cell folders;
    cellpath.FlatLayoutError for a library not migrated to them)."""
    from undine.store import deps
    out = []
    for lname, spec in prj.library_specs().items():
        if deps.is_dep(spec):
            continue
        try:
            lib = prj.library(lname)
        except (KeyError, ValueError):
            continue
        if lib.readonly or not lib.path.is_dir():
            continue
        out += [(lname, cell, views[".sch"]) for cell, views in lib.cell_files((".sch",)).items()]
    return out


def _pins(prj_path: Path, name: str, before: list[dict], entry: dict, old: str, new: str
          ) -> tuple[bool | None, str]:
    """Whether the new symbol's pins differ from the old one's (the store's objects of the two trees: the latest of
    `before` that has the old symbol), and how."""
    from undine.store import celldiff
    b = _files(entry)
    ka, kb = cellpath.cell_rel(old, cellpath.SYMBOL), cellpath.cell_rel(new, cellpath.SYMBOL)
    a = next((f for f in (_files(x) for x in reversed(before)) if f is not None and ka in f), None)
    if a is None or b is None or kb not in b:
        return None, ""
    sa, sb = celldiff.Side.stored(a), celldiff.Side.stored(b)
    ch = celldiff.pin_changes(sa.read(ka, celldiff.READ_MAX), sb.read(kb, celldiff.READ_MAX))
    if ch is None:
        return None, ""
    differ = bool(ch["added"] or ch["removed"] or ch["moved"] or ch["dir"])
    return differ, celldiff.pins_text(ch)


def plan(prj, names: list[str] | None = None, lock: dict | None = None, before: dict | list[dict] | None = None
         ) -> Plan:
    """The references of the project's own schematics to cells its dependencies renamed (module docstring). `names`:
    local names (default: every one `lock` has; default lock: the project's undine.lock). `before`: the lock before an
    update, or the locks before each of a changeset's dependency operations, oldest first (a downgrade's renames, and
    pins_differ). Reads schematics as text first and parses only those that name an old symbol; reads the intents and
    layouts (`other`) only when some schematic does."""
    from undine.schematics import xschem
    from undine.store import deps, resolve
    lock = deps.read_lock(prj.path) if lock is None else lock
    g = resolve.lock_graph(lock or {})
    gbs = [resolve.lock_graph(b) for b in _befores(before)]
    out = Plan()
    # local name -> (renames to rewrite, renames to a missing cell, the locked version, its entry, the entry before)
    want: dict[str, tuple[dict, dict, str | None, dict, list[dict]]] = {}
    for id, e in g.entries.items():
        for n in g.names_of(id):
            if names is not None and n not in names:
                continue
            eb = [x for x in (next((gb.entries[i] for i in gb.entries if n in gb.names_of(i)), None) for gb in gbs)
                  if x is not None]
            ok, missing, version = renames_locked(prj.path, n, e, eb)
            if ok or missing:
                want[n] = (ok, missing, version, e, eb)
    if not want:
        return out
    # the old cells by the reference that places them (cellpath.sym_ref: '<dep>/<old>/<old>.sym')
    refs_of = {n: {cellpath.sym_ref(n, o): o for o in {**ok, **missing}} for n, (ok, missing, *_) in want.items()}
    pats = {n: re.compile(rf"\bC \{{({'|'.join(re.escape(r) for r in by)})\}}") for n, by in refs_of.items()}
    pins: dict[tuple[str, str], tuple[bool | None, str]] = {}
    unknown: set[tuple[str, str]] = set()
    for lname, cell, sch in _own_schematics(prj):
        text = sch.read_text(errors="replace")
        hits = {n: {refs_of[n][r] for r in p.findall(text)} for n, p in pats.items()}
        if not any(hits.values()):
            continue
        f = xschem.parse(text)
        ids = xschem.comp_ids(f)
        for i, c in enumerate(f.comps):
            if c.embedded is not None:
                continue
            for n, olds in hits.items():
                ok, missing, version, e, eb = want[n]
                for old in olds:
                    if c.sym != cellpath.sym_ref(n, old):
                        continue
                    if old in missing:
                        unknown.add((n, old))
                        continue
                    new = ok[old]
                    if (n, old) not in pins:
                        pins[(n, old)] = _pins(prj.path, n, eb, e, old, new)
                    differ, how = pins[(n, old)]
                    out.refs.append(Ref(lname, cell, sch, ids[i], n, old, new, version, differ, how))
    for n, old in sorted(unknown):
        new = want[n][1][old]
        out.unknown.append({"dep": n, "from": old, "to": new, "why": f"the package has no cell {new}"})
    if out.refs or out.unknown:
        placed: dict[str, set[tuple[str, str]]] = {}
        for r in out.refs:
            placed.setdefault(r.lib, set()).add((r.dep, r.old))
        out.other = _other(prj, want, placed)
    return out


def _other(prj, want: dict, placed: dict[str, set[tuple[str, str]]]) -> list[dict]:
    """What else names an old cell and is not rewritten: an intent of the project's own cells (a spec's substitute,
    a rule), a layout copy of the old cell (the refresh of layout copies owns those): a layout cell of that name in
    a library whose schematics place the old symbol (`placed`: {lib: {(dep, old)}}), the copy placing it made; only
    those libraries' layouts are read."""
    from undine.store import deps
    out: list[dict] = []
    olds = {(n, o) for n, (ok, *_rest) in want.items() for o in ok}
    if not olds:
        return out
    for lname, spec in prj.library_specs().items():
        if deps.is_dep(spec):
            continue
        try:
            lib = prj.library(lname)
        except (KeyError, ValueError):
            continue
        if not lib.path.is_dir():
            continue
        for cell, views in lib.cell_files((".intent.yaml",)).items():
            text = views[".intent.yaml"].read_text(errors="replace")
            for n, o in sorted(olds):
                if re.search(rf"(?<![\w/]){re.escape(n)}/{re.escape(o)}(?![\w.])", text):
                    out.append({"lib": lname, "cell": cell, "where": "intent",
                                "text": f"names {n}/{o}, which is {n}/{want[n][0][o]} now: edit it"})
        here = placed.get(lname, set())
        if not here:
            continue
        try:
            own = set(lib.layout_cells()[0]) if lib.cell_files((".oas",)) else set()
        except Exception:
            own = set()
        for n, o in sorted(here):
            if o in own:
                out.append({"lib": lname, "cell": o, "where": "layout copy",
                            "text": f"a layout copy of {n}/{o}, which is {n}/{want[n][0][o]} now: not renamed"})
    return out


def rewritten(text: str, refs: list[Ref]) -> str:
    """The schematic `text` with each ref's instance's symbol set to `<dep>/<new>/<new>.sym` (cellpath.sym_ref) and
    nothing else changed,
    written as Undine writes a schematic (xschem.canonical); ValueError when an instance is not there or no longer
    names the old symbol."""
    from undine.schematics import xschem
    f = xschem.parse(text)
    ids = xschem.comp_ids(f)
    at = {k: i for i, k in enumerate(ids)}
    for r in refs:
        i = at.get(r.instance)
        old = cellpath.sym_ref(r.dep, r.old)
        if i is None or f.comps[i].embedded is not None or f.comps[i].sym != old:
            raise ValueError(f"{r.lib}/{r.cell}: instance {r.instance} no longer places {old}: nothing "
                             "was rewritten, look again")
        f.comps[i].sym = cellpath.sym_ref(r.dep, r.new)
    return xschem.dump(xschem.canonical(f))


def by_file(p: Plan) -> dict[tuple[str, str], list[Ref]]:
    out: dict[tuple[str, str], list[Ref]] = {}
    for r in p.refs:
        out.setdefault((r.lib, r.cell), []).append(r)
    return out


def write(editors: dict, p: Plan, actor: str, reason: str, changeset: str | None) -> tuple[list[dict], dict | None]:
    """Writes every schematic `p` rewrites, with one `rewrite_refs` record each in its library's log, together: the
    files and the logs roll back together on a refused lease or a failure (_rollback), a schematic another writer
    changed since it was read refuses the rewrite (DepsBusy), and the records are one operation (live.operation).
    `editors`: {(lib, cell): SchEditor}, held by the caller. Returns (rows {lib, cell, instances, dep, from, to},
    {gseq, opid} of the operation or None outside a changeset)."""
    from undine.schematics import xschem
    from undine.server import live
    from undine.store import oplog
    files = by_file(p)
    plans, records, read = {}, {}, {}
    for key, refs in sorted(files.items()):
        ed = editors[key]
        before = read[key] = ed._text()
        text = rewritten(before, refs)
        deps_ = sorted({r.dep for r in refs})
        records[key] = {"op": OP, "args": {"dep": deps_[0] if len(deps_) == 1 else deps_,
                                           "renames": {f"{r.dep}/{r.old}": f"{r.dep}/{r.new}" for r in refs},
                                           "version": refs[0].version},
                        "actor": actor, "reason": reason, "changeset": changeset, "cell": key[1],
                        "view": "schematic", "sha": oplog.sha(text),
                        "effects": oplog.diff(xschem.parse(before), xschem.parse(text))}
        plans[key] = text
    if not plans:
        return [], None
    changed = [editors[k] for k in plans]
    for ed in changed:
        ed.log.guard()
    opid = "op-" + uuid.uuid4().hex[:10]
    with _rollback(changed) as appended, live.operation(opid=opid) as committed:
        for key, text in plans.items():
            ed = editors[key]
            ed.log.guard()
            if ed._text() != read[key]:
                from undine.store import deps
                raise deps.DepsBusy(f"{key[0]}/{cellpath.cell_rel(key[1], '.sch')} changed while its references were "
                                    "rewritten "
                                    "(another writer): nothing was rewritten; run it again")
            ed.path.write_text(text)
            appended.wrote[ed.path] = ed.path.read_bytes()
            appended.append((ed.log, ed.log.append(records[key])))
            ed._net_cache = None
    for ed in changed:                                     # the netlists follow (never fails the rewrite)
        ed.resolver.cache.clear()
        ed._sync_netlist()
    rows = [{"lib": k[0], "cell": k[1], "instances": [r.instance for r in refs], "dep": refs[0].dep,
             "from": sorted({cellpath.sym_ref(r.dep, r.old) for r in refs}),
             "to": sorted({cellpath.sym_ref(r.dep, r.new) for r in refs})}
            for k, refs in sorted(files.items())]
    return rows, ({"gseq": committed[0], "opid": opid} if committed else None)


class _Appended(list):
    """(log, record) pairs a rewrite appended, and `wrote`: {path: the bytes it wrote}."""

    def __init__(self):
        super().__init__()
        self.wrote: dict[Path, bytes] = {}


@contextmanager
def _rollback(editors):
    """On a failure, each schematic this rewrite wrote as it was and only this rewrite's records taken out of the
    logs (by seq, under the log's flock): another process's records appended to the same log meanwhile (a server
    beside the command line) are kept, which restoring a snapshot of the whole log would drop. A schematic is put
    back only while it still holds what the rewrite wrote: one another process (a server's adopt, which shares no lock
    with the command line) wrote since is left as that process wrote it. Yields the _Appended list."""
    originals = {ed.path: ed.path.read_bytes() if ed.path.is_file() else None for ed in editors}
    had_log = {ed.log.path: ed.log.path.is_file() for ed in editors}
    appended = _Appended()
    try:
        yield appended
    except BaseException:
        for path, data in originals.items():
            if path not in appended.wrote:
                continue                                   # never written: as it was, or as another writer left it
            try:
                if path.read_bytes() != appended.wrote[path]:
                    continue                               # another writer's since: theirs
            except OSError:
                continue
            if data is None:
                path.unlink(missing_ok=True)
            else:
                path.write_bytes(data)
        for log in {log for log, _ in appended}:
            _drop(log.path, {rec["seq"] for lg, rec in appended if lg is log}, had_log.get(log.path, True))
        raise


def _drop(path: Path, seqs: set[int], created_before: bool = True) -> None:
    import fcntl
    import json
    with path.open("r+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        kept = []
        for line in fh.read().splitlines(keepends=True):
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                r = None
            if not (isinstance(r, dict) and r.get("op") == OP and r.get("seq") in seqs):
                kept.append(line)
        fh.seek(0)
        fh.write("".join(kept))
        fh.truncate()
        if not kept and not created_before:
            path.unlink(missing_ok=True)


def left(p: Plan) -> list[dict]:
    """The rewritten instances a person should look at: those whose new symbol's pins differ from the old one's."""
    return [{"lib": r.lib, "cell": r.cell, "instance": r.instance, "from": cellpath.sym_ref(r.dep, r.old),
             "to": cellpath.sym_ref(r.dep, r.new),
             "why": f"its pins differ from {r.old}'s: {r.pins or 'pins changed'}; check the wiring"}
            for r in p.refs if r.pins_differ]


def apply_direct(prj, p: Plan, actor: str, reason: str) -> list[dict]:
    """The command line's rewrite, in the project itself (not a changeset): each schematic's editor and its library's
    log held in path order, as a multi-file symbol edit holds them, then write(), under the project's dependency lock
    (DepsBusy while another process's dependency operation or rewrite holds it; OpLog.append's flock keeps each
    log's seq one order with a server's appends; a failed rewrite leaves a schematic another process wrote since, such
    as a server's adopt, which shares no lock with it: _rollback). With a server running, its Rewrite button in a changeset is the
    better way (the change is reviewed before it reaches the project)."""
    from undine.schematics import xschem
    from undine.schematics.schedit import SchEditor
    from undine.store import deps
    from undine.store.oplog import OpLog
    keys = sorted(by_file(p))
    if not keys:
        return []
    logs: dict[str, OpLog] = {}
    editors = {}
    for lib, cell in keys:
        log = logs.setdefault(lib, OpLog(prj.path / "history" / f"{lib}.jsonl"))
        editors[(lib, cell)] = SchEditor(prj.library(lib).cell_path(cell, ".sch"),
                                         xschem.SymbolResolver(prj.symbol_paths()), log)
    with ExitStack() as stack:
        stack.enter_context(deps._deps_lock(prj.path, wait=False))
        for ed in sorted(editors.values(), key=lambda ed: str(ed.path.resolve())):
            stack.enter_context(ed.lock)
        for log in sorted(logs.values(), key=lambda log: str(log.path)):
            stack.enter_context(log.lock)
        rows, _ = write(editors, p, actor, reason, None)
    return rows
