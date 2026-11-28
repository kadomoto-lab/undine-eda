"""Layout copies of a dependency's cells across an update (docs/design/packages.md, Cells across versions): which of a
consumer library's layout cells are copies of the old version, which of them can be replaced by the new version's
cell (refreshed) and which are listed for the person instead (kept, with why). The decisions only:
LayoutDB.refresh_copies replaces the cells, Changesets._refresh_copies runs both in a changeset.

A copy's origin is what the operation log recorded when it was brought in: the `src` of its `{"k": "c", "do": "add"}`
effect ({"lib", "package"?, "tree"?, "commit"?, "cell"?: the source's name when the copy has another, unit$1 of
unit}), moved on by each refresh record (`args.src` of an `op: dep_update` layout record with `args.refresh`).
Matching is by content with the cells under it (layout.tree_content), against the old version's cell read from the
store: a copy equal to it is unedited and refreshed, one that differs is kept. A copy made before origins were
recorded ({"lib"} alone, or no record) is matched the same way."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:                     # KLayout is read only where layouts are (the command line's report needs none)
    import klayout.db as kdb

LISTED_COPIES = 50        # copies a refresh lists (kept ones first)
LISTED_SUB = 20           # cells per sub-list of a copy (added, placed_by) and unused ones
LISTED_FAILED = 10
WHY = ("edited", "differs", "other_version", "removed", "renamed", "held", "no_old_tree")
_NOT_COPIES = ("own", "pcell", "stdcell")


def origins(records: list[dict]) -> dict[str, dict]:
    """{cell: src} from a library's records still in effect (oplog._net over every record, the floor's too), oldest
    first: a cell brought in with a `src` gets it, one made empty (new_cell) {"own": True}; a refresh record moves the
    cell's origin to the version it took; a drop takes it out (a restore that brings it back is a later add)."""
    out: dict[str, dict] = {}
    for r in records:
        args = r.get("args") if isinstance(r.get("args"), dict) else {}
        if r.get("op") == "dep_update" and r.get("view") == "layout" and args.get("refresh") \
                and isinstance(args.get("cell"), str) and isinstance(args.get("src"), dict):
            out[args["cell"]] = dict(args["src"])
        for e in r.get("effects") or []:
            if not isinstance(e, dict) or e.get("k") != "c" or not isinstance(e.get("cell"), str):
                continue
            if e.get("do") == "add":
                src = e.get("src") if isinstance(e.get("src"), dict) else {}
                if src:
                    out[e["cell"]] = dict(src)
                elif not e.get("kept"):
                    out[e["cell"]] = {"own": True}
            elif e.get("do") == "del" and e.get("drop"):
                out.pop(e["cell"], None)
    return out


def copies_by_origin(log_path: Path, names: list[str], cells: set[str], have: set[str]) -> list[tuple[str, str]]:
    """[(cell here, source cell)] of a library's layout cells `have` that are copies of one of `cells` of the
    dependency installed as `names`, by the origins its log (`log_path`, every record) records; a cell with no
    origin record named as one of `cells` too (a copy from before origins were recorded). What deps.update's and
    the review's used_by list, without reading a layout."""
    from undine.store import oplog
    orig = origins(oplog._net(oplog.OpLog(log_path).history())) if log_path.is_file() else {}
    out = []
    for n in sorted(have):
        o = orig.get(n)
        if o is None:
            if n in cells:
                out.append((n, n))
        elif o.get("lib") in names and not any(o.get(k) for k in _NOT_COPIES):
            s = o.get("cell") if isinstance(o.get("cell"), str) else n
            if s in cells:
                out.append((n, s))
    return out


def version_id(entry: dict | None) -> dict:
    """What a copy's origin records of the lock entry it came from: "package": "<package>@<version>", "tree" (format
    2), "commit", each when the entry has it."""
    e = entry if isinstance(entry, dict) else {}
    out = {}
    if isinstance(e.get("package"), str) and isinstance(e.get("version"), str):
        out["package"] = f"{e['package']}@{e['version']}"
    for k in ("tree", "commit"):
        if isinstance(e.get(k), str):
            out[k] = e[k]
    return out


def label(entry: dict | None, name: str) -> str:
    """'ip@1.0.0', else '<name>@<commit12>'."""
    vid = version_id(entry)
    return vid.get("package") or f"{name}@{(vid.get('commit') or '?')[:12]}"


def src_label(src: dict, name: str) -> str:
    return src.get("package") or (f"{name}@{src['commit'][:12]}" if isinstance(src.get("commit"), str) else name)


def recorded_as(src: dict, vid: dict) -> bool | None:
    """Whether origin `src` names the version `vid`: by package, else tree, else commit (the first both have); None
    when it names none (a copy from before origins were recorded)."""
    for k in ("package", "tree", "commit"):
        if src.get(k) and vid.get(k):
            return src[k] == vid[k]
    return None


def read_tree_layout(d: Path | None) -> kdb.Layout | None:
    """A dependency tree's layout cells (its cell files at the top), None for no tree."""
    import klayout.db as kdb
    from undine.layouts import layoutstore
    if d is None:
        return None
    ly = kdb.Layout()
    ly.dbu = 0.001
    layoutstore.read(d, ly)
    return ly


@dataclass
class Plan:
    replace: list[tuple[str, str]] = field(default_factory=list)   # (cell here, source cell), children first
    kept: list[dict] = field(default_factory=list)                 # {cell, src, why, text}
    unchanged: list[str] = field(default_factory=list)


def _cells(ly: kdb.Layout | None) -> dict[str, kdb.Cell]:
    return {c.name: c for c in ly.each_cell() if not c.is_ghost_cell()} if ly is not None else {}


def plan(layout: kdb.Layout, lib: str, names: list[str], orig: dict[str, dict], old: kdb.Layout | None,
         new: kdb.Layout, old_vid: dict, labels: tuple[str, str], renames: dict[str, str]) -> Plan:
    """What becomes of library `lib`'s copies of the dependency installed as `names` (its local names) when it moves
    from `old` (None: the store no longer has its files) to `new`. A candidate is a cell whose origin names one of
    `names` (its source cell one of the old tree's), or a cell with no origin record named as one of the old tree's
    cells; a cell made here, a PCell variant or a standard cell is none. Each is unchanged (it equals the new
    version's cell already), replaced (it equals the old version's: unedited) or kept: edited / other_version /
    differs (its content is neither; by what its origin names), removed or renamed (the new version has no cell of
    that name), no_old_tree (nothing to tell an edit by), or held (an unedited copy a kept copy places: replacing it
    would change the kept one). `labels`: (old, new) as the texts name them."""
    from undine.layouts.layout import tree_content
    have, oc, nc = _cells(layout), _cells(old), _cells(new)
    memo: dict[int, str] = {}
    omemo: dict[int, str] = {}
    nmemo: dict[int, str] = {}
    frm, to = labels
    dep0 = names[0]
    out = Plan()
    kept: dict[str, dict] = {}
    replace: set[str] = set()
    for name, c in have.items():
        o = orig.get(name)
        if o is not None:
            if o.get("lib") not in names or any(o.get(k) for k in _NOT_COPIES):
                continue
            s, dep = (o.get("cell") if isinstance(o.get("cell"), str) else name), o["lib"]
        else:
            s, dep = name, dep0
            if s not in (oc if old is not None else nc):
                continue
        if o is not None and old is not None and s not in oc and s not in nc:
            continue                                          # a cell of neither version: not this update's
        where = f"{lib}/{name}"
        tc = tree_content(layout, c, memo)
        if s not in nc:
            if renames.get(s) and renames[s] in nc:
                kept[name] = {"cell": name, "src": s, "why": "renamed",
                              "text": f"{s} is renamed {renames[s]} in {to}: {where} is not replaced; place "
                                      f"{dep}/{renames[s]} (and delete {where} once nothing places it)"}
            else:
                kept[name] = {"cell": name, "src": s, "why": "removed",
                              "text": f"{to} has no layout cell {s}: {where} is not replaced"}
        elif tc == tree_content(new, nc[s], nmemo):
            out.unchanged.append(name)
        elif old is None:
            kept[name] = {"cell": name, "src": s, "why": "no_old_tree",
                          "text": f"the store no longer has {frm}'s files: whether {where} was edited cannot be "
                                  f"told, so it is not replaced"}
        elif s in oc and tc == tree_content(old, oc[s], omemo):
            replace.add(name)
        else:
            was = recorded_as(o or {}, old_vid)
            if was is True:
                kept[name] = {"cell": name, "src": s, "why": "edited",
                              "text": f"{where} was edited since it was copied from {frm}: not replaced; compare "
                                      f"it with {dep}/{s}, then delete {where} and place {dep}/{s} again to take "
                                      f"{to}"}
            elif was is False:
                kept[name] = {"cell": name, "src": s, "why": "other_version",
                              "text": f"{where} was copied from {src_label(o, dep)}, not from {frm}: not replaced"}
            else:
                kept[name] = {"cell": name, "src": s, "why": "differs",
                              "text": f"{where} differs from {dep}/{s} of {frm} (edited, or copied from another "
                                      f"version): not replaced"}
    # an unedited copy a kept one places is held: called_cells is the whole tree under a cell
    by_index = {c.cell_index(): n for n, c in have.items()}
    for k in sorted(kept):
        for ci in layout.cell(k).called_cells():
            n = by_index.get(ci)
            if n in replace:
                replace.discard(n)
                o = orig.get(n) or {}
                kept[n] = {"cell": n, "src": o.get("cell") if isinstance(o.get("cell"), str) else n, "why": "held",
                           "text": f"placed by {lib}/{k}, which is kept: {lib}/{n} is not replaced"}
    srcs = {}
    for n in replace:
        o = orig.get(n) or {}
        srcs[n] = o.get("cell") if isinstance(o.get("cell"), str) else n
    out.replace = [(layout.cell(ci).name, srcs[layout.cell(ci).name]) for ci in layout.each_cell_bottom_up()
                   if layout.cell(ci).name in replace]
    out.kept = [kept[n] for n in sorted(kept)]
    out.unchanged.sort()
    return out
