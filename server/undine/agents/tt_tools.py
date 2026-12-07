"""Tiny Tapeout tile assembly as tools (layouts/ttassembly.py): the frame, pin connections, power, the tie row and
antenna diodes drawn into a changeset's layout (agent_tools' layout tools: recorded, one operation each, dry_run), and
two checks of a tile, the floorplan and the metal connectivity, which the HTTP API also serves
(/l/{lib}/tapeout/{cell}/floorplan and /connectivity).

What a tool draws is checked against the layout as it is (connectivity.Nets, agent_tools._problems): a shape that
would touch a net other than the ones it joins, or break a spacing, is refused with where. The standard cells a row
needs (conb_1, the tap, fills, diode_2) come from the PDK's GDS as place_cell brings them; with `schematic` the tie
cells and diodes go into the tile's schematic too, so that the layout and the LVS reference keep the same devices.
"""
from __future__ import annotations

import klayout.db as kdb

from undine.layouts import drawing, layoutpins
from undine.layouts import ttassembly as tt
from undine.layouts.layout import instance_ids, stdcell_layout

LABEL_SYMBOL = "devices/lab_pin.sym"
TIE_ROW_FROM_TOP = 11.76        # the tie row's VGND rail below the die's top edge (um): its met4 drops clear the pins


def _T():
    from undine.agents import agent_tools
    return agent_tools


def _tool_error(e: Exception):
    return _T().ToolError(str(e).strip("'\""))


def _point(r: drawing.Rules, v, what: str) -> kdb.Point:
    if not isinstance(v, (list, tuple)) or len(v) != 2:
        raise _T().ToolError(f"{what} is a point [x, y] in um")
    T = _T()
    return kdb.Point(r.snap(r.d(T._um(v[0]))), r.snap(r.d(T._um(v[1]))))


def _um_box(b: kdb.Box, dbu: float) -> list[float]:
    return [round(v * dbu, 3) for v in (b.left, b.bottom, b.right, b.top)]


def tiles_of(layout: kdb.Layout, cell: kdb.Cell | None, asked: str | None) -> str:
    """The tile size of a framed cell (its prBoundary), else the one asked for (default 1x2). A prBoundary of neither
    size is refused: the cell is not a TT tile as framed."""
    if cell is not None:
        li = layout.find_layer(235, 4)
        boxes = [s.bbox() for s in cell.shapes(li).each()] if li is not None else []
        for tiles in ("1x2", "2x2"):
            tpl = tt.Template(tiles, layout.dbu)
            if tpl.die in boxes:
                if asked and asked != tiles:
                    raise ValueError(f"the cell is a {tiles} tile (its prBoundary), not {asked}")
                return tiles
        if boxes:
            b = boxes[0]
            raise ValueError(f"{cell.name}'s prBoundary {_um_box(b, layout.dbu)} is not a 1x2 or 2x2 TT die: frame the "
                             "tile with tt_frame (in an empty cell)")
    return asked or "1x2"


def find_instance(layout: kdb.Layout, cell: kdb.Cell, ref: str) -> kdb.Instance:
    """A placed cell by the schematic instance it is bound to or by its id (child@x,y)."""
    ref = str(ref or "").strip()
    found = [inst for inst, iid in instance_ids(layout, cell) if iid == ref or inst.property("undine_inst") == ref]
    if not found:
        raise KeyError(f"no instance {ref} in {cell.name}: give the name it is bound to, or its id (child@x,y) as "
                       "get_layout_info lists it")
    return found[0]


def _top_labels(layout: kdb.Layout, cell: kdb.Cell, layer: tuple[int, int]) -> set[str]:
    li = layout.find_layer(*layer)
    return {s.text_string for s in cell.shapes(li).each() if s.is_text()} if li is not None else set()


def _cell_layout(srv, work: str, lib: str, name: str, pdk) -> tuple[kdb.Layout, kdb.Cell]:
    """A cell's layout: of a library of the project (a dependency's too), or the PDK's standard cell."""
    hit = stdcell_layout(pdk, name)
    if hit is not None and hit[1].cell(name) is not None:
        return hit[1], hit[1].cell(name)
    ly = srv.db(work, lib).layout
    c = ly.cell(name)
    if c is None or c.is_ghost_cell():
        raise KeyError(f"no layout cell {name} in {lib}")
    return ly, c


def _widths(pdk, names) -> dict[str, int]:
    out = {}
    for n in names:
        hit = stdcell_layout(pdk, n)
        if hit is None or hit[1].cell(n) is None:
            raise ValueError(f"{n} is not a standard cell of {pdk.id if pdk else 'this project'}'s PDK (its GDS is missing?)")
        out[n] = tt.sites(hit[1], hit[1].cell(n))
    return out


def _supply_rects(layout, cell) -> dict[str, list[kdb.Box]]:
    st = tt.stripes_of(layout, cell)
    if not st.get("VGND") or not st.get("VDPWR"):
        raise ValueError("the tile has no labelled VGND / VDPWR stripes: draw the frame first (tt_frame)")
    return st


def _occupied(layout: kdb.Layout, cell: kdb.Cell, box: kdb.Box) -> list[str]:
    """The placed cells whose outline meets a box (where a new row would go)."""
    out = []
    for inst, iid in instance_ids(layout, cell):
        if inst.bbox().overlaps(box):
            out.append(inst.property("undine_inst") or iid)
    return out


# ------------------------------------------------------------------------------------------ drawing


def _draw(c, a: dict, op: str, plan, create: bool = False, after=None):
    """A TT drawing tool: plan(db, cell, rules, profile, pdk) -> {shapes, texts, places, stdcells, ends, out, what}.
    `ends`: [(layer, box)] of what the shapes are meant to touch; anything else they touch, or come too close to, is
    refused. Drawn as one operation (dry_run: the answer only); `after(result)` runs once it is drawn (the schematic)."""
    T = _T()

    def planned(db, cell, work):
        prj = c.srv.project(work)
        prof = prj.pdk.profile if prj.pdk else None
        if prof is None or prof.family != tt.FAMILY or prof.stack is None:
            raise T.ToolError(f"{op} assembles Tiny Tapeout SKY130 tiles: this project's PDK is "
                              f"{prof.label if prof else 'none'}")
        r = drawing.Rules(prof, db.layout.dbu)
        try:
            p = plan(db, cell, r, prof, prj.pdk)
        except (tt.AssemblyError, drawing.DrawError, KeyError, ValueError) as e:
            raise _tool_error(e) from e
        if p.get("ends") is not None and db.layout.cell(cell) is not None:
            nets = T._nets(c, work, a["lib"], cell, db, prof)
            allowed = set()
            for layer, box in p["ends"]:
                if layer in nets.R:
                    allowed |= set(nets.touching(layer, kdb.Region(box.enlarged(1, 1))))
            names = {x.name for x in r.st.conductors} | {x.name for x in r.st.cuts}
            probs = T._problems(nets, r, [(n, b) for n, b in p["shapes"] if n in names], allowed, None)
            if probs:
                raise T._refuse(p.get("what", "it"), probs, p.get("hint", "change the coordinates (dry_run shows what "
                                                                          "would be drawn)"))
        return p, prof

    def counts(p):
        out: dict[str, int] = {}
        for n, _ in p["shapes"]:
            out[n] = out.get(n, 0) + 1
        if p.get("texts"):
            out["labels"] = len(p["texts"])
        if p.get("places"):
            out["cells"] = len(p["places"])
        return out

    if a.get("dry_run"):
        work, _lib, cell, db = T._ldb(c, a, write=False, need=not create)
        with db.lock:
            p, _ = planned(db, cell, work)
        return {"dry_run": True, **p["out"], "drawn": counts(p), "note": "nothing was drawn; call again without dry_run"}

    def fn(db, cell):
        if create and db.layout.cell(cell) is None:
            db.new_cell(cell)
        p, prof = planned(db, cell, c.work)
        for sc in p.get("stdcells", ()):
            if db.layout.cell(sc) is None:
                db.add_stdcell(sc)
        with db.lock:
            L = lambda n: db.layout.layer(*prof.layers[n])
            ops = [("ins", L(n), b) for n, b in p["shapes"]]
            ops += [("ins", L(n), kdb.Text(t, kdb.Trans(pt))) for n, t, pt in p.get("texts", ())]
            ops += [("iins", kdb.CellInstArray(db.cell(ch).cell_index(), tr), 0) for ch, tr in p.get("places", ())]
            db._commit(cell, ops)
        return {"ok": True, **p["out"], "drawn": counts(p)}
    res = T._lwrite(c, a, op, fn, need=not create)
    if after is not None:
        res = after(res)
    return res


def _schematic_add(c, a: dict, op: str, items: list[tuple[str, dict, dict[str, str]]], ports: list[tuple[str, str]]):
    """Instances into the cell's schematic, each pin on a net by a label: items [(symbol, params, {pin: net})]; ports
    [(name, ipin | opin | iopin)] added when the schematic has no port of that name."""
    T = _T()
    lib, cell = a["lib"], a["cell"]
    prj = c.srv.project(c.work)
    if not prj.library(lib).cell_path(cell, ".sch").is_file():
        return {"schematic": f"{cell} has no schematic: add the cells to it yourself, or create it first"}

    def fn(ed):
        f = ed._load()
        have = {str(x.props.get("lab")) for x in f.comps
                if x.sym.split("/")[-1] in ("ipin.sym", "opin.sym", "iopin.sym")}
        added = []
        for name, kind in ports:
            if name not in have:
                ed.add_instance(f"devices/{kind}.sym", None, None, 0, 0, {"lab": name}, placed="auto")
                added.append(name)
        names, nets = [], {}
        for sym, params, conns in items:
            n = ed.add_instance(sym, None, None, 0, 0, params, placed="auto")
            names.append(n)
            for pin, net in conns.items():
                nets.setdefault(net, []).append(f"{n}:{pin}")
        if nets:
            ed.connect_nets(list(nets.items()), "label", LABEL_SYMBOL, False)
        return {"instances": names, "ports_added": added}
    try:
        return {"schematic": T._write(c, {"lib": lib, "cell": cell, "reason": a["reason"]}, op, fn)}
    except T.ToolError as e:
        # the layout is drawn already (its own operation): say so instead of failing the call as if nothing happened
        return {"schematic": f"not changed: {e}", "note": "the layout part is drawn (its own operation in the "
                "changeset): add these cells to the schematic yourself, or undo that operation"}


def _supplies() -> dict[str, str]:
    return {"VGND": "VGND", "VNB": "VGND", "VPB": "VDPWR", "VPWR": "VDPWR"}


# ------------------------------------------------------------------------------------------ the tools


def tt_frame(c, a: dict):
    """The TT frame of a tile: prBoundary, the template pins, the power stripes (the cell's layout is made if missing)."""
    tiles = a.get("tiles") or "1x2"
    stripes = a.get("stripes")
    if stripes is not None:
        try:
            stripes = [(s["net"], float(s["x"])) if isinstance(s, dict) else (s[0], float(s[1])) for s in stripes]
        except (KeyError, IndexError, TypeError, ValueError) as e:
            raise _T().ToolError('stripes is [{"net": "VGND", "x": 154}, {"net": "VDPWR", "x": 157}] (x: the left edge, um)') from e
    if not tt.tile_top(a.get("cell", "")):
        note = (f"{a.get('cell')}: the export names the GDS's top cell after its top_module (tt_um_<name>); the cell "
                "keeps its name here")
    else:
        note = None
    labels = a.get("labels") or []

    def plan(db, cell, r, prof, pdk):
        tpl = tt.Template(tiles, db.layout.dbu)
        top = db.layout.cell(cell)
        if top is not None:
            li = db.layout.find_layer(235, 4)
            if li is not None and not top.shapes(li).is_empty():
                raise ValueError(f"{cell} has a prBoundary already: the frame is drawn (move the stripes by hand, or "
                                 "start from an empty cell)")
        shapes, texts, made = tt.frame(r, tpl, stripes, float(a.get("stripe_width") or 2.0),
                                       float(5.0 if a.get("margin") is None else a["margin"]))
        texts += [tt.label(r, tpl, p) for p in labels]
        out = {"tiles": tiles, "die_um": [round(tpl.die.width() * tpl.dbu, 3), round(tpl.die.height() * tpl.dbu, 3)],
               "stripes": {n: [_um_box(b, tpl.dbu) for b in bs] for n, bs in made.items()}, "template_pins": len(tpl.pins),
               "labelled": labels, **({"note": note} if note else {})}
        # a cell with something drawn in it already: the frame may touch none of it (ends [], checked by _draw)
        busy = top is not None and not top.is_empty()
        return {"shapes": shapes, "texts": texts, "out": out, "ends": [] if busy else None,
                "what": "the frame", "hint": "start from an empty cell, or move what is drawn off the stripes and pins"}
    return _draw(c, a, "tt_frame", plan, create=True)


def tt_connect_pin(c, a: dict):
    """A template pin to a placed cell's pin or a point: drop, via stacks, run, label."""
    T = _T()
    pin = (a.get("pin") or "").strip()
    to = a.get("to")
    if not pin or to is None:
        raise T.ToolError('pin and to are required: pin "ui_in[0]", to {"instance": "x_sync", "pin": "d"} or a point [x, y]')

    def plan(db, cell, r, prof, pdk):
        ly, top = db.layout, db.cell(cell)
        tpl = tt.Template(tiles_of(ly, top, a.get("tiles")), ly.dbu)
        pb = tpl.pin(pin)
        toward = kdb.Point(pb.center().x, pb.center().y)
        if isinstance(to, dict):
            inst = find_instance(ly, top, to.get("instance"))
            metal, box, pt = tt.inst_pin(ly, inst, prof, str(to.get("pin") or ""), toward, to.get("metal"))
            small = box.area() > 0 and max(box.width(), box.height()) <= r.d(5.0)
            target = kdb.Point(r.snap(box.center().x), r.snap(box.center().y)) if small else pt
            width = min(box.width(), box.height()) if small else None
            end_box = box if small else kdb.Box(pt, pt).enlarged(1, 1)
            what = f"{inst.property('undine_inst') or ly.cell(inst.cell_index).name}.{to.get('pin')}"
        else:
            target = _point(r, to, "to")
            metal = a.get("to_layer") or a.get("layer") or "met3"
            width, end_box, what = None, kdb.Box(target, target).enlarged(1, 1), f"{T._um(to[0])},{T._um(to[1])}"
        layer = a.get("layer") or "met3"
        w = tt._width(r, layer, a.get("width")) if a.get("width") else max(tt._width(r, layer, None), r.up(width or 0))
        hop = r.d(T._um(a["hop"])) if a.get("hop") is not None else None
        run_y = r.d(T._um(a["run_y"])) if a.get("run_y") is not None else None
        shapes = tt.connect_pin(r, tpl, pin, target, metal, layer, w, hop, run_y)
        texts = [] if a.get("label") is False or pin in _top_labels(ly, top, prof.layers["met4.label"]) else \
            [tt.label(r, tpl, pin)]
        out = {"pin": pin, "to": what, "at_um": [round(target.x * ly.dbu, 3), round(target.y * ly.dbu, 3)],
               "target_layer": metal, "layer": layer, "width_um": round(w * ly.dbu, 3),
               **({"hop_um": round(hop * ly.dbu, 3)} if hop is not None else {}),
               **({"run_y_um": round(run_y * ly.dbu, 3)} if run_y is not None else {}), "labelled": bool(texts)}
        return {"shapes": shapes, "texts": texts, "out": out, "ends": [("met4", pb), (metal, end_box)],
                "what": f"the route from {pin} to {what}",
                "hint": "move the target, give layer (another layer for the run), hop, or route by hand with route"}
    return _draw(c, a, "tt_connect_pin", plan)


def tt_power(c, a: dict):
    """A point on a rail or supply to a stripe, or a hardened macro's met4 straps to both stripes."""
    T = _T()
    if bool(a.get("at")) == bool(a.get("instance")):
        raise T.ToolError('give at [x, y] with net and layer (a rail or a cell\'s supply to that stripe), or instance '
                          '(a hardened macro: its met4 straps to both stripes)')

    def plan(db, cell, r, prof, pdk):
        ly, top = db.layout, db.cell(cell)
        stripes = _supply_rects(ly, top)
        if a.get("at"):
            net = a.get("net") or ""
            layer = a.get("layer") or ""
            if not layer:
                raise ValueError("layer is required: the layer of the rail or supply at the point (li1, met1 ... met4)")
            pt = _point(r, a["at"], "at")
            w = tt._width(r, "met3", a.get("width") or 0.5)
            shapes = tt.to_stripe(r, stripes, net, pt, layer, w, int(a.get("cuts") or 3))
            s = tt.stripe_for(stripes, net, pt.x, pt.y)
            out = {"net": net, "from_um": [round(pt.x * ly.dbu, 3), round(pt.y * ly.dbu, 3)], "layer": layer,
                   "stripe_um": _um_box(s, ly.dbu)}
            return {"shapes": shapes, "out": out, "ends": [(layer, kdb.Box(pt, pt).enlarged(1, 1)), ("met4", s)],
                    "what": f"the strap to {net}", "hint": "move the point along the rail, or give width / cuts"}
        inst = find_instance(ly, top, a["instance"])
        child = ly.cell(inst.cell_index)
        vpwr, vgnd = a.get("vpwr") or "VPWR", a.get("vgnd") or "VGND"
        pins = tt.pins_of(ly, child, prof)
        t = inst.cplx_trans
        k = 1 / ly.dbu
        boxes = {n: [t * kdb.Box(*[int(round(v * k)) for v in b]) for p in pins.get(n, []) if p.metal == "met4"
                     for b in p.boxes] for n in (vpwr, vgnd)}
        li = ly.find_layer(*prof.layers["met4.pin"])
        if li is not None:
            labelled = {kdb.Box(*[int(round(v * k)) for v in b]) for ps in pins.values() for p in ps for b in p.boxes}
            loose = [s.bbox() for s in child.shapes(li).each() if not s.is_text() and s.bbox() not in labelled]
            if loose:
                raise ValueError(f"{child.name} has {len(loose)} met4 pin shape(s) without a label (at "
                                 f"{_um_box(loose[0], ly.dbu)}): which supply they are is not known; join its straps "
                                 "with tt_power at a point on each")
        bbox = t * layoutpins_outline(ly, child, prof)
        y_top = r.snap(r.d(T._um(a["y_top"]))) if a.get("y_top") is not None else r.snap(bbox.top + r.d(3.0))
        y_bot = r.snap(r.d(T._um(a["y_bot"]))) if a.get("y_bot") is not None else r.snap(bbox.bottom - r.d(5.0))
        bus = tt._width(r, "met3", a.get("bus_width") or 1.2)
        shapes = tt.macro_power(r, stripes, bbox, boxes[vpwr], boxes[vgnd], y_top, y_bot, bus)
        ends = [("met4", b) for b in boxes[vpwr] + boxes[vgnd]] + [("met4", s) for bs in stripes.values() for s in bs]
        out = {"instance": a["instance"], "straps": {vpwr: len(boxes[vpwr]), vgnd: len(boxes[vgnd])},
               "y_top_um": round(y_top * ly.dbu, 3), "y_bot_um": round(y_bot * ly.dbu, 3)}
        return {"shapes": shapes, "out": out, "ends": ends, "what": f"the power of {a['instance']}",
                "hint": "give y_top / y_bot where the buses' rows are free (above and below the macro)"}
    return _draw(c, a, "tt_power", plan)


def layoutpins_outline(ly: kdb.Layout, cell: kdb.Cell, prof) -> kdb.Box:
    o = layoutpins.outline(ly, cell, prof.layers.get("prBoundary"))
    if o is None:
        raise ValueError(f"{cell.name} draws nothing")
    k = 1 / ly.dbu
    return kdb.Box(*[int(round(v * k)) for v in o])


def tt_tie_row(c, a: dict):
    """One conb_1 per unused output under its pin, in a row with taps and fill, rails to the stripes."""
    T = _T()
    asked = a.get("pins") or "unused"
    plan_out: dict = {}

    def plan(db, cell, r, prof, pdk):
        ly, top = db.layout, db.cell(cell)
        tpl = tt.Template(tiles_of(ly, top, a.get("tiles")), ly.dbu)
        stripes = _supply_rects(ly, top)
        used = _top_labels(ly, top, prof.layers["met4.label"])
        if asked == "unused":
            tied = [p for p in tpl.pins if p.split("[")[0] in tt.TIED_GROUPS and p not in used]
        elif isinstance(asked, list):
            tied = [str(p) for p in asked]
            for p in tied:
                tpl.pin(p)
            if (both := sorted(set(tied) & used)):
                raise ValueError(f"{', '.join(both)} has a label already (it is used): leave it out of pins")
        else:
            raise ValueError('pins is "unused" (every uo_out / uio_out / uio_oe without a label) or a list of pins')
        if not tied:
            raise ValueError("every output has a label already: nothing to tie")
        y = r.snap(r.d(T._um(a["y"]))) if a.get("y") is not None else r.snap(tpl.die.top - r.d(TIE_ROW_FROM_TOP))
        widths = _widths(pdk, (tt.TIE, tt.TAP, tt.FILL1, tt.FILL2))
        sly = stdcell_layout(pdk, tt.TIE)[1]
        lo = [p for p in tt.pins_of(sly, sly.cell(tt.TIE), prof).get("LO", []) if p.metal == "li1"]
        if not lo:
            raise ValueError(f"{tt.TIE} has no LO label on li1 in the PDK's GDS")
        lo_pt = kdb.Point(int(round(lo[0].at[0] / ly.dbu)), int(round(lo[0].at[1] / ly.dbu)))
        places, shapes, texts, los, span = tt.tie_row(r, tpl, tied, y, widths, lo_pt)
        rowbox = kdb.Box(span[0], y, span[1], y + r.d(tt.ROW_H))
        if (hit := _occupied(ly, top, rowbox)):
            raise ValueError(f"the row {_um_box(rowbox, ly.dbu)} overlaps {', '.join(hit[:4])}: give another y")
        shapes += tt.row_power(r, stripes, span[0], span[1], y)
        plan_out["tied"] = sorted(los, key=tpl.x)
        out = {"tied": plan_out["tied"], "row_um": _um_box(rowbox, ly.dbu), "cells": len(places)}
        return {"shapes": shapes, "texts": texts, "places": places, "stdcells": (tt.TIE, tt.TAP, tt.FILL1, tt.FILL2),
                "out": out, "ends": [("met4", tpl.pin(n)) for n in los] + [("met4", s) for bs in stripes.values() for s in bs],
                "what": "the tie row", "hint": "give another y for the row"}

    def after(res):
        if a.get("schematic") is False:
            return res
        items = [("sky130_stdcells/conb_1.sym", {"name": f"x_tie_{_ident(p)}", **_supplies()}, {"LO": p})
                 for p in plan_out["tied"]]
        return {**res, **_schematic_add(c, a, "tt_tie_row", items,
                                        [(p, "opin") for p in plan_out["tied"]] + [("VDPWR", "iopin"), ("VGND", "iopin")])}
    return _draw(c, a, "tt_tie_row", plan, after=after)


def _ident(pin: str) -> str:
    return pin.replace("[", "").replace("]", "")


def tt_antenna_diode(c, a: dict):
    """A tap and a diode_2 in a row of their own at x, y (the VGND rail), the rails to the stripes, the DIODE up to a
    metal."""
    T = _T()
    if not a.get("at"):
        raise T.ToolError("at is required: [x, y] of the row's left end and its VGND rail (um)")
    flip = bool(a.get("flip"))
    up = a.get("up_to") or "met2"
    plan_out: dict = {}

    def plan(db, cell, r, prof, pdk):
        ly, top = db.layout, db.cell(cell)
        stripes = _supply_rects(ly, top)
        p0 = _point(r, a["at"], "at")
        widths = _widths(pdk, (tt.TAP, tt.DIODE))
        places = tt.row(r, p0.x, p0.y, [tt.TAP, tt.DIODE], widths, flip)
        x_right = p0.x + (widths[tt.TAP] + widths[tt.DIODE]) * r.d(tt.SITE)
        rowbox = kdb.Box(p0.x, p0.y - r.d(tt.ROW_H) if flip else p0.y, x_right, p0.y if flip else p0.y + r.d(tt.ROW_H))
        if (hit := _occupied(ly, top, rowbox)):
            raise ValueError(f"the diode's row {_um_box(rowbox, ly.dbu)} overlaps {', '.join(hit[:4])}: give another at")
        shapes = tt.row_power(r, stripes, p0.x, x_right, p0.y, flip)
        sly = stdcell_layout(pdk, tt.DIODE)[1]
        d = [p for p in tt.pins_of(sly, sly.cell(tt.DIODE), prof).get("DIODE", []) if p.metal == "li1"]
        if not d:
            raise ValueError(f"{tt.DIODE} has no DIODE label on li1 in the PDK's GDS")
        tr = places[1][1]
        k = 1 / sly.dbu
        at = kdb.Point(int(round(d[0].at[0] * k)), int(round(d[0].at[1] * k)))
        li = sly.find_layer(*prof.layers["li1"])
        under = [p.bbox() for p in kdb.Region(sly.cell(tt.DIODE).shapes(li)).merged().each() if p.inside(at)] \
            if li is not None else []
        pt = tr * (under[0].center() if under else at)      # the middle of its li1: the label sits by the VGND rail
        pt = kdb.Point(r.snap(pt.x), r.snap(pt.y))
        tt._metal(r, up)
        shapes += tt.stack(r, pt.x, pt.y, "li1", up, horizontal=False)
        plan_out["at"] = [round(pt.x * ly.dbu, 3), round(pt.y * ly.dbu, 3)]
        out = {"diode_um": plan_out["at"], "layer": up, "row_um": _um_box(rowbox, ly.dbu),
               "note": f"join the net to the diode's {up} at diode_um (route, or tt_connect_pin to that point)"}
        return {"shapes": shapes, "places": places, "stdcells": (tt.TAP, tt.DIODE), "out": out,
                "ends": [("met4", s) for bs in stripes.values() for s in bs], "what": "the antenna diode's row",
                "hint": "give another at for the row"}

    def after(res):
        net = a.get("net")
        if a.get("schematic") is False or not net:
            return res
        items = [("sky130_stdcells/diode_2.sym", {"name": f"x_dio_{_ident(net)}", **_supplies()}, {"DIODE": net})]
        return {**res, **_schematic_add(c, a, "tt_antenna_diode", items, [])}
    return _draw(c, a, "tt_antenna_diode", plan, after=after)


# ------------------------------------------------------------------------------------------ the checks


def floorplan_report(srv, work: str, lib: str, cell: str, a: dict) -> dict:
    """tt_floorplan's answer (also the HTTP route's): the blocks given, or the cell's placed cells (standard cells
    left out), and the links given, or the schematic's nets between them and the template pins."""
    prj = srv.project(work)
    pdk = prj.pdk
    prof = pdk.profile if pdk else None
    if prof is None or prof.family != tt.FAMILY or prof.stack is None:
        raise ValueError("the floorplan check is for Tiny Tapeout SKY130 tiles")
    db = srv.db(work, lib)
    with db.lock:
        ly = db.layout
        top = ly.cell(cell)
        if top is None and not a.get("blocks"):
            raise KeyError(f"no layout cell {cell} in {lib}: give blocks to plan before drawing")
        tiles = tiles_of(ly, top, a.get("tiles"))
        tpl = tt.Template(tiles, ly.dbu)
        r = drawing.Rules(prof, ly.dbu)
        try:
            stripes = tt.stripes_of(ly, top) if top is not None else {}
        except Exception:
            stripes = {}
        if not stripes:
            _, _, stripes = tt.frame(r, tpl, None)
        on_pins = set(a.get("on_pins") or [])
        blocks = []
        k = 1 / ly.dbu
        to_pins = lambda pins, t: {n: [(p.metal, t * kdb.Point(int(round(p.at[0] * k)), int(round(p.at[1] * k)))) for p in ps]
                                   for n, ps in pins.items()}
        if a.get("blocks"):
            for b in a["blocks"]:
                name = str(b.get("name") or b.get("cell") or "")
                if not name:
                    raise ValueError("each block needs a name (or a cell)")
                rot = int(float(b.get("rot") or 0)) % 360
                if rot % 90:
                    raise ValueError(f"{name}: rot is 0, 90, 180 or 270")
                t = kdb.Trans(rot // 90, bool(b.get("mirror")), r.snap(r.d(float(b.get("x") or 0))),
                              r.snap(r.d(float(b.get("y") or 0))))
                if b.get("cell"):
                    cly, cc = _cell_layout(srv, work, b.get("lib") or lib, b["cell"], pdk)
                    ck = 1 / cly.dbu
                    o = layoutpins.outline(cly, cc, prof.layers.get("prBoundary"))
                    if o is None:
                        raise ValueError(f"{b['cell']} draws nothing")
                    box = t * kdb.Box(*[int(round(v * ck)) for v in o])
                    pins = {n: [(p.metal, t * kdb.Point(int(round(p.at[0] * ck)), int(round(p.at[1] * ck)))) for p in ps]
                            for n, ps in tt.pins_of(cly, cc, prof).items()}
                elif b.get("w") and b.get("h"):
                    box = t * kdb.Box(0, 0, r.snap(r.d(float(b["w"]))), r.snap(r.d(float(b["h"]))))
                    pins = {}
                else:
                    raise ValueError(f"{name}: give its cell (its size and pins from its layout) or w and h (an estimate)")
                blocks.append({"name": name, "box": box, "pins": pins, "on_pins": bool(b.get("on_pins")) or name in on_pins})
        else:
            skipped = 0
            for inst, iid in instance_ids(ly, top):
                child = ly.cell(inst.cell_index)
                if prof.stdcell(child.name) is not None:
                    skipped += 1
                    continue
                name = inst.property("undine_inst") or iid
                o = layoutpins.outline(ly, child, prof.layers.get("prBoundary"))
                if o is None:
                    continue
                t = inst.cplx_trans
                box = t * kdb.Box(*[int(round(v * k)) for v in o])
                blocks.append({"name": name, "box": box, "pins": to_pins(tt.pins_of(ly, child, prof), t),
                               "on_pins": name in on_pins})
        links = []
        for ln in a.get("links") or []:
            if isinstance(ln, dict):
                links.append({"from": ln.get("from"), "to": ln.get("to")})
            elif isinstance(ln, (list, tuple)) and len(ln) == 2:
                links.append({"from": ln[0], "to": ln[1]})
            else:
                raise ValueError('a link is {"from": "block.pin" or a template pin, "to": ...} or [from, to]')
        derived = False
        if not links and not a.get("blocks") and top is not None:
            links = _schematic_links(srv, work, lib, cell, blocks, tpl)
            derived = bool(links)
        try:
            num = lambda k, d: d if a.get(k) is None else float(a[k])     # noqa: E731
            out = tt.floorplan(tpl, blocks, links, stripes, prof, num("min_gap", 2.0), num("max_utilisation", 0.8),
                               tuple(a.get("layers") or ("met2", "met3")))
        except tt.AssemblyError as e:
            raise ValueError(str(e)) from e
    out["tiles"] = tiles
    out["links"] = len(links)
    if derived:
        out["links_from"] = "the schematic's nets"
    if not a.get("blocks") and top is not None:
        out["standard_cells_left_out"] = skipped
    return out


def _schematic_links(srv, work: str, lib: str, cell: str, blocks: list[dict], tpl: tt.Template) -> list[dict]:
    """The links of the schematic's nets: per net (not a supply), its ends among the blocks' pins and the template pin
    of its name, each joined to the first."""
    pins = _schematic_conn(srv, work, lib, cell)
    names = {b["name"]: b for b in blocks}
    ends: dict[str, list[str]] = {}
    for inst, conns in pins.items():
        if inst not in names:
            continue
        for pin, net in conns.items():
            if pin in names[inst]["pins"] and net.upper() not in tt.GROUND + tt.POWER:
                ends.setdefault(net, []).append(f"{inst}.{pin}")
    out = []
    for net, es in ends.items():
        es = ([net] if net in tpl.pins else []) + es
        out += [{"from": es[0], "to": e} for e in es[1:]]
    return out


def _schematic_conn(srv, work: str, lib: str, cell: str) -> dict[str, dict[str, str]]:
    from undine.schematics import schematic, xschem
    prj = srv.project(work)
    sch = prj.library(lib).cell_path(cell, ".sch")
    if not sch.is_file():
        return {}
    conn = schematic.connectivity(sch, xschem.SymbolResolver(prj.symbol_paths()), cell)
    return {d.name: dict(d.nets) for d in conn.devices}


def connectivity_report(srv, work: str, lib: str, cell: str, a: dict) -> dict:
    """tt_connectivity's answer (also the HTTP route's): ttassembly.connectivity, with the schematic's nets as the
    expected connections of the bound cells' pins."""
    prj = srv.project(work)
    prof = prj.pdk.profile if prj.pdk else None
    if prof is None or prof.family != tt.FAMILY or prof.stack is None:
        raise ValueError("the connectivity check is for Tiny Tapeout SKY130 tiles")
    db = srv.db(work, lib)
    conns = _schematic_conn(srv, work, lib, cell)
    with db.lock:
        ly = db.layout
        top = ly.cell(cell)
        if top is None:
            raise KeyError(f"no layout cell {cell} in {lib}")
        expect: dict[str, list] = {}
        unbound = []
        k = 1 / ly.dbu
        for inst, iid in instance_ids(ly, top):
            name = inst.property("undine_inst")
            if not name:
                continue
            if name not in conns:
                unbound.append(name)
                continue
            pins = tt.pins_of(ly, ly.cell(inst.cell_index), prof)
            t = inst.cplx_trans
            for pin, net in conns[name].items():
                if net.upper() in tt.GROUND + tt.POWER:
                    continue
                for p in pins.get(pin, []):
                    pt = t * kdb.Point(int(round(p.at[0] * k)), int(round(p.at[1] * k)))
                    expect.setdefault(net, []).append((p.metal, pt, f"{name}.{pin}"))
        g = tuple(tt.GROUND) + tuple(a.get("ground") or ())
        pw = tuple(tt.POWER) + tuple(a.get("power") or ())
        tied = a.get("tied") or ()
        if isinstance(tied, str) or not all(isinstance(x, str) for x in tied):
            raise ValueError('tied is a list of labels tied by design: ["uo_out[0]", "xsar.VREFN", "ana_cdac8.VREFN"]')
        out = tt.connectivity(ly, top, prof, expect, g, pw, tied=tuple(tied))
    out["schematic"] = bool(conns)
    if unbound:
        out["not_in_schematic"] = unbound
    return out


def tt_floorplan(c, a: dict):
    T = _T()
    work, lib, cell, _db = T._ldb(c, a, write=False, need=not a.get("blocks"))
    try:
        return floorplan_report(c.srv, work, lib, cell, a)
    except (KeyError, ValueError) as e:
        raise _tool_error(e) from e


def tt_connectivity(c, a: dict):
    T = _T()
    work, lib, cell, _db = T._ldb(c, a, write=False)
    try:
        return connectivity_report(c.srv, work, lib, cell, a)
    except (KeyError, ValueError) as e:
        raise _tool_error(e) from e


# ------------------------------------------------------------------------------------------ the tool table


def specs(T) -> list[dict]:
    """The entries of agent_tools.TOOLS (T: that module, for its schema pieces)."""
    S, NUM, LIBCELL, REASON, _obj = T.S, T.NUM, T.LIBCELL, T.REASON, T._obj
    PT = {"type": "array", "items": NUM}
    DRY = {"dry_run": {"type": "boolean", "description": "say what it would draw, draw nothing"}}
    TILES = {"tiles": {"type": "string", "enum": ["1x2", "2x2"], "description": "the tile size (default: the frame's, else 1x2)"}}
    return [
        {"name": "tt_frame", "write": True, "fn": tt_frame,
         "description": "Tiny Tapeout (SKY130 analog, 1.8 V): draw the frame of a tile in your changeset's layout, the cell's "
                        "layout made when it has none: the prBoundary of the 1x2 (161 x 225.76 um) or 2x2 (334.88 x 225.76) "
                        "project area, every template pin (clk, ena, rst_n, ui_in, uo_out, uio_*, ua[0..7]) on met4 and "
                        "met4.pin at its fixed place, and the VGND / VDPWR met4 stripes (also on met4.pin, labelled; "
                        "default 2 um wide, VGND 7 um and VDPWR 4 um from the east edge, 5 um from the bottom and top). "
                        "Unused pins carry no label; tt_connect_pin and tt_tie_row label the ones they connect "
                        "(labels: label some now). The cell can keep a neutral name: the export's top_module (tt_um_<name>) "
                        "names the GDS's top cell. dry_run: what it would draw.",
         "input_schema": _obj({**LIBCELL, **TILES, "stripes": {"type": "array", "items": {"type": "object"},
                                                                "description": "[{net: VGND | VDPWR, x: left edge um}, ...]"},
                               "stripe_width": NUM, "margin": NUM, "labels": {"type": "array", "items": S}, **DRY, **REASON},
                              ["lib", "cell", "reason"])},
        {"name": "tt_connect_pin", "write": True, "fn": tt_connect_pin,
         "description": "Tiny Tapeout: connect a template pin of the tile (a top-edge pin such as ui_in[0], uo_out[1], clk, "
                        "or ua[n] on the bottom edge) to a placed cell's pin (to {instance: bound name or id, pin: its "
                        "label, metal?}: a hardened macro's edge pin, to the centre of its pin shape) or to a point (to "
                        "[x, y], to_layer: its metal): a met4 drop from the pin to the target's height, a via stack to "
                        "layer (default met3), the run along it to the target (at the target's height, or at run_y and "
                        "then up or down to it on the same layer: past a rail or strap at the target's height), a via "
                        "stack onto the target's metal, and the pin's met4 label. hop: a height where the drop leaves met4 for met2 (an antenna jumper: a "
                        "long drop into a small gate splits into two runs, each under Magic's per-layer ratio). width "
                        "(default the pin shape's narrow side). Refused when it would touch another net or break a "
                        "spacing. dry_run: what it would draw.",
         "input_schema": _obj({**LIBCELL, "pin": S, "to": {"anyOf": [{"type": "object"}, PT]}, "to_layer": S, "layer": S,
                               "width": NUM, "hop": NUM, "run_y": NUM, "label": {"type": "boolean"}, **TILES, **DRY, **REASON},
                              ["lib", "cell", "pin", "to", "reason"])},
        {"name": "tt_power", "write": True, "fn": tt_power,
         "description": "Tiny Tapeout: power to the tile's stripes. at [x, y] on layer (a cell's rail or supply pin) with net "
                        "VGND or VDPWR: a via stack up to met3 there, a met3 strap (it may pass under the other stripe) "
                        "and a via3 array onto the nearest stripe of that net (width, default 0.5 um; cuts). Or instance "
                        "(a hardened macro with vertical met4 straps, vpwr / vgnd their labels, default VPWR / VGND): the "
                        "VPWR straps extended up to y_top and joined by a met3 bus to VDPWR, the VGND straps extended down "
                        "to y_bot and joined by a met4 bus into VGND (no met5; refused when the bus would cross the other "
                        "stripe, the macro overlaps a stripe or has unlabelled met4 pin shapes). Refused when it would "
                        "touch another net or break a spacing. dry_run: what it would draw.",
         "input_schema": _obj({**LIBCELL, "net": {"type": "string", "enum": ["VGND", "VDPWR"]}, "at": PT, "layer": S,
                               "width": NUM, "cuts": {"type": "integer"}, "instance": S, "vpwr": S, "vgnd": S,
                               "y_top": NUM, "y_bot": NUM, "bus_width": NUM, **DRY, **REASON}, ["lib", "cell", "reason"])},
        {"name": "tt_tie_row", "write": True, "fn": tt_tie_row,
         "description": "Tiny Tapeout: tie the unused outputs low, as TT asks: one sky130_fd_sc_hd__conb_1 per pin, its LO "
                        "under the pin on the 2.76 um pitch, up an li1-met4 stack and a met4 drop to the pin (labelled), in "
                        "one standard-cell row under the top edge (VGND rail at y, default 11.76 um below the top) with a "
                        "tap in every slot and fill between, its rails strapped to the stripes. pins: 'unused' (default: "
                        "every uo_out / uio_out / uio_oe without a label: connect the used ones first) or a list. With "
                        "schematic (default true) the tie cells and their output ports go into the cell's schematic too "
                        "(LO on the pin's net, supplies VDPWR / VGND), so LVS compares the same devices; that is a second "
                        "operation after the layout's, and when it fails the answer says so and the row stays drawn. "
                        "dry_run: what it would draw.",
         "input_schema": _obj({**LIBCELL, "pins": {"anyOf": [S, {"type": "array", "items": S}]}, "y": NUM,
                               "schematic": {"type": "boolean"}, **TILES, **DRY, **REASON}, ["lib", "cell", "reason"])},
        {"name": "tt_antenna_diode", "write": True, "fn": tt_antenna_diode,
         "description": "Tiny Tapeout: an antenna diode for a net that reaches a gate from a pin (ua[n] into an analog "
                        "input, a long route into a macro's input): a row of a tap and a sky130_fd_sc_hd__diode_2 at at "
                        "[x, y] (the row's left end and its VGND rail; flip: mirrored, VPWR rail 2.72 um below), its rails "
                        "strapped to the stripes, and a via stack from the diode's li1 up to up_to (default met2). The "
                        "answer gives that point (diode_um): join the net there (route, tt_connect_pin). With net and "
                        "schematic (default true) the diode goes into the cell's schematic on that net (a second operation "
                        "after the layout's: when it fails the answer says so and the row stays drawn). Then check with "
                        "run_checks (Magic antenna). dry_run: what it would draw.",
         "input_schema": _obj({**LIBCELL, "at": PT, "flip": {"type": "boolean"}, "up_to": S, "net": S,
                               "schematic": {"type": "boolean"}, **DRY, **REASON}, ["lib", "cell", "at", "reason"])},
        {"name": "tt_floorplan", "write": False, "fn": tt_floorplan,
         "description": "Tiny Tapeout: check a tile's floorplan, before drawing (blocks: [{name, cell, lib?, x, y, rot, "
                        "mirror} from their layouts, or {name, w, h, x, y} as estimates]) or as placed (the cell's "
                        "placed cells, standard cells left out): every block inside the die and off the stripes and the "
                        "template pins (on_pins: blocks whose own pins sit on them), none overlapping, the area against "
                        "the die (utilisation; max_utilisation default 0.8 warns), gaps under min_gap (default 2 um) that "
                        "are no abutment, each link (links: [{from: 'block.pin' or a template pin, to}], default the "
                        "schematic's nets) leaving its block on the edge that faces the other end, the pitches of the pins "
                        "two blocks join (links that do not line up need a jog), and per channel the jogs against its "
                        "tracks on layers (default met2, met3).",
         "input_schema": _obj({**LIBCELL, **TILES, "blocks": {"type": "array", "items": {"type": "object"}},
                               "links": {"type": "array", "items": {"anyOf": [{"type": "object"}, {"type": "array", "items": S}]}},
                               "on_pins": {"type": "array", "items": S}, "min_gap": NUM,
                               "max_utilisation": NUM, "layers": {"type": "array", "items": S}}, ["lib", "cell"])},
        {"name": "tt_connectivity", "write": False, "fn": tt_connectivity,
         "description": "Tiny Tapeout: check a tile's metal connectivity (li1 to met4 and their vias only; no diffusion, "
                        "wells or substrate, which a flat LVS with the substrate as VGND would join): every ground label "
                        "(VGND, VSS, vssd1 ..., any case; ground adds names) anywhere in the hierarchy on a VGND stripe's "
                        "net and every power label (VPWR, VDD, vccd1 ...; power) on VDPWR's, no other label of a placed "
                        "cell on a stripe's net (a strap across a cell's own route), no two top labels on one net, and per "
                        "schematic net its bound cells' pins on one metal net, the top label's of that name. Labels "
                        "inside the PDK's standard cells are not checked against the stripes. tied: labels tied to a "
                        "supply or to each other by design ('uo_out[0]' a top label, 'xsar.VREFN' a placed cell's by "
                        "its instance or cell name), left out of the stripe and top-short rules. The tt_metal check of "
                        "the tt-sky130-analog target runs the same without the schematic's nets, and only warns on those "
                        "two rules.",
         "input_schema": _obj({**LIBCELL, "ground": {"type": "array", "items": S}, "power": {"type": "array", "items": S},
                               "tied": {"type": "array", "items": S}}, ["lib", "cell"])},
    ]
