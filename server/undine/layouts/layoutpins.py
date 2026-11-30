"""What a layout pin is, for comparing two versions of a cell (pkg check's semver report, store/semverdiff.py): the
label LVS takes as a pin (checks/verify._top_labels' rule) and the shapes it sits on. Needs KLayout.

    pin_layers(profile)            the profile's pin label layers with their metal and its .pin layer
    cell_pins(layout, cell, ...)   {name: [LayoutPin]} of a cell's own pin labels
    outline(layout, cell, ...)     the cell's bounding box for placement: its own prBoundary, else its drawn shapes
"""
from __future__ import annotations

from dataclasses import dataclass

import klayout.db as kdb


@dataclass(frozen=True)
class PinLayer:
    metal: str                          # the profile's name, "met1"
    label: tuple[int, int]              # met1.label
    metal_ld: tuple[int, int]           # met1
    pin_ld: tuple[int, int] | None      # met1.pin, when the profile has it


@dataclass(frozen=True)
class LayoutPin:
    name: str
    metal: str
    at: tuple[float, float]                                  # the label's point, um
    boxes: tuple[tuple[float, float, float, float], ...]     # the shapes under the label, um, sorted


def pin_layers(profile) -> list[PinLayer]:
    """The profile's pin_label_layers that name a metal it has (met1.label on met1), each with that metal's .pin layer
    when the profile has one: the layers LVS takes a pin label from (verify.pin_label_pairs)."""
    out = []
    layers = getattr(profile, "layers", None) or {}
    for lab in getattr(profile, "pin_label_layers", ()) or ():
        metal = lab.removesuffix(".label")
        ld, md = layers.get(lab), layers.get(metal)
        if ld and md:
            pin = layers.get(f"{metal}.pin")
            out.append(PinLayer(metal, tuple(ld), tuple(md), tuple(pin) if pin else None))
    return out


def _um_box(b: kdb.Box, dbu: float) -> tuple[float, float, float, float]:
    return tuple(round(v * dbu, 6) for v in (b.left, b.bottom, b.right, b.top))


def _under(layout: kdb.Layout, cell: kdb.Cell, ld: tuple[int, int] | None, probe: kdb.Region) -> list[kdb.Box]:
    """The bounding boxes of the shapes (of the cell or below, not merged) on layer `ld` that the probe touches."""
    if ld is None:
        return []
    li = layout.find_layer(*ld)
    if li is None:
        return []
    region = kdb.Region(cell.begin_shapes_rec(li))
    region.merged_semantics = False                  # each shape as drawn, not the net they merge into
    return [p.bbox() for p in region.interacting(probe).each()]


def cell_pins(layout: kdb.Layout, cell: kdb.Cell, layers: list[PinLayer]) -> dict[str, list[LayoutPin]]:
    """The pins of `cell` itself: each text of the cell's own shapes (not its subcells') on a pin label layer that
    falls on its metal (merged, of the cell or below; a 2x2 dbu box around the label touching it, as
    verify._top_labels takes LVS's pins). A pin's shapes are the .pin-layer shapes the label touches when there are
    any, else the drawn metal shapes it touches (each shape, not the merged net, so a wire joining the pin does not
    move it). A label off its metal is no pin."""
    out: dict[str, list[LayoutPin]] = {}
    dbu = layout.dbu
    for pl in layers:
        li, mi = layout.find_layer(*pl.label), layout.find_layer(*pl.metal_ld)
        if li is None or mi is None:
            continue
        metal = None
        for s in cell.shapes(li).each(kdb.Shapes.STexts):
            if metal is None:
                metal = kdb.Region(cell.begin_shapes_rec(mi))
                metal.merge()
            p = s.text.trans.disp
            probe = kdb.Region(kdb.Box(p.x - 1, p.y - 1, p.x + 1, p.y + 1))
            if metal.interacting(probe).is_empty():
                continue
            boxes = _under(layout, cell, pl.pin_ld, probe) or _under(layout, cell, pl.metal_ld, probe)
            out.setdefault(s.text.string, []).append(LayoutPin(
                s.text.string, pl.metal, (round(p.x * dbu, 6), round(p.y * dbu, 6)),
                tuple(sorted({_um_box(b, dbu) for b in boxes}))))
    return out


def outline(layout: kdb.Layout, cell: kdb.Cell, boundary: tuple[int, int] | None) -> tuple[float, ...] | None:
    """The cell's bounding box in um, as placing and abutting it sees it: the bounding box of its prBoundary layer
    (`boundary`) when the cell itself draws one (a subcell's prBoundary is no outline of the cell placing it), else of
    every drawn shape of the hierarchy, subcells' prBoundaries included (polygons, boxes and paths; texts left out, so
    moving a comment label changes nothing). None for a cell that draws nothing."""
    if boundary is not None:
        bi = layout.find_layer(*boundary)
        if bi is not None:
            r = kdb.Region(cell.shapes(bi))
            if not r.is_empty():
                return _um_box(r.bbox(), layout.dbu)
    box = kdb.Box()
    for li in layout.layer_indexes():
        r = kdb.Region(cell.begin_shapes_rec(li))
        if not r.is_empty():
            box += r.bbox()
    return None if box.empty() else _um_box(box, layout.dbu)
