"""Tiny Tapeout analog tile assembly (SKY130, the 1.8 V analog template): what a tile needs around its own cells, as
geometry for the layout tools to draw (agent_tools: tt_frame, tt_connect_pin, tt_power, tt_tie_row, tt_antenna_diode)
and two checks of a tile (tt_floorplan, tt_connectivity; the second is also the tt_metal check of the
tt-sky130-analog target).

- the frame: the prBoundary of the 1x2 / 2x2 project area, every template pin on met4 and met4.pin at its fixed
  place (checks/tapeout.py's pin table), the VGND / VDPWR met4 stripes with their labels;
- a template pin to a point or a placed cell's pin: a met4 drop from the pin, a via stack to the run's layer, the run,
  and a via stack onto the pin's own metal; optionally a jumper (the drop leaves met4 partway for met2, so no single
  layer gathers the whole length: Magic's antenna ratio counts each layer alone);
- power: a rail or a cell's supply to a stripe (a via stack up to met3, a met3 strap that may pass under the other
  stripe, a via3 array on the stripe), or a hardened macro's vertical met4 straps to both stripes without met5;
- the tie row: one standard-cell row under the top-edge pins, one conb_1 per tied output (its LO under the pin, up
  to met4 and the pin), a tap in every slot, fill, the rails to the stripes;
- an antenna diode: a tap and a diode_2 in a row of their own, the rails to the stripes, a via stack up from the
  diode's li1 to join the net.

Every coordinate is snapped to the PDK's grid; units are dbu (Rules.d) unless a name says _um. The geometry functions
return shapes [(profile layer name, kdb.Box)], texts [(layer name, text, kdb.Point)] and placements
[(cell, kdb.Trans)]; nothing here changes a layout.
"""
from __future__ import annotations

import re

import klayout.db as kdb

from undine.checks import tapeout
from undine.layouts import drawing, layoutpins

SC = "sky130_fd_sc_hd__"
TIE, TAP, FILL1, FILL2, DIODE = (SC + n for n in ("conb_1", "tapvpwrvgnd_1", "fill_1", "fill_2", "diode_2"))
STDCELLS = (TIE, TAP, FILL1, FILL2, DIODE)
ROW_H = 2.72                    # sky130_fd_sc_hd row height (um)
SITE = 0.46                     # its site width
TOP_PITCH = 2.76                # the top-edge template pins: one 2.76 um pitch (6 sites)
TIED_GROUPS = ("uo_out", "uio_out", "uio_oe")      # the outputs TT wants driven when unused
SUPPLIES = ("VGND", "VDPWR")
GROUND = ("VGND", "VSS", "VSSD1", "VSSD2", "GND")
POWER = ("VPWR", "VDD", "VDPWR", "VCCD1", "VCCD2")
FAMILY = "sky130"
MAX_METAL = "met4"              # met5 is the shuttle's power grid


class AssemblyError(ValueError):
    """What cannot be built as asked, said so the caller can change the request."""


Shape = tuple[str, kdb.Box]
Text = tuple[str, str, kdb.Point]


# ------------------------------------------------------------------------------------------ the template


class Template:
    """The TT template of a tile size in dbu: die, pins {name: Box}."""

    def __init__(self, tiles: str, dbu: float):
        try:
            tpl = tapeout.tt_template(tiles)
        except ValueError as e:
            raise AssemblyError(str(e)) from e
        self.tiles, self.dbu = tiles, dbu
        k = 0.001 / dbu
        self.die = kdb.Box(0, 0, int(round(tpl["die"][0] * k)), int(round(tpl["die"][1] * k)))
        self.pins = {n: kdb.Box(*[int(round(v * k)) for v in p["rect"]]) for n, p in tpl["pins"].items()}

    def pin(self, name: str) -> kdb.Box:
        if name not in self.pins:
            near = [n for n in self.pins if n.split("[")[0] == name.split("[")[0]]
            raise AssemblyError(f"{name} is no pin of the TT template ({self.tiles})" +
                                (f"; that group has {', '.join(sorted(near)[:3])} ..." if near else
                                 "; the pins are clk, ena, rst_n, ui_in[0..7], uo_out[0..7], uio_in[0..7], uio_out[0..7], "
                                 "uio_oe[0..7], ua[0..7]"))
        return self.pins[name]

    def top(self, name: str) -> bool:
        """Whether the pin is on the top edge (the digital pins), else on the bottom (ua[])."""
        return self.pin(name).bottom > self.die.height() // 2

    def x(self, name: str) -> int:
        return self.pin(name).center().x


def stripes_of(layout: kdb.Layout, cell: kdb.Cell) -> dict[str, list[kdb.Box]]:
    """{VGND / VDPWR: [boxes]} of the stripes the cell's own labels name (tapeout.tt_pins: as the precheck reads them)."""
    pins = tapeout.tt_pins(layout, cell, None)
    return {n: [kdb.Box(*b) for b in pins.get(n, [])] for n in SUPPLIES if pins.get(n)}


def stripe_for(stripes: dict[str, list[kdb.Box]], net: str, x: int, y: int | None = None) -> kdb.Box:
    """The stripe of `net` nearest to x (one spanning y when y is given)."""
    if net not in SUPPLIES:
        raise AssemblyError(f"net is VGND or VDPWR (the tile's stripes), not {net!r}")
    have = [b for b in stripes.get(net, []) if y is None or b.bottom <= y <= b.top]
    if not have:
        raise AssemblyError(f"the tile has no {net} stripe" + (" at that height" if stripes.get(net) else "") +
                            ": draw the frame first (tt_frame)")
    return min(have, key=lambda b: 0 if b.left <= x <= b.right else min(abs(x - b.left), abs(x - b.right)))


# ------------------------------------------------------------------------------------------ geometry helpers


def _box(r: drawing.Rules, x1: int, y1: int, x2: int, y2: int) -> kdb.Box:
    return kdb.Box(r.snap(min(x1, x2)), r.snap(min(y1, y2)), r.snap(max(x1, x2)), r.snap(max(y1, y2)))


def _wire(r: drawing.Rules, layer: str, pts: list[tuple[int, int]], width: int) -> list[Shape]:
    pts = [(r.snap(x), r.snap(y)) for x, y in pts]
    pts = [p for i, p in enumerate(pts) if i == 0 or p != pts[i - 1]]
    return drawing.segments(r, layer, pts, width) if len(pts) > 1 else []


def _width(r: drawing.Rules, layer: str, w_um: float | None) -> int:
    c = r.st.conductor(layer)
    wmin = r.up(r.d(c.width)) if c else r.grid
    return max(wmin, r.up(r.d(w_um))) if w_um else wmin


def _metal(r: drawing.Rules, layer: str) -> str:
    order = [c.name for c in r.st.conductors]
    if layer not in order or order.index(layer) > order.index(MAX_METAL) or layer == r.st.poly:
        raise AssemblyError(f"{layer} is not a routing layer of the tile (li1, met1 ... {MAX_METAL}; met5 is the "
                            "shuttle's power grid)")
    return layer


def stack(r: drawing.Rules, x: int, y: int, frm: str, to: str, size: tuple[int, int] | None = None,
          horizontal: bool = True) -> list[Shape]:
    """A via stack (drawing.via_stack) from `frm` to `to`, none when they are one layer."""
    if frm == to:
        return []
    return drawing.via_stack(r, x, y, frm, to, size=size, horizontal=horizontal)["shapes"]


# ------------------------------------------------------------------------------------------ the frame


def frame(r: drawing.Rules, tpl: Template, stripes: list[tuple[str, float]] | None = None, width_um: float = 2.0,
          margin_um: float = 5.0) -> tuple[list[Shape], list[Text], dict[str, list[kdb.Box]]]:
    """The prBoundary, every template pin on met4 and met4.pin, the power stripes on met4 and met4.pin (labelled at
    mid-height). `stripes`: [(VGND | VDPWR, left edge um)], by default VGND 7 um and VDPWR 4 um from the east edge."""
    W, H = tpl.die.right, tpl.die.top
    w, m = r.up(r.d(width_um)), r.snap(r.d(margin_um))
    if width_um < 1.2:
        raise AssemblyError("a stripe is at least 1.2 um wide (the precheck's tt_power)")
    if not 0 <= margin_um <= 10:
        raise AssemblyError("the stripes reach within 10 um of the bottom and top edge: margin 0 to 10 um")
    if stripes is None:
        stripes = [("VGND", W * tpl.dbu - 7.0), ("VDPWR", W * tpl.dbu - 4.0)]
    if not stripes or {n for n, _ in stripes} != set(SUPPLIES):
        raise AssemblyError("stripes need at least one VGND and one VDPWR: [[\"VGND\", x], [\"VDPWR\", x]]")
    shapes: list[Shape] = [("prBoundary", kdb.Box(tpl.die))]
    for b in tpl.pins.values():
        shapes += [("met4", kdb.Box(b)), ("met4.pin", kdb.Box(b))]
    texts: list[Text] = []
    made: dict[str, list[kdb.Box]] = {}
    boxes: list[tuple[str, kdb.Box]] = []
    for net, x_um in stripes:
        if net not in SUPPLIES:
            raise AssemblyError(f"a stripe is VGND or VDPWR, not {net!r}")
        x = r.snap(r.d(float(x_um)))
        b = kdb.Box(x, m, x + w, H - m)
        if b.left < 0 or b.right > W:
            raise AssemblyError(f"the {net} stripe at x {x_um} um leaves the tile (0 to {W * tpl.dbu:g} um)")
        for n, p in tpl.pins.items():
            if not (kdb.Region(b).sized(r.d(0.3)) & kdb.Region(p)).is_empty():
                raise AssemblyError(f"the {net} stripe at x {x_um} um is closer than 0.3 um to the pin {n}")
        for n, o in boxes:
            if not (kdb.Region(b).sized(r.d(0.3) - 1) & kdb.Region(o)).is_empty():
                raise AssemblyError(f"the {net} stripe at x {x_um} um is closer than 0.3 um to the {n} stripe")
        boxes.append((net, b))
        shapes += [("met4", b), ("met4.pin", kdb.Box(b))]
        texts.append(("met4.label", net, kdb.Point(b.center().x, r.snap(H // 2))))
        made.setdefault(net, []).append(b)
    return shapes, texts, made


def label(r: drawing.Rules, tpl: Template, pin: str) -> Text:
    """The met4 label that makes a template pin a pin of the tile (LVS sees only labelled pins)."""
    b = tpl.pin(pin)
    return ("met4.label", pin, kdb.Point(r.snap(b.center().x), r.snap(b.center().y)))


# ------------------------------------------------------------------------------------------ pins


def drop(r: drawing.Rules, tpl: Template, pin: str, y: int, to: str, width: int | None = None) -> tuple[list[Shape], kdb.Point]:
    """A met4 wire from a template pin straight down (a top-edge pin) or up (ua[]) to y, with a via stack from met4 to
    `to` there. Returns its shapes and the stack's centre."""
    b = tpl.pin(pin)
    x = r.snap(b.center().x)
    y = r.snap(y)
    w = width or _width(r, "met4", None)
    if tpl.top(pin):
        if y >= b.bottom:
            raise AssemblyError(f"{pin} is on the top edge at y {b.bottom * r.dbu:g} um: the drop goes down to a y below it")
        shapes = [("met4", _box(r, x - w // 2, y - r.d(0.2), x - w // 2 + w, b.bottom + r.d(0.5)))]
    else:
        if y <= b.top:
            raise AssemblyError(f"{pin} is on the bottom edge up to y {b.top * r.dbu:g} um: the drop goes up to a y above it")
        ww = max(w, b.width())
        shapes = [("met4", _box(r, x - ww // 2, b.bottom, x - ww // 2 + ww, y + r.d(0.2)))]
    shapes += stack(r, x, y, "met4", to, horizontal=False)
    return shapes, kdb.Point(x, y)


def connect_pin(r: drawing.Rules, tpl: Template, pin: str, target: kdb.Point, target_layer: str, layer: str,
                width: int, hop: int | None = None, run_y: int | None = None) -> list[Shape]:
    """A template pin to a point: the drop to the run's height (the point's, or run_y; to `hop` first, then met2, a
    jumper), a via stack to `layer`, the run along it to the point's x (with run_y, then up or down to the point on the
    same layer), a via stack onto `target_layer` there. A top-edge pin reaches a point below it, ua[] one above it."""
    _metal(r, layer)
    _metal(r, target_layer)
    x = r.snap(tpl.x(pin))
    tx, ty = r.snap(target.x), r.snap(target.y)
    ry = ty if run_y is None else r.snap(run_y)
    shapes: list[Shape] = []
    if hop is None:
        s, p = drop(r, tpl, pin, ry, layer)
        shapes += s
    else:
        hop = r.snap(hop)
        b = tpl.pin(pin)
        if not (min(b.center().y, ry) < hop < max(b.center().y, ry)):
            raise AssemblyError(f"hop is a height between the pin and the run ({ry * r.dbu:g} um)")
        if abs(ry - hop) < r.d(1.0):
            raise AssemblyError("hop is too close to the run's height: leave at least 1 um of met2")
        s, _ = drop(r, tpl, pin, hop, "met2")
        shapes += s
        shapes += _wire(r, "met2", [(x, hop), (x, ry)], _width(r, "met2", 0.34))
        shapes += stack(r, x, ry, "met2", layer, horizontal=False)
    shapes += _wire(r, layer, [(x, ry), (tx, ry), (tx, ty)], width)
    shapes += stack(r, tx, ty, layer, target_layer)
    return shapes


# ------------------------------------------------------------------------------------------ power


def strap(r: drawing.Rules, stripe: kdb.Box, y: int, x_from: int, width: int, layer: str = "met3",
          cuts: int = 3) -> list[Shape]:
    """A horizontal strap on `layer` (below met4: it may pass under the other stripe) from x_from into the stripe, and
    a via array from it up to the stripe."""
    y = r.snap(y)
    if stripe.left <= x_from <= stripe.right:
        raise AssemblyError(f"the strap starts on the stripe ({x_from * r.dbu:g} um)")
    edge = r.d(0.2)
    xe = stripe.right - edge if x_from < stripe.left else stripe.left + edge
    lo = r.snap(y - width // 2)
    shapes = [(layer, _box(r, x_from, lo, xe, lo + width))]
    cx = r.snap(stripe.center().x)
    sw = min(stripe.width() - 2 * edge, r.d(0.4) * max(1, cuts) + r.d(0.2))
    shapes += stack(r, cx, r.snap(lo + width // 2), layer, "met4", size=(sw, width))
    return shapes


def to_stripe(r: drawing.Rules, stripes: dict[str, list[kdb.Box]], net: str, at: kdb.Point, frm: str,
              width: int, cuts: int = 3) -> list[Shape]:
    """A point on `frm` (a rail, a cell's supply) to the nearest `net` stripe: a via stack up to met3 there (from met4:
    down), then strap()."""
    _metal(r, frm)
    x, y = r.snap(at.x), r.snap(at.y)
    s = stripe_for(stripes, net, x, y)
    if s.left <= x <= s.right:
        if frm == "met4":
            return []
        return stack(r, x, y, frm, "met4")
    shapes = stack(r, x, y, frm, "met3")
    return shapes + strap(r, s, y, x, width, "met3", cuts)


def macro_power(r: drawing.Rules, stripes: dict[str, list[kdb.Box]], bbox: kdb.Box, vpwr: list[kdb.Box],
                vgnd: list[kdb.Box], y_top: int, y_bot: int, bus: int) -> list[Shape]:
    """A hardened macro's vertical met4 straps (their pin shapes, global) to the stripes without met5: the VPWR straps
    extended up through their free corridors to y_top, joined by a met3 bus (a via3 array on each) that runs to the
    VDPWR stripe (under VGND's when that is in the way); the VGND straps extended down to y_bot, joined by a met4 bus
    that spans them and runs into the VGND stripe (refused when the VDPWR stripe lies in between)."""
    if not vpwr or not vgnd:
        raise AssemblyError("the macro needs vertical met4 straps of both supplies (labelled pin shapes)")
    for n, bs in stripes.items():
        for s in bs:
            if bbox.left < s.right and s.left < bbox.right and bbox.bottom < s.top and s.bottom < bbox.top:
                raise AssemblyError(f"the macro overlaps the {n} stripe")
    if y_top <= bbox.top or y_bot >= bbox.bottom:
        raise AssemblyError("y_top is above the macro and y_bot below it: the buses run outside it")
    ov = r.d(0.4)
    shapes: list[Shape] = []
    for b in vpwr:
        if b.height() < b.width():
            raise AssemblyError("the macro's supply straps are horizontal: run them to the stripes with tt_power at a "
                                "point on each, or turn the macro so that they are vertical")
        shapes.append(("met4", _box(r, b.left, b.top - ov, b.right, y_top)))
    yb = r.snap(y_top - bus // 2 - r.d(0.3))
    vp = stripe_for(stripes, "VDPWR", bbox.center().x, yb)
    far = min(b.left for b in vpwr) if bbox.right <= vp.left else max(b.right for b in vpwr)
    shapes += strap(r, vp, yb, far, bus, "met3")
    for b in vpwr:
        shapes += stack(r, r.snap(b.center().x), yb, "met3", "met4", size=(max(r.d(0.33), b.width() - r.d(0.13)), bus))
    for b in vgnd:
        shapes.append(("met4", _box(r, b.left, y_bot, b.right, b.bottom + ov)))
    vg = stripe_for(stripes, "VGND", bbox.center().x, y_bot)
    lo, hi = min([b.left for b in vgnd] + [vg.center().x]), max([b.right for b in vgnd] + [vg.center().x])
    for s in stripes.get("VDPWR", []):
        if lo < s.right and s.left < hi and s.bottom <= y_bot <= s.top:
            raise AssemblyError(f"the VGND met4 bus ({lo * r.dbu:g} to {hi * r.dbu:g} um) would cross the VDPWR stripe: "
                                "put the macro on the VGND stripe's side, or move the stripes")
    shapes.append(("met4", _box(r, lo, y_bot, hi, y_bot + max(bus, r.d(1.2)))))
    return shapes


# ------------------------------------------------------------------------------------------ standard-cell rows


def sites(layout: kdb.Layout, cell: kdb.Cell) -> int:
    """A standard cell's width in sites (its outline, areaid.sc 81/4, not its bbox)."""
    li = layout.find_layer(81, 4)
    b = cell.bbox_per_layer(li) if li is not None else cell.bbox()
    w = b.width() * layout.dbu if not b.empty() else cell.dbbox().width()
    n = round(w / SITE)
    if abs(w - n * SITE) > 1e-6:
        raise AssemblyError(f"{cell.name} is {w:g} um wide, not a whole number of {SITE} um sites")
    return n


def row(r: drawing.Rules, x0: int, y_vgnd: int, cells: list[str], widths: dict[str, int],
        flip: bool = False) -> list[tuple[str, kdb.Trans]]:
    """Abutted standard cells from x0 on a row whose VGND rail is at y_vgnd (flip: mirrored at the rail, the VPWR rail
    2.72 um below)."""
    out, x = [], r.snap(x0)
    for c in cells:
        out.append((c, kdb.Trans(0, bool(flip), x, r.snap(y_vgnd))))
        x += widths[c] * r.d(SITE)
    return out


def row_power(r: drawing.Rules, stripes: dict[str, list[kdb.Box]], x_left: int, x_right: int, y_vgnd: int,
              flip: bool = False, ext: int | None = None) -> list[Shape]:
    """A row's met1 rails to the stripes: each rail extended past the row's end that faces the stripes, a met1-met3
    stack there, a met3 strap to the stripe of its net."""
    ext = ext or r.d(1.6)
    y_vpwr = y_vgnd - r.d(ROW_H) if flip else y_vgnd + r.d(ROW_H)
    shapes: list[Shape] = []
    for net, y in (("VGND", y_vgnd), ("VDPWR", y_vpwr)):
        s = stripe_for(stripes, net, (x_left + x_right) // 2, y)
        east = s.left >= x_right
        if not east and s.right > x_left:
            raise AssemblyError(f"the row ({x_left * r.dbu:g} to {x_right * r.dbu:g} um) lies over the {net} stripe")
        end = x_right if east else x_left
        far = end + ext if east else end - ext
        if (east and far >= s.left) or (not east and far <= s.right):
            raise AssemblyError(f"the row ends {abs(s.left - end if east else end - s.right) * r.dbu:g} um from the "
                                f"{net} stripe: leave at least {ext * r.dbu + 0.4:g} um for the rail's via stack")
        half = r.d(0.24)
        shapes.append(("met1", _box(r, end - r.d(0.1) if east else end + r.d(0.1), y - half, far, y + half)))
        xs = r.snap((end + far) // 2)
        shapes += stack(r, xs, y, "met1", "met3")
        shapes += strap(r, s, y, xs, r.d(0.5), "met3")
    return shapes


def tie_row(r: drawing.Rules, tpl: Template, tied: list[str], y_vgnd: int, widths: dict[str, int],
            lo: kdb.Point) -> tuple[list[tuple[str, kdb.Trans]], list[Shape], list[Text], dict[str, kdb.Point], tuple[int, int]]:
    """One row under top-edge pins on the 2.76 um pitch, one slot of 6 sites per pitch position from the first tied
    pin to the last: conb_1 + tap + fill_2 under a tied pin (its LO, at `lo` in the cell, under the pin), tap + fill_2 +
    fill_2 + fill_1 under any other. Each LO goes up an li1-met4 stack and a met4 drop to its pin, which gets a label.
    Returns the placements, shapes, labels, {pin: LO}, and the row's x span (the rails' power is row_power)."""
    if not tied:
        raise AssemblyError("no pins to tie")
    for n in tied:
        if not tpl.top(n):
            raise AssemblyError(f"{n} is not a top-edge pin: only the digital outputs are tied")
    names = sorted(set(tied), key=tpl.x)
    x_first = tpl.x(names[0])
    pitch = r.d(TOP_PITCH)
    slot: dict[int, str] = {}
    for n in names:
        k = (tpl.x(n) - x_first) / pitch
        if abs(k - round(k)) > 1e-6:
            raise AssemblyError(f"{n} is off the {TOP_PITCH} um pitch of {names[0]}")
        slot[int(round(k))] = n
    nslots = max(slot) + 1
    need = {TIE: 3, TAP: 1, FILL1: 1, FILL2: 2}
    for c, w in need.items():
        if widths.get(c) != w:
            raise AssemblyError(f"{c} is {widths.get(c)} sites wide, the tie row's slots expect {w}")
    x0 = r.snap(x_first - lo.x)
    cells = []
    for k in range(nslots):
        cells += [TIE, TAP, FILL2] if k in slot else [TAP, FILL2, FILL2, FILL1]
    places = row(r, x0, y_vgnd, cells, widths)
    shapes: list[Shape] = []
    texts: list[Text] = []
    los: dict[str, kdb.Point] = {}
    ties = iter(tr for c, tr in places if c == TIE)
    for k in range(nslots):
        if k not in slot:
            continue
        n = slot[k]
        tr = next(ties)
        p = tr * lo
        if abs(p.x - tpl.x(n)) > r.grid:
            raise AssemblyError(f"the tie of {n} has its LO at {p.x * r.dbu:g} um, the pin is at {tpl.x(n) * r.dbu:g}")
        p = kdb.Point(r.snap(tpl.x(n)), r.snap(p.y))
        shapes += stack(r, p.x, p.y, "li1", "met4", horizontal=False)
        s, _ = drop(r, tpl, n, p.y, "met4")
        shapes += s
        texts.append(label(r, tpl, n))
        los[n] = p
    span = (x0, x0 + nslots * pitch)
    return places, shapes, texts, los, span


# ------------------------------------------------------------------------------------------ cells' pins


def pins_of(layout: kdb.Layout, cell: kdb.Cell, profile) -> dict[str, list[layoutpins.LayoutPin]]:
    """The pins of a cell as LVS takes them (layoutpins.cell_pins: its own labels on a pin label layer, the .pin shapes
    under them, else the drawn metal)."""
    return layoutpins.cell_pins(layout, cell, layoutpins.pin_layers(profile))


def inst_pin(layout: kdb.Layout, inst: kdb.Instance, profile, name: str, toward: kdb.Point | None = None,
             metal: str | None = None) -> tuple[str, kdb.Box, kdb.Point]:
    """A placed cell's pin in the parent's coordinates: (metal, its shape's box, its label point); of several, the one
    nearest to `toward`. Its box is the .pin shape under the label where the cell has one (a hardened macro's edge
    pin), else the drawn shape under it (which may be a whole rail: use the label point there)."""
    child = layout.cell(inst.cell_index)
    pins = pins_of(layout, child, profile).get(name)
    if not pins:
        have = sorted(pins_of(layout, child, profile))
        raise AssemblyError(f"{child.name} has no pin {name} (its pins: {', '.join(have[:20]) or 'none labelled'})")
    if metal:
        pins = [p for p in pins if p.metal == metal] or pins
    t = inst.cplx_trans
    k = 1 / layout.dbu
    out = []
    for p in pins:
        pt = t * kdb.Point(int(round(p.at[0] * k)), int(round(p.at[1] * k)))
        boxes = [t * kdb.Box(*[int(round(v * k)) for v in b]) for b in p.boxes] or [kdb.Box(pt, pt)]
        b = next((bb for bb in boxes if bb.contains(pt)), boxes[0])
        out.append((p.metal, b, pt))
    if toward is not None:
        out.sort(key=lambda h: (h[2] - toward).length())
    return out[0]


# ------------------------------------------------------------------------------------------ the floorplan check


def _side(b: kdb.Box, p: kdb.Point) -> tuple[str, int]:
    d = {"W": p.x - b.left, "E": b.right - p.x, "S": p.y - b.bottom, "N": b.top - p.y}
    s = min(d, key=d.get)
    return s, d[s]


NORMAL = {"N": (0, 1), "S": (0, -1), "E": (1, 0), "W": (-1, 0)}


def track_pitch(profile, layer: str) -> float:
    """A routing track's pitch on `layer` (um) for a channel that must change layer at both ends: the widest via pad
    on it (a cut below or above, up to met4) plus its spacing."""
    st = profile.stack
    c = st.conductor(layer)
    if c is None:
        raise AssemblyError(f"{layer} is not a conductor of the stack")
    order = [x.name for x in st.conductors]
    pads = [x.size + 2 * max(*x.enc_above) for x in st.cuts if x.above == layer and x.below in order] + \
           [x.size + 2 * max(*x.enc_below) for x in st.cuts if x.below == layer and x.above in order
            and order.index(x.above) <= order.index(MAX_METAL)]
    return round(max([c.width, *pads]) + c.space, 3)


TT_TOP, TT_BOTTOM = "tt:top", "tt:bottom"      # the template pins of a floorplan's links, per edge
TT_EDGES = (TT_TOP, TT_BOTTOM)


def floorplan(tpl: Template, blocks: list[dict], links: list[dict], stripes: dict[str, list[kdb.Box]],
              profile, min_gap_um: float = 2.0, max_util: float = 0.8, layers: tuple[str, ...] = ("met2", "met3"),
              row_gap_ok: tuple[str, ...] = ()) -> dict:
    """The floorplan of a tile, before or after it is drawn: blocks [{name, box (dbu), pins {name: [(metal, Point)]},
    on_pins: bool}], links [{from, to}] between "block.pin" or a template pin. Checks:
    - placement: each block inside the die, off the stripes and the template pins (unless on_pins: a macro whose own
      pins sit on the template pins), no two overlapping;
    - area: the blocks' area against the die (utilisation over max_util warns, over 1 fails);
    - gaps: two blocks that face each other with a gap narrower than min_gap (a routing lane), unless they abut;
    - pin sides: each link leaves its block through the edge that faces its other end;
    - pitch: the links between two blocks (or a block and the template pins of one edge: tt:top, tt:bottom) whose
      pins do not line up need a jog each, in the channel between them; each such group, with the two pitches;
    - channels: per channel, the jogs it needs against the tracks it has (its depth / track pitch, on each of `layers`).
    Returns {ok, errors, warnings, area, placement, pin_sides, groups, channels}."""
    dbu = tpl.dbu
    um = lambda v: round(v * dbu, 3)
    ub = lambda b: [um(b.left), um(b.bottom), um(b.right), um(b.top)]
    errors: list[str] = []
    warnings: list[str] = []
    B = {b["name"]: b for b in blocks}
    die = tpl.die
    sboxes = [(n, s) for n, bs in stripes.items() for s in bs]
    # placement
    ov = lambda a, c: a.left < c.right and c.left < a.right and a.bottom < c.top and c.bottom < a.top
    for b in blocks:
        x = b["box"]
        if x.left < die.left or x.bottom < die.bottom or x.right > die.right or x.top > die.top:
            errors.append(f"{b['name']} {ub(x)} leaves the die {ub(die)}")
        for n, s in sboxes:
            if ov(x, s):
                errors.append(f"{b['name']} overlaps the {n} stripe")
        if not b.get("on_pins"):
            hit = [n for n, p in tpl.pins.items() if ov(x, p)]
            if hit:
                errors.append(f"{b['name']} overlaps the template pin(s) {', '.join(sorted(hit)[:4])}")
    names = [b["name"] for b in blocks]
    for i, a in enumerate(names):
        for c in names[i + 1:]:
            if ov(B[a]["box"], B[c]["box"]):
                errors.append(f"{a} and {c} overlap: {ub(B[a]['box'])} / {ub(B[c]['box'])}")
    # area
    die_a = die.area() * dbu * dbu
    used = sum(b["box"].area() for b in blocks) * dbu * dbu
    util = used / die_a if die_a else 0
    area = {"die_um2": round(die_a, 1), "blocks_um2": round(used, 1), "utilisation_pct": round(100 * util, 1),
            "blocks": {b["name"]: round(b["box"].area() * dbu * dbu, 1) for b in blocks}}
    if util > 1:
        errors.append(f"the blocks need {area['blocks_um2']} um2, the {tpl.tiles} die has {area['die_um2']} um2: a bigger "
                      "tile (2x2) or smaller blocks")
    elif util > max_util:
        warnings.append(f"{area['utilisation_pct']} % of the die is blocks (over {round(100 * max_util)} %): little room "
                        "for routes, the stripes' straps, ties and diodes")
    # gaps
    g = int(round(min_gap_um / dbu))

    def gap(a: kdb.Box, c: kdb.Box) -> tuple[int, str] | None:
        """The gap between two boxes that face each other (their projections overlap), and the axis."""
        if a.left < c.right and c.left < a.right:
            return max(c.bottom - a.top, a.bottom - c.top), "y"
        if a.bottom < c.top and c.bottom < a.top:
            return max(c.left - a.right, a.left - c.right), "x"
        return None
    for i, a in enumerate(names):
        for c in names[i + 1:]:
            hit = gap(B[a]["box"], B[c]["box"])
            if hit is not None and 0 < hit[0] < g:
                errors.append(f"{a} and {c} are {um(hit[0])} um apart along {hit[1]}: abut them or leave at least "
                              f"{min_gap_um:g} um (a routing lane)")
    # ends of the links

    def end(spec: str, toward: kdb.Point | None):
        spec = str(spec).strip()
        if spec in tpl.pins:
            b = tpl.pins[spec]
            return {"kind": "tt", "name": spec, "box": b, "pt": b.center(), "side": "S" if tpl.top(spec) else "N",
                    "block": TT_TOP if tpl.top(spec) else TT_BOTTOM}
        if "." not in spec:
            raise AssemblyError(f"a link end is block.pin or a template pin, not {spec!r}")
        bn, pn = spec.rsplit(".", 1)
        if bn not in B:
            raise AssemblyError(f"no block {bn} (blocks: {', '.join(names)})")
        pins = B[bn].get("pins") or {}
        if pn not in pins:
            raise AssemblyError(f"block {bn} has no pin {pn}" + (f" (its pins: {', '.join(sorted(pins)[:20])})" if pins else
                                                                 " (an estimated block has no pins: give its cell)"))
        hits = pins[pn]
        if toward is not None:
            hits = sorted(hits, key=lambda h: (h[1] - toward).length())
        metal, p = hits[0]
        side, dist = _side(B[bn]["box"], p)
        return {"kind": "block", "name": spec, "pt": p, "side": side, "dist": dist, "block": bn, "metal": metal}
    sides = []
    groups: dict[tuple[str, str], list[tuple[dict, dict]]] = {}
    for ln in links:
        a = end(ln.get("from"), None)
        c = end(ln.get("to"), a["pt"])
        a = end(ln.get("from"), c["pt"])
        for e, o in ((a, c), (c, a)):
            if e["kind"] != "block":
                continue
            nx, ny = NORMAL[e["side"]]
            v = (o["pt"].x - e["pt"].x, o["pt"].y - e["pt"].y)
            ok = v[0] * nx + v[1] * ny >= -int(round(0.01 / dbu))
            sides.append({"pin": e["name"], "edge": e["side"], "to_edge_um": um(e["dist"]), "faces": bool(ok),
                          "toward": o["name"]})
            if not ok:
                errors.append(f"{e['name']} is on {e['block']}'s {e['side']} edge, facing away from {o['name']}: turn or "
                              "mirror the block, or route round it")
        key = tuple(sorted((a["block"], c["block"])))
        groups.setdefault(key, []).append((a, c) if a["block"] == key[0] else (c, a))
    # pitch and channels
    out_groups = []
    channels: list[dict] = []
    for (ba, bc), pairs in groups.items():
        if ba == bc or (ba in TT_EDGES and bc in TT_EDGES):
            continue
        boxa = B[ba]["box"] if ba not in TT_EDGES else None
        boxc = B[bc]["box"] if bc not in TT_EDGES else None
        # the axis the links cross: between the two boxes (a template pin: the tile's edge)
        if boxa is None or boxc is None:
            blk = boxc if boxa is None else boxa
            pinb = (pairs[0][0] if boxa is None else pairs[0][1])["box"]
            vertical = True
            lo_edge, hi_edge = (blk.top, pinb.bottom) if pinb.bottom >= blk.top else (pinb.top, blk.bottom)
        else:
            h = gap(boxa, boxc)
            if h is None:
                vertical = abs(boxa.center().y - boxc.center().y) > abs(boxa.center().x - boxc.center().x)
            else:
                vertical = h[1] == "y"
            if vertical:
                lo_edge, hi_edge = (boxa.top, boxc.bottom) if boxc.bottom >= boxa.top else (boxc.top, boxa.bottom)
            else:
                lo_edge, hi_edge = (boxa.right, boxc.left) if boxc.left >= boxa.right else (boxc.right, boxa.left)
        along = (lambda p: p.x) if vertical else (lambda p: p.y)
        pa = sorted(along(a["pt"]) for a, _ in pairs)
        pc = sorted(along(c["pt"]) for _, c in pairs)
        offs = [along(a["pt"]) - along(c["pt"]) for a, c in pairs]
        jog = [abs(o) > int(round(0.005 / dbu)) for o in offs]
        pitch = lambda xs: sorted({um(b - a) for a, b in zip(xs, xs[1:])})
        grp = {"between": [ba, bc], "links": len(pairs), "jogs": sum(jog), "pitch_um": {ba: pitch(pa), bc: pitch(pc)},
               "max_offset_um": um(max((abs(o) for o in offs), default=0))}
        out_groups.append(grp)
        if len(pairs) > 1 and pitch(pa) != pitch(pc) and sum(jog):
            warnings.append(f"the pins of {ba} and {bc} are at different pitches ({pitch(pa)} / {pitch(pc)} um): "
                            f"{sum(jog)} of the {len(pairs)} links need a jog in the channel between them")
        if not sum(jog):
            continue
        span_lo = min(pa + pc) - int(round(0.5 / dbu))
        span_hi = max(pa + pc) + int(round(0.5 / dbu))
        depth = hi_edge - lo_edge
        box = (kdb.Box(span_lo, lo_edge, span_hi, hi_edge) if vertical else kdb.Box(lo_edge, span_lo, hi_edge, span_hi))
        channels.append({"between": [ba, bc], "box": box, "depth": depth, "need": sum(jog)})
    out_channels = []
    for ch in channels:
        tracks = {l: max(0, int(ch["depth"] * dbu / track_pitch(profile, l))) for l in layers}
        cap = sum(tracks.values())
        need = sum(o["need"] for o in channels if o is ch or (o["box"] & ch["box"]).area() > 0)
        d = {"between": ch["between"], "box_um": ub(ch["box"]), "depth_um": um(ch["depth"]), "jogs": need,
             "tracks": tracks, "capacity": cap}
        out_channels.append(d)
        if ch["depth"] <= 0:
            errors.append(f"the links between {ch['between'][0]} and {ch['between'][1]} need {need} jog(s), and the two "
                          "face each other with no channel between them: move them apart")
        elif need > cap:
            errors.append(f"the channel between {ch['between'][0]} and {ch['between'][1]} ({um(ch['depth'])} um deep) "
                          f"needs {need} jog tracks and has {cap} on {', '.join(layers)} ({tracks}): widen it, line the "
                          "pins up, or route on another layer")
    return {"ok": not errors, "errors": errors, "warnings": warnings, "area": area,
            "placement": {b["name"]: ub(b["box"]) for b in blocks}, "pin_sides": sides, "groups": out_groups,
            "channels": out_channels, "min_gap_um": min_gap_um,
            "stripes": {n: [ub(s) for s in bs] for n, bs in stripes.items()}}


# ------------------------------------------------------------------------------------------ the connectivity check


def _metal_extract(layout: kdb.Layout, cell: kdb.Cell, profile):
    """A metal-only extraction (li1 to met4 and the cuts between them; no diffusion, poly, wells or substrate): what a
    flat LVS with a substrate net cannot see, a metal open joined only through taps and the substrate. A via over a
    MIM's plate (sky130's via3 on capm) joins the plate, not the metal under it."""
    st = profile.stack
    order = [c.name for c in st.conductors]
    metals = order[order.index("li1") if "li1" in order else 1:order.index(MAX_METAL) + 1]
    l2n = kdb.LayoutToNetlist(kdb.RecursiveShapeIterator(layout, cell, []))
    R: dict[str, kdb.Region] = {}

    def lay(name):
        if name not in R:
            ld = profile.layers.get(name)
            li = layout.find_layer(*ld) if ld else None
            R[name] = l2n.make_polygon_layer(li, name) if li is not None else l2n.make_layer(name)
        return R[name]
    for m in metals:
        l2n.connect(lay(m))
    plates = {p.cut: p for p in st.plates}
    for c in st.cuts:
        if c.below in metals and c.above in metals:
            cut = lay(c.name)
            if c.name in plates and plates[c.name].metal == c.below:
                plate = lay(plates[c.name].name)
                over = cut & plate
                plain = cut - plate
                l2n.register(plain, c.name + "$plain")
                l2n.register(over, c.name + "$plate")
                l2n.connect(plain)
                l2n.connect(plain, lay(c.below))
                l2n.connect(plain, lay(c.above))
                l2n.connect(over, plate)
                l2n.connect(over, lay(c.above))
            else:
                l2n.connect(cut)
                l2n.connect(cut, lay(c.below))
                l2n.connect(cut, lay(c.above))
    l2n.extract_netlist()
    return l2n, R, metals


def connectivity(layout: kdb.Layout, cell: kdb.Cell, profile, expect: dict[str, list[tuple[str, kdb.Point, str]]] | None = None,
                 ground: tuple[str, ...] = GROUND, power: tuple[str, ...] = POWER, limit: int = 40,
                 tied: tuple[str, ...] = (), strict: bool = True) -> dict:
    """The tile's metal-only connectivity (_metal_extract), checked:
    - every ground label (`ground`, any case) anywhere in the hierarchy is on a VGND stripe's net, every power label on
      a VDPWR stripe's, and the two stripes are different nets;
    - no other label below the top (a macro's pin) is on a stripe's net: a bus or strap that crosses a cell's own
      route shows up here. Labels inside the PDK's standard cells (profile.stdcell) are left out: metal alone puts
      their pins on a rail where a tie or a diode joins them, which is right;
    - differently named labels of the top cell are on different nets (no two pins shorted);
    - `expect` {net: [(metal, point, what)]} (the schematic's nets at the placed cells' pins): the points of a net
      are one metal net, the top label's of that name when there is one, and two nets are not one.
    `tied`: the labels tied to a supply or to each other by design, "pin" (a top label, or that label in any cell),
    "cell.pin" or "instance.pin" (a placed cell by the schematic instance it is bound to): left out of the two rules
    above. strict=False (the tt_metal check of the target, which has no `tied`): those two rules give warnings, and
    only what is always wrong fails (a supply label off its stripe, VGND and VDPWR shorted, a top label on no metal).
    Returns {ok, errors, warnings, labels, ground_labels, power_labels, top_nets, expected}."""
    l2n, R, metals = _metal_extract(layout, cell, profile)
    dbu = layout.dbu
    gset, pset = {g.upper() for g in ground}, {p.upper() for p in power}

    def probe(metal: str, p: kdb.Point):
        if metal not in R:
            return None
        n = l2n.probe_net(R[metal], p)
        return None if n is None else (n.circuit().name, n.cluster_id)
    labels = []                                   # (text, metal, point, where, net)
    for lab in profile.pin_label_layers:
        metal = lab.removesuffix(".label")
        if metal not in metals or (ld := profile.layers.get(lab)) is None:
            continue
        keys = [ld] + ([profile.layers[f"{metal}.pin"]] if f"{metal}.pin" in profile.layers else [])
        for key in keys:
            li = layout.find_layer(*key)
            if li is None:
                continue
            it = cell.begin_shapes_rec(li)
            while not it.at_end():
                sh = it.shape()
                if sh.is_text():
                    t = sh.text.transformed(it.trans())
                    where = "top" if it.cell_index() == cell.cell_index() else layout.cell(it.cell_index()).name
                    labels.append((t.string, metal, kdb.Point(t.x, t.y), where))
                it.next()
    labels = list(dict.fromkeys(labels))
    labels = [(*lb, probe(lb[1], lb[2])) for lb in labels]
    errors: list[str] = []
    warnings: list[str] = []
    soft = errors if strict else warnings
    cells_of: dict[str, str] = {}
    for inst in cell.each_inst():
        if (iname := inst.property("undine_inst")):
            cells_of[str(iname)] = layout.cell(inst.cell_index).name
    tie_any, tie_in = set(), set()
    for t in tied:
        t = str(t).strip()
        if "." in t and not t.endswith("."):
            c, _, pn = t.rpartition(".")
            tie_in.add((cells_of.get(c, c), pn))
        else:
            tie_any.add(t)
    is_tied = lambda name, where: name in tie_any or (where, name) in tie_in    # noqa: E731
    at = lambda p: f"{p.x * dbu:.3f},{p.y * dbu:.3f}"
    top = [lb for lb in labels if lb[3] == "top"]
    vg = {lb[4] for lb in top if lb[0] == "VGND" and lb[4] is not None}
    vp = {lb[4] for lb in top if lb[0] == "VDPWR" and lb[4] is not None}
    if not vg or not vp:
        errors.append("the VGND and VDPWR stripe labels are on no metal of the top cell")
    if vg & vp:
        errors.append("VGND and VDPWR are one metal net (short)")
    for name, metal, p, where, net in labels:
        if net is None:
            if where == "top":
                errors.append(f"label {name} at {at(p)} is on no {metal}")
            continue
        up = name.upper()
        if up in gset and net not in vg:
            errors.append(f"ground label {name} of {where} at {at(p)} is not on a VGND stripe's metal net")
        elif up in pset and net not in vp:
            errors.append(f"power label {name} of {where} at {at(p)} is not on a VDPWR stripe's metal net")
        elif up not in gset | pset and where != "top" and net in vg | vp and profile.stdcell(where) is None \
                and not is_tied(name, where):
            soft.append(f"signal label {name} of {where} at {at(p)} is on the {'VGND' if net in vg else 'VDPWR'} net")
    top_nets: dict = {}
    for name, metal, p, where, net in top:
        if net is not None:
            top_nets.setdefault(net, set()).add(name)
    for net, names in top_nets.items():
        if len({n for n in names if not is_tied(n, "top")}) > 1:
            soft.append(f"top labels {sorted(names)} are one metal net (short)")
    net_of = {n: net for net, names in top_nets.items() for n in names}
    checked = 0
    group_of: dict = {}
    for name, points in (expect or {}).items():
        want = net_of.get(name)
        got = [(probe(m, p), p, what) for m, p, what in points]
        checked += len(got)
        ref = want if want is not None else next((g for g, _, _ in got if g is not None), None)
        for g, p, what in got:
            if g is None:
                errors.append(f"{what} at {at(p)} is on no metal (it should be on {name})")
            elif g != ref:
                other = sorted(top_nets.get(g, ()))
                errors.append(f"{what} at {at(p)} does not reach {name} in metal" +
                              (f" (it is on {', '.join(other)})" if other else ""))
        if ref is None:
            continue
        if want is None and ref in top_nets:
            errors.append(f"net {name} is on the top label(s) {', '.join(sorted(top_nets[ref]))} in metal (short)")
        if ref in group_of and group_of[ref] != name:
            errors.append(f"nets {group_of[ref]} and {name} are one metal net (short)")
        group_of.setdefault(ref, name)
    return {"ok": not errors, "errors": errors[:limit], "error_count": len(errors), "warnings": warnings[:limit],
            "warning_count": len(warnings), "labels": len(labels),
            "ground_labels": sum(1 for lb in labels if lb[0].upper() in gset),
            "power_labels": sum(1 for lb in labels if lb[0].upper() in pset), "top_nets": len(top_nets),
            "expected": checked}


def tile_top(name: str) -> bool:
    return bool(re.fullmatch(r"tt_um_[A-Za-z0-9_]+", name or ""))
