"""Two versions of a package, compared per exported cell (docs/design/packages.md, Publishing: against the previous
version): what changed in each cell's interface and how much of a release that change needs. pkg check's semver
report (store/semvercheck.py) calls it; it reads store objects only (and KLayout for layouts), so the index CI and the
update report can call it on two trees too.

    Side(version, files, manifest)       one version: its store tree and its manifest
    compare(prev, new)                   (changes, warnings, problems), each change with its impact

Kinds (one row each) and their impact:

    removed / unexported                       an exported cell gone, or no longer exported          breaking
    renamed (was)                              gone, with [renames] naming its new cell               addition
    added / exported                           a new exported cell, or one exported now               addition
    symbol_pin_removed / _renamed / _added /   a symbol pin gone, another name at its place, a new    breaking
      _moved, symbol_param_removed             pin, a pin elsewhere, a template parameter gone
    symbol_pin_direction, symbol_changed       a pin's dir; other edits with the same pins             fix
    symbol_removed / symbol_added              the .sym gone / new                                    breaking / addition
    layout_removed / layout_added              the .oas gone / new                                    breaking / addition
    layout_bbox, layout_pin_removed / _moved   the outline; a pin label gone, its shapes elsewhere,   breaking
      / _layer                                 on other metals
    layout_pin_added                           a new pin label                                        addition
    layout_changed                             other layout edits (the hierarchy's content)          fix
    schematic_removed                          the .sch gone: a consumer can no longer netlist it    breaking
    schematic_changed, intent_changed,         the bytes differ, the file added; an intent or netlist  fix
      netlist_changed                            file gone (netlisting reads the .sch again)
    pdk_variant_removed (cell "")              a variant of [pdk] variants dropped                    breaking

A version whose tree is in the flat layout of an Undine before cell folders (cell files at the top, cellpath.flat_of)
cannot be read here: compared with such a predecessor the new version is a baseline, one `layout_format` row
(cell "") that is breaking (a major release; 0.x: a minor one), and no cell is compared.

A cell renamed through [renames] is compared with its old self for every row below `renamed`. Internal cells get no
row: their geometry reaches the exported cells through the layout's content and outline. Without [exports] every cell
is exported but a generated PCell variant (Side.variants), as in the check report's cells.
"""
from __future__ import annotations

import os
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from undine.store import cas, cellpath
from undine.store import manifest as mf
from undine.store import semver
from undine.store.semver import Version

_CELL_SUFFIXES = {".sch": "schematic", ".sym": "symbol", ".oas": "layout", ".sv": "rtl", ".v": "rtl"}
_TEXT_VIEWS = (("schematic", ".sch", "schematic_changed"), ("intent", ".intent.yaml", "intent_changed"),
               ("netlist", ".netlist.yaml", "netlist_changed"))


@dataclass
class Side:
    version: Version
    files: dict                          # {path: (mode, hex)}, a store tree
    manifest: mf.Manifest | None

    @property
    def cells(self) -> dict[str, list[str]]:
        """{cell: views} of the tree's cell folders (cellpath.cells_of)."""
        out: dict[str, list[str]] = {}
        for c, views in cellpath.cells_of(self.files, tuple(_CELL_SUFFIXES)).items():
            for suf, view in _CELL_SUFFIXES.items():
                if suf in views and view not in out.setdefault(c, []):
                    out[c].append(view)
        return dict(sorted(out.items()))

    def file(self, cell: str, suffix: str):
        """The tree's entry (mode, hex) of `cell`'s view with `suffix`, None when it has none."""
        return self.files.get(cellpath.cell_rel(cell, suffix))

    def flat(self) -> bool:
        """Whether the tree is in the layout before cell folders: cell files at its top and no cell folder."""
        return bool(cellpath.flat_of(self.files, tuple(_CELL_SUFFIXES))) and not self.cells

    def layout_files(self) -> dict:
        """{path: entry} of the tree's layout files (each '<cell>/<cell>.oas')."""
        return {cellpath.cell_rel(c, ".oas"): self.file(c, ".oas") for c, v in self.cells.items() if "layout" in v}

    _variants: set[str] | None = field(default=None, init=False, repr=False, compare=False)

    def exported(self) -> set[str]:
        """The cells a consumer may place: [exports], else (or without a manifest) every cell but the generated PCell
        variants (variants()), as the check report's cells say: a variant regenerated under another name is no cell
        removed and added, its parent's layout shows the change."""
        cells = set(self.cells)
        ex = self.manifest.exports if self.manifest is not None else None
        return cells - self.variants() if ex is None else cells & set(ex)

    def variants(self) -> set[str]:
        """The cells taken as generated PCell variants when [exports] is absent (checkreport's rule,
        variant_candidate: a layout and nothing else, no intent file, and sdl.generated_cells says so); none when no
        cell is a layout only or the layouts cannot be read (the layout comparison then says why)."""
        if self._variants is None:
            from undine.store import checkreport
            only = {c for c, v in self.cells.items() if v == ["layout"] and self.file(c, ".intent.yaml") is None}
            self._variants = set()
            if only:
                tmp = Path(tempfile.mkdtemp(prefix="undine-semverdiff-"))
                try:
                    cas.install(self.layout_files(), tmp / "lib")
                    self._variants = only & (checkreport._generated(tmp / "lib") or set())
                except (OSError, cas.StoreError):
                    pass
                finally:
                    shutil.rmtree(tmp, ignore_errors=True)
        return self._variants

    def text(self, path: str) -> str | None:
        """The file's text; None when the tree has no such file, or its store object cannot be read."""
        e = self.files.get(path)
        if e is None:
            return None
        try:
            return cas.object_path(e[1]).read_bytes().decode("utf-8", "replace")
        except OSError:
            return None


@dataclass
class Change:
    cell: str
    kind: str
    view: str | None                     # symbol | layout | schematic | intent | netlist | None
    detail: str                          # one sentence for people
    impact: str                          # fix | addition | breaking
    was: str | None = None               # the old name, for kind renamed

    def as_dict(self, prev: Version) -> dict:
        return {"cell": self.cell, "kind": self.kind, "view": self.view, "detail": self.detail,
                "impact": self.impact, "needs": semver.needed_part(prev, self.impact), "was": self.was}


# ------------------------------------------------------------------ symbols


def _sym(side: Side, cell: str):
    from undine.schematics import xschem
    text = side.text(cellpath.cell_rel(cell, ".sym"))
    if text is None:
        return None
    try:
        return xschem.parse(text)
    except Exception:
        return None


def _symbol(cell: str, old: str, prev: Side, new: Side) -> list[Change]:
    from undine.schematics.schematic import sym_pins, sym_template
    a, b = prev.file(old, ".sym"), new.file(cell, ".sym")
    if a is None and b is None or (a and b and a[1] == b[1]):
        return []
    if b is None:
        return [Change(cell, "symbol_removed", "symbol", "the symbol was removed", "breaking")]
    if a is None:
        return [Change(cell, "symbol_added", "symbol", "a symbol was added", "addition")]
    sa, sb = _sym(prev, old), _sym(new, cell)
    if sa is None or sb is None:
        return [Change(cell, "symbol_changed", "symbol", "the symbol changed (it cannot be read or does not "
                       "parse)", "breaking")]
    pa = {p.name: p for p in sym_pins(sa)}
    pb = {p.name: p for p in sym_pins(sb)}
    out: list[Change] = []
    added = [n for n in pb if n not in pa]
    for n, p in pa.items():
        if n in pb:
            q = pb[n]
            if (p.x, p.y) != (q.x, q.y):
                out.append(Change(cell, "symbol_pin_moved", "symbol", f"symbol pin {n} moved from ({p.x:g}, {p.y:g}) "
                                  f"to ({q.x:g}, {q.y:g}): wires drawn to it no longer reach it", "breaking"))
            if p.dir != q.dir:
                out.append(Change(cell, "symbol_pin_direction", "symbol", f"symbol pin {n} is now {q.dir} (was "
                                  f"{p.dir})", "fix"))
            continue
        twin = next((m for m in added if (pb[m].x, pb[m].y) == (p.x, p.y)), None)
        if twin is not None:
            added.remove(twin)
            out.append(Change(cell, "symbol_pin_renamed", "symbol", f"symbol pin {n} renamed to {twin}", "breaking"))
        else:
            out.append(Change(cell, "symbol_pin_removed", "symbol", f"symbol pin {n} removed", "breaking"))
    for n in added:
        out.append(Change(cell, "symbol_pin_added", "symbol", f"symbol pin {n} added: it floats where the symbol is "
                          "already placed", "breaking"))
    gone = sorted(set(sym_template(sa)) - set(sym_template(sb)))
    if gone:
        out.append(Change(cell, "symbol_param_removed", "symbol", f"symbol parameter(s) {', '.join(gone)} removed "
                          "from its template: instances that set them break", "breaking"))
    if not out:
        out.append(Change(cell, "symbol_changed", "symbol", "the symbol changed, its pins did not", "fix"))
    return out


# ------------------------------------------------------------------ layouts


class _Library:
    """One side's layouts, read once with KLayout: every .oas of the tree installed and read (ghosts resolved)."""

    def __init__(self, side: Side):
        from undine.pdks import pdkprofile
        self.side = side
        self.dir = Path(tempfile.mkdtemp(prefix="undine-semverdiff-"))
        self.layout = None
        self.error: str | None = None
        p = side.manifest.pdk if side.manifest is not None else None
        self.profile = pdkprofile.for_pdk(p.variants[0] if p and p.variants else None, p.family if p else None)

    def open(self):
        import klayout.db as kdb

        from undine.layouts import layoutstore
        if self.layout is None and self.error is None:
            oas = self.side.layout_files()
            try:
                cas.install(oas, self.dir / "lib")
                ly = kdb.Layout()
                layoutstore.read(self.dir / "lib", ly)
                self.layout = ly
            except Exception as e:                  # a file KLayout cannot read, a damaged store object
                self.error = f"{self.side.version}: its layouts cannot be read ({self._local(str(e))})"
        return self.layout

    def _local(self, text: str) -> str:
        """`text` with this library's temporary directory left out (the report is published): a file of it by its
        name in the package, the directory itself as <layouts>."""
        for d in sorted({str(self.dir), os.path.realpath(self.dir)}, key=len, reverse=True):
            text = text.replace(os.path.join(d, "lib") + os.sep, "").replace(d, "<layouts>")
        return text

    def close(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def facts(self, cell: str):
        """(outline, content, {pin name: (metals, boxes)}, ghosts placed, whether the profile has pin layers) of a
        cell, None when it is not in the layout."""
        from undine.layouts import layout as lyt
        from undine.layouts import layoutpins
        ly = self.open()
        c = ly.cell(cell) if ly is not None else None
        if c is None or c.is_ghost_cell():
            return None
        boundary = self.profile.layers.get("prBoundary") if getattr(self.profile, "layers", None) else None
        pins: dict[str, tuple[set, tuple]] = {}
        for name, ps in layoutpins.cell_pins(ly, c, layoutpins.pin_layers(self.profile)).items():
            pins[name] = ({p.metal for p in ps}, tuple(sorted((p.metal, b) for p in ps for b in p.boxes)))
        ghosts = sorted({ly.cell(ci).name for ci in c.called_cells() if ly.cell(ci).is_ghost_cell()})
        return (layoutpins.outline(ly, c, tuple(boundary) if boundary else None), lyt.tree_content(ly, c), pins,
                ghosts, bool(layoutpins.pin_layers(self.profile)))


def _layout(cell: str, old: str, a: _Library, b: _Library, ghosts: set) -> list[Change]:
    fa, fb = a.facts(old), b.facts(cell)
    if fa is None or fb is None:
        return []
    (ba, ca, pa, ga, la), (bb, cb, pb, gb, lb) = fa, fb
    ghosts.update(ga + gb)
    out: list[Change] = []
    if ba != bb:
        out.append(Change(cell, "layout_bbox", "layout", f"the layout's outline is {_box(bb)} (was {_box(ba)})",
                          "breaking"))
    if la and lb:
        for n in sorted(pa):
            if n not in pb:
                out.append(Change(cell, "layout_pin_removed", "layout", f"layout pin {n} removed", "breaking"))
            elif pa[n][0] != pb[n][0]:
                out.append(Change(cell, "layout_pin_layer", "layout", f"layout pin {n} is on "
                                  f"{', '.join(sorted(pb[n][0]))} (was {', '.join(sorted(pa[n][0]))})", "breaking"))
            elif pa[n][1] != pb[n][1]:
                out.append(Change(cell, "layout_pin_moved", "layout", f"layout pin {n} moved: its shapes are "
                                  f"{_boxes(pb[n][1])} (were {_boxes(pa[n][1])})", "breaking"))
        for n in sorted(set(pb) - set(pa)):
            out.append(Change(cell, "layout_pin_added", "layout", f"layout pin {n} added", "addition"))
    if not out and ca != cb:
        out.append(Change(cell, "layout_changed", "layout", "the layout changed, its outline and pins did not", "fix"))
    return out


def _box(b) -> str:
    return "nothing" if b is None else f"({b[0]:g}, {b[1]:g}; {b[2]:g}, {b[3]:g})"


def _boxes(bs) -> str:
    return ", ".join(f"{m} {_box(b)}" for m, b in bs[:3]) + (" ..." if len(bs) > 3 else "") if bs else "none"


# ------------------------------------------------------------------ the comparison


def _text_views(cell: str, old: str, prev: Side, new: Side) -> list[Change]:
    """The schematic, intent and netlist rows: a fix, but the schematic removed, which is breaking (the netlister
    reads the cell's subcircuit from it, so a consumer placing the cell can no longer netlist or simulate it)."""
    out = []
    for view, suf, kind in _TEXT_VIEWS:
        a, b = prev.file(old, suf), new.file(cell, suf)
        if (a or b) and (a or (None, None))[1] != (b or (None, None))[1]:
            what = "added" if a is None else "removed" if b is None else "changed"
            if view == "schematic" and what == "removed":
                out.append(Change(cell, "schematic_removed", view, "the schematic removed: placing the cell no "
                                  "longer netlists or simulates", "breaking"))
            else:
                out.append(Change(cell, kind, view, f"the {view} {what}", "fix"))
    return out


def _rename_warnings(prev: Side, new: Side) -> list[str]:
    """What is wrong with the [renames] entries of the range (prev, new]: an old name prev lacks (and no earlier entry
    of the range made), a new name this version lacks (and no later entry renames on), an old name still a cell."""
    out = []
    made: set[str] = set()
    m = new.manifest
    entries = sorted(((v, t) for v, t in (m.renames if m is not None else {}).items()
                      if prev.version < v <= new.version), key=lambda kv: kv[0])
    later = {str(a) for _, t in entries for a in t}
    for v, t in entries:
        for a, b in t.items():
            where = f'[renames] "{v}".{a}'
            if a not in prev.cells and a not in made:
                out.append(f"{where}: version {prev.version} has no cell {a}")
            if b not in new.cells and b not in later:
                out.append(f"{where}: this version has no cell {b}")
            if a in new.cells:
                out.append(f"{where}: {a} is still a cell of this version: it is compared as itself")
            made.add(b)
    return out


def compare(prev: Side, new: Side) -> tuple[list[Change], list[str], list[str]]:
    """(changes, warnings, problems) between two versions, for every cell exported by either, ordered by cell; the
    renames are new's [renames] for the versions after prev's up to new's (manifest.renames_between). Problems: KLayout
    missing while an exported cell has a layout on either side, a layout that cannot be read."""
    if prev.flat():
        return [Change("", "layout_format", None, f"version {prev.version} keeps its cells at the top of the package "
                       "(the layout before cell folders), which this Undine cannot read: this version is a new "
                       "baseline with cell folders (<cell>/<cell>.sym), so it needs a major release (0.x: a minor "
                       "one), and its cells are not compared", "breaking")], [], []
    renames = mf.renames_between(new.manifest, prev.version, new.version)
    warnings = _rename_warnings(prev, new)
    problems: list[str] = []
    pc, nc = prev.cells, new.cells
    pe, ne = prev.exported(), new.exported()
    pairs: list[tuple[str, str]] = []                # (new name, old name) compared view by view
    rows: list[Change] = []
    targets = set()
    for x in sorted(pe):
        if x in nc:
            if x in ne:
                pairs.append((x, x))
            else:
                rows.append(Change(x, "unexported", None, f"{x} is no longer in [exports]", "breaking"))
            continue
        y = renames.get(x)
        if y is not None and y in ne and y not in pc:
            targets.add(y)
            rows.append(Change(y, "renamed", None, f"{x} renamed to {y} ([renames])", "addition", was=x))
            pairs.append((y, x))
        else:
            rows.append(Change(x, "removed", None, f"exported cell {x} removed"
                               + ("" if y is None else f" ([renames] names {y}, which this version does not export)"),
                               "breaking"))
    for y in sorted(ne - pe - targets):
        if y in pc:
            rows.append(Change(y, "exported", None, f"{y} is exported now", "addition"))
        else:
            rows.append(Change(y, "added", None, f"exported cell {y} added", "addition"))
    for y, x in pairs:
        rows += _symbol(y, x, prev, new)
        a, b = prev.file(x, ".oas"), new.file(y, ".oas")
        if a and not b:
            rows.append(Change(y, "layout_removed", "layout", "the layout was removed", "breaking"))
        elif b and not a:
            rows.append(Change(y, "layout_added", "layout", "a layout was added", "addition"))
        rows += _text_views(y, x, prev, new)
    def oas(side: Side) -> dict:
        return {k: v[1] for k, v in side.layout_files().items()}
    # any cell file changed: an exported cell's layout may change through a cell it places, so all are compared
    laid = [(y, x) for y, x in pairs if prev.file(x, ".oas") and new.file(y, ".oas")]
    if laid and (oas(prev) != oas(new) or any(x != y for y, x in laid)):
        rows += _layouts(laid, prev, new, warnings, problems)
    pv = set(prev.manifest.pdk.variants) if prev.manifest is not None and prev.manifest.pdk else set()
    nv = set(new.manifest.pdk.variants) if new.manifest is not None and new.manifest.pdk else set()
    for v in sorted(pv - nv):
        rows.append(Change("", "pdk_variant_removed", None, f"PDK variant {v} is no longer in [pdk] variants",
                           "breaking"))
    rows.sort(key=lambda c: c.cell)                  # stable: within a cell, the order the rows were found in
    return rows, warnings, problems


def _layouts(laid: list[tuple[str, str]], prev: Side, new: Side, warnings: list[str],
             problems: list[str]) -> list[Change]:
    """The layout rows of the cells whose .oas differs, both libraries read with KLayout."""
    try:
        import klayout.db  # noqa: F401
    except ImportError:
        problems.append(f"KLayout's Python module is not available here: the layouts of "
                        f"{', '.join(y for y, _ in laid)} cannot be compared")
        return []
    a, b = _Library(prev), _Library(new)
    out: list[Change] = []
    ghosts: set[str] = set()
    try:
        a.open()
        b.open()
        for lib in (a, b):
            if lib.error:
                problems.append(lib.error)
        if a.error or b.error:
            return []
        for y, x in laid:
            out += _layout(y, x, a, b, ghosts)
        if not (_pin_layers(a) and _pin_layers(b)):
            warnings.append("layout pins are not compared: the package names no PDK whose profile has pin label "
                            "layers ([pdk] family)")
    finally:
        a.close()
        b.close()
    if ghosts:
        warnings.append(f"the layouts place {', '.join(sorted(ghosts)[:8])}" + (" ..." if len(ghosts) > 8 else "")
                        + ", which the package does not hold: the outlines leave them out")
    return out


def _pin_layers(lib: _Library):
    from undine.layouts import layoutpins
    return layoutpins.pin_layers(lib.profile)
