"""What a package's cells did between two of its trees (docs/design/packages.md, Cells across versions; phase 5).

The update report (`pkg update`, the review of a dependency operation: store/depreview.py) and the semver report
compare a package's cells across two versions with the functions here. They are pure: the trees are {path: object}
maps, and bytes are read only through a Side's `read` (the store's objects, size-capped), never from a working copy.

    renames_between(old, new, v_old, v_new)   {old cell: new cell} the manifests' [renames] say between two versions:
                                              forward from the newer manifest, a downgrade from the older one inverted
    cells(a, b, renames, exports)             per cell what changed: {cell, do: renamed | del | mod | add, from?,
                                              views, exported?, symbol?, intent?, layout?}, renames first
    pin_changes(old, new)                     a symbol's pins added, removed, moved and turned around
    intent_specs(old, new)                    an intent's spec items added, removed and changed (by id)

A renamed cell is compared with the old name's files suffix by suffix (comp.sym with comparator.sym), so `views` lists
what differs and a pure rename has `views: []`. A layout file holds its top cell's name, so a renamed layout always
differs in its bytes: its geometry is compared with the cell renamed (KLayout, layout_same) and the row's `layout`
says `changed: null` with why when that cannot be done; the layout view is then not listed as changed.
"""
from __future__ import annotations

import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

VIEWS: dict[str, str] = {".sch": "schematic", ".sym": "symbol", ".oas": "layout", ".gds": "layout", ".v": "rtl",
                         ".sv": "rtl", ".svh": "rtl", ".vh": "rtl"}
COMPOUND: dict[str, str] = {".netlist.yaml": "netlist", ".intent.yaml": "intent", ".intent.json": "intent"}
READ_MAX = 4 * 1024 * 1024          # a symbol or intent file read for its detail at most (bigger: its view only)
LAYOUT_MAX = 20 * 1024 * 1024       # a layout compared or summarised at most
RENAMED_LAYOUT = ("a renamed layout differs in its bytes (the file holds the cell's name); its geometry could not be "
                  "compared here")


@dataclass(frozen=True)
class Side:
    """One tree: {path: object hex (the SHA-256 of the file's bytes)} and how to read a file's bytes (None when it
    cannot be read, or is larger than the cap asked)."""
    files: dict[str, str]
    read: Callable[[str, int], bytes | None]

    @staticmethod
    def stored(files: dict[str, str] | None) -> "Side":
        """The tree as the store holds it: a file's bytes are its object's, read when it is at most `cap` bytes;
        never raises."""
        files = dict(files or {})

        def read(path: str, cap: int) -> bytes | None:
            from undine.store import cas
            h = files.get(path)
            if h is None:
                return None
            try:
                p = cas.object_path(h)
                if p.stat().st_size > cap:
                    return None
                return p.read_bytes()
            except (OSError, cas.StoreError):
                return None
        return Side(files, read)


def view_of(path: str) -> tuple[str, str, str] | None:
    """(cell, view, suffix) of a library file at the top of a tree (comp.sym: comp, symbol, .sym); None for anything
    else (a README, a model file, a file in a folder)."""
    if "/" in path:
        return None
    for suffix, view in COMPOUND.items():
        if path.endswith(suffix) and len(path) > len(suffix):
            return path[:-len(suffix)], view, suffix
    p = Path(path)
    return (p.stem, VIEWS[p.suffix], p.suffix) if p.suffix in VIEWS and p.stem else None


def by_cell(files: dict[str, str] | None) -> dict[str, dict[str, tuple[str, str, str]]]:
    """{cell: {suffix: (view, path, object)}} of a tree's library files."""
    out: dict[str, dict[str, tuple[str, str, str]]] = {}
    for p, h in (files or {}).items():
        if (cv := view_of(p)) is not None:
            out.setdefault(cv[0], {})[cv[2]] = (cv[1], p, h)
    return out


# ------------------------------------------------------------------ [renames] across versions


def _step(out: dict[str, str], table: dict) -> dict[str, str]:
    """{first name: name now} after one version's [renames] table, all of whose pairs apply at once (a swap
    {a = "b", b = "a"} swaps); a name that is its first name again is dropped."""
    now = set(out.values())
    nxt = {k: str(table.get(v, v)) for k, v in out.items()}
    for a, b in table.items():
        if str(a) not in now and str(a) not in nxt:
            nxt[str(a)] = str(b)
    return {k: v for k, v in nxt.items() if k != v}


def _injective(m: dict[str, str]) -> dict[str, str]:
    """The pairs of `m` whose new name only one old name takes (the others say nothing that can be told)."""
    seen: dict[str, int] = {}
    for v in m.values():
        seen[v] = seen.get(v, 0) + 1
    return {k: v for k, v in m.items() if seen[v] == 1}


def _composed(manifest, lo, hi) -> dict[str, str]:
    """The [renames] of `manifest` for the versions after `lo` up to `hi` (None: no bound), applied in order."""
    out: dict[str, str] = {}
    for ver, table in sorted((getattr(manifest, "renames", None) or {}).items(), key=lambda kv: kv[0]):
        try:
            if (lo is not None and not lo < ver) or (hi is not None and hi < ver):
                continue
        except TypeError:
            continue
        out = _step(out, table or {})
    return _injective(out)


def renames_between(old_man, new_man, old_v: str | None, new_v: str | None) -> dict[str, str]:
    """{cell in the old version: its name in the new one}. Forward (the new version not older): the new manifest's
    [renames] for the versions after old_v up to new_v. A downgrade: the old manifest's for the versions after new_v
    up to old_v, inverted. None: no bound on that side; a version that does not parse: {}."""
    from undine.store import semver
    try:
        lo = semver.Version.parse(old_v) if old_v else None
        hi = semver.Version.parse(new_v) if new_v else None
    except (semver.SemverError, ValueError, TypeError):
        return {}
    if lo is not None and hi is not None and hi < lo:
        if old_man is None:
            return {}
        back = _composed(old_man, hi, lo)
        return {v: k for k, v in back.items()}
    return _composed(new_man, lo, hi) if new_man is not None else {}


# ------------------------------------------------------------------ details of a changed view


def symbol_pins(data: bytes) -> list[dict]:
    """[{name, dir, x, y}] of a symbol file's pins."""
    from undine.schematics import schematic, xschem
    f = xschem.parse(data.decode("utf-8", errors="replace"))
    return [{"name": p.name, "dir": p.dir, "x": p.x, "y": p.y} for p in schematic.sym_pins(f)]


def pin_changes(old: bytes | None, new: bytes | None) -> dict | None:
    """{added, removed, moved, dir: [{pin, from, to}]} between two symbol files; None when one cannot be read."""
    if old is None or new is None:
        return None
    try:
        a = {p["name"]: p for p in symbol_pins(old)}
        b = {p["name"]: p for p in symbol_pins(new)}
    except Exception:
        return None
    both = sorted(set(a) & set(b))
    return {"added": sorted(set(b) - set(a)), "removed": sorted(set(a) - set(b)),
            "moved": [n for n in both if (a[n]["x"], a[n]["y"]) != (b[n]["x"], b[n]["y"])],
            "dir": [{"pin": n, "from": a[n]["dir"], "to": b[n]["dir"]} for n in both if a[n]["dir"] != b[n]["dir"]]}


def pins_text(ch: dict | None) -> str:
    """A symbol's pin changes in words: "pins + en, - b, moved out, out inout (was out)"; "" when none."""
    if not ch:
        return ""
    parts = []
    if ch.get("added"):
        parts.append("+ " + ", ".join(ch["added"]))
    if ch.get("removed"):
        parts.append("- " + ", ".join(ch["removed"]))
    if ch.get("moved"):
        parts.append("moved " + ", ".join(ch["moved"]))
    for d in ch.get("dir") or []:
        parts.append(f"{d['pin']} {d['to']} (was {d['from']})")
    return ("pins " + ", ".join(parts)) if parts else ""


def _no_alias_loader():
    import yaml

    class NoAlias(yaml.SafeLoader):
        """A package's intent file read without YAML aliases: a nest of them ("billion laughs") would make comparing
        two files' items take exponential time."""

        def compose_node(self, parent, index):
            if self.check_event(yaml.AliasEvent):
                raise yaml.YAMLError("an alias in a package's intent file")
            return super().compose_node(parent, index)
    return NoAlias


def _spec_items(data: bytes) -> dict[str, dict] | None:
    """{id: item} of an intent file's spec items (its `items` and each view's), None when it cannot be read: a file
    that does not parse, uses YAML aliases, or whose items are not lists."""
    import json

    import yaml
    try:
        text = data.decode("utf-8", errors="replace")
        doc = json.loads(text) if text.lstrip().startswith("{") else yaml.load(text, Loader=_no_alias_loader())
        if doc is None:
            return {}
        if not isinstance(doc, dict):
            return None
        lists = [doc.get("items")]
        views = doc.get("views")
        if views is not None and not isinstance(views, dict):
            return None
        lists += [sec.get("items") for sec in (views or {}).values() if isinstance(sec, dict)]
        if any(x is not None and not isinstance(x, list) for x in lists):
            return None
        return {str(it["id"]): it for x in lists for it in x or []
                if isinstance(it, dict) and it.get("kind") == "spec" and it.get("id")}
    except Exception:
        return None


def intent_specs(old: bytes | None, new: bytes | None) -> dict | None:
    """{specs_added, specs_removed, specs_changed} (spec item ids) between two intent files; None when one cannot be
    read."""
    if old is None or new is None:
        return None
    a, b = _spec_items(old), _spec_items(new)
    if a is None or b is None:
        return None
    return {"specs_added": sorted(set(b) - set(a)), "specs_removed": sorted(set(a) - set(b)),
            "specs_changed": sorted(k for k in set(a) & set(b) if a[k] != b[k])}


def layout_same(old: bytes, new: bytes, old_cell: str, new_cell: str, suffix: str = ".oas") -> bool | None:
    """Whether two layout files hold the same geometry once the old one's cell `old_cell` is named `new_cell`
    (KLayout's LayoutDiff); None when that cannot be told (no KLayout here, a file it cannot read, no such cell)."""
    try:
        import klayout.db as kdb
    except Exception:
        return None
    try:
        with tempfile.TemporaryDirectory(prefix="celldiff-") as d:
            pa, pb = Path(d) / f"a{suffix}", Path(d) / f"b{suffix}"
            pa.write_bytes(old)
            pb.write_bytes(new)
            la, lb = kdb.Layout(), kdb.Layout()
            la.read(str(pa))
            lb.read(str(pb))
            cell = la.cell(old_cell)
            if cell is None or lb.cell(new_cell) is None:
                return None
            cell.name = new_cell
            return bool(kdb.LayoutDiff().compare(la, lb, 0))
    except Exception:
        return None


# ------------------------------------------------------------------ per cell


_ORDER = {"renamed": 0, "del": 1, "mod": 2, "add": 3}


def _views(x: dict[str, tuple[str, str, str]]) -> list[str]:
    return sorted({v for v, _, _ in x.values()})


def cells(a: Side | None, b: Side, renames: dict[str, str], exports=None, *, old_exports=None,
          layout: Callable[[bytes], dict | None] | None = None,
          same_layout: Callable[[bytes, bytes, str, str, str], bool | None] | None = layout_same) -> list[dict]:
    """Per cell, what the change from tree `a` to tree `b` did to it, renamed rows first, then removed, changed and
    added, each by name. A cell of `a` that `renames` names and that `b` no longer has, `b` having the new name, is
    `renamed` (`from` the old name); its views are compared with the old name's files. `exports` (the new manifest's;
    None: every cell is public, as a manifest without [exports] says): each row's `exported`, a removed cell's from
    the old manifest's (`old_exports`, None likewise). `layout`: a hook turning a changed layout's bytes into fields
    of the row's `layout` detail (the semver item's summary), at most LAYOUT_MAX bytes. `same_layout`: how a renamed
    cell's layout is compared (default KLayout's; None: not compared)."""
    old, new = by_cell(a.files if a is not None else {}), by_cell(b.files)
    gone = set(old) - set(new)
    rows: list[dict] = []
    renamed_to: dict[str, str] = {n: o for o, n in renames.items() if o in gone and n in new and n not in old}
    for cell in sorted(set(old) | set(new)):
        if cell in old and cell in new:
            if {s: h for s, (_, _, h) in old[cell].items()} == {s: h for s, (_, _, h) in new[cell].items()}:
                continue
            rows.append(_changed(a, b, cell, cell, old[cell], new[cell], "mod", layout, None))
        elif cell in new:
            was = renamed_to.get(cell)
            if was is not None:
                rows.append(_changed(a, b, was, cell, old[was], new[cell], "renamed", layout, same_layout))
            else:
                rows.append({"cell": cell, "do": "add", "views": _views(new[cell])})
        elif cell not in renamed_to.values():
            rows.append({"cell": cell, "do": "del", "views": _views(old[cell])})
    for r in rows:
        r["exported"] = (old_exports is None or r["cell"] in old_exports) if r["do"] == "del" else (
            exports is None or r["cell"] in exports)
    rows.sort(key=lambda r: (_ORDER[r["do"]], r["cell"]))
    return rows


def _changed(a: Side | None, b: Side, was: str, cell: str, o: dict, n: dict, do: str, layout, same_layout) -> dict:
    """The row of a cell in both trees (`do` mod) or renamed from `was`: the views whose files differ, suffix by
    suffix, with the symbol's pins, the intent's specs and the layout's detail when those changed."""
    row: dict = {"cell": cell, "do": do, **({"from": was} if do == "renamed" else {})}
    views: set[str] = set()
    for suffix in sorted(set(o) | set(n)):
        ho, hn = (o.get(suffix) or (None, None, None))[2], (n.get(suffix) or (None, None, None))[2]
        if ho == hn:
            continue
        view = (o.get(suffix) or n.get(suffix))[0]
        po, pn = (o.get(suffix) or (None, None, None))[1], (n.get(suffix) or (None, None, None))[1]
        if view == "layout":
            if ho is not None and hn is not None:
                if do == "renamed":
                    ob = a.read(po, LAYOUT_MAX) if a is not None else None
                    nb = b.read(pn, LAYOUT_MAX)
                    same = same_layout(ob, nb, was, cell, suffix) if (same_layout and ob is not None
                                                                      and nb is not None) else None
                    if same is True:
                        continue
                    if same is None:
                        row["layout"] = {"changed": None, "why": RENAMED_LAYOUT}
                        continue
                row["layout"] = {"changed": True}
                if layout is not None and (nb := b.read(pn, LAYOUT_MAX)) is not None:
                    try:
                        row["layout"] |= layout(nb) or {}
                    except Exception:
                        pass
            views.add(view)
            continue
        views.add(view)
        if ho is None or hn is None or a is None:
            continue
        if view == "symbol":
            got = pin_changes(a.read(po, READ_MAX), b.read(pn, READ_MAX))
            if got is not None:
                row["symbol"] = got
        elif view == "intent":
            got = intent_specs(a.read(po, READ_MAX), b.read(pn, READ_MAX))
            if got is not None:
                row["intent"] = got
    row["views"] = sorted(views)
    return row


def effective(renames: dict[str, str], old_cells, new_cells) -> dict[str, str]:
    """The renames an update really made: the old cell is in the old tree and not the new one, the new cell in the
    new tree and not the old one (what `cells` reports as renamed)."""
    old_cells, new_cells = set(old_cells), set(new_cells)
    return {o: n for o, n in renames.items() if o in old_cells and o not in new_cells and n in new_cells
            and n not in old_cells}


def placed_name(cell: str, renames: dict[str, str]) -> str:
    """A cell a schematic places, as the update report's used_by names it: "comp (renamed comparator)" for a cell
    the update renamed."""
    return f"{cell} (renamed {renames[cell]})" if cell in renames else cell
