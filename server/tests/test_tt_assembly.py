"""Tiny Tapeout tile assembly (layouts/ttassembly.py, agents/tt_tools.py): the frame passes the TT checks; the
floorplan check finds overlaps, narrow gaps, an over-full die, pins that face away, pitches that do not line up and
channels without the tracks their jogs need; the metal connectivity check finds supplies off the stripes, signals on
them, shorts and opens, and takes a via on a MIM plate as the plate's. Where sky130A with its PCells, KLayout, Magic
and Netgen are installed, a real tile (a hardened standard-cell macro and an analog inverter) is assembled only with
the tools and passes the TT checks, KLayout and Magic DRC, KLayout and Netgen LVS and Magic's antenna check."""
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import klayout.db as kdb  # noqa: E402

from undine.checks import tapeout  # noqa: E402
from undine.layouts import drawing  # noqa: E402
from undine.layouts import ttassembly as tt  # noqa: E402
from undine.pdks.pdk import Pdk  # noqa: E402

PDK = Pdk(name="sky130A", family="sky130", version="x", root=Path("/nonexistent/sky130A"))
PROF = PDK.profile
UM = 1000
P = {"top_module": "tt_um_t", "tiles": "1x2", "analog_pins": "0"}


def _put(ly, cell, shapes=(), texts=()):
    for n, b in shapes:
        cell.shapes(ly.layer(*PROF.layers[n])).insert(b)
    for n, t, p in texts:
        cell.shapes(ly.layer(*PROF.layers[n])).insert(kdb.Text(t, kdb.Trans(p)))


def _framed(name="tt_um_t"):
    ly = kdb.Layout()
    ly.dbu = 0.001
    top = ly.create_cell(name)
    r = drawing.Rules(PROF, ly.dbu)
    tpl = tt.Template("1x2", ly.dbu)
    shapes, texts, stripes = tt.frame(r, tpl)
    _put(ly, top, shapes, texts)
    return ly, top, r, tpl, stripes


def _box(x1, y1, x2, y2):
    return kdb.Box(*[int(round(v * UM)) for v in (x1, y1, x2, y2)])


def _pt(x, y):
    return kdb.Point(int(round(x * UM)), int(round(y * UM)))


# ------------------------------------------------------------------------------------------ the frame


def test_the_frame_alone_passes_every_tt_check_and_its_stripes_are_read_back():
    ly, top, r, tpl, stripes = _framed()
    s = {c["id"]: c["status"] for c in tapeout.run_checks(ly, "tt_um_t", PDK, "tt-sky130-analog", P)}
    assert all(v == "pass" for k, v in s.items() if k.startswith("tt_") and k != "tt_verilog"), s
    assert s["tt_metal"] == "pass"
    assert tt.stripes_of(ly, top) == stripes
    assert [round(b.left / UM, 3) for b in stripes["VGND"]] == [154.0] and stripes["VDPWR"][0].left == 157 * UM
    with pytest.raises(tt.AssemblyError, match="at least 1.2"):
        tt.frame(r, tpl, width_um=1.0)
    with pytest.raises(tt.AssemblyError, match="closer than 0.3 um to the VGND stripe"):
        tt.frame(r, tpl, [("VGND", 150), ("VDPWR", 152.1)])
    with pytest.raises(tt.AssemblyError, match="no pin of the TT template"):
        tpl.pin("ua[9]")


def test_a_tie_row_lines_each_tie_up_under_its_pin_on_the_pitch():
    ly, top, r, tpl, stripes = _framed()
    widths = {tt.TIE: 3, tt.TAP: 1, tt.FILL1: 1, tt.FILL2: 2}
    lo = kdb.Point(970, 1530)
    tied = ["uo_out[3]", "uo_out[1]", "uio_oe[7]"]
    places, shapes, texts, los, span = tt.tie_row(r, tpl, tied, 214 * UM, widths, lo)
    assert sorted(los) == sorted(tied) and {t for _, t, _ in texts} == set(tied)
    for n, p in los.items():
        assert p.x == tpl.x(n)
    ties = [tr for c, tr in places if c == tt.TIE]
    assert len(ties) == 3 and all(abs((tr * lo).x - los[n].x) <= 5 for tr, n in zip(ties, sorted(tied, key=tpl.x)))
    assert span[1] - span[0] == ((tpl.x("uo_out[1]") - tpl.x("uio_oe[7]")) // int(tt.TOP_PITCH * UM) + 1) * 2760
    with pytest.raises(tt.AssemblyError, match="not a top-edge pin"):
        tt.tie_row(r, tpl, ["ua[0]"], 214 * UM, widths, lo)


# ------------------------------------------------------------------------------------------ the floorplan check


def _plan(blocks, links=(), **kw):
    ly, top, r, tpl, stripes = _framed()
    return tt.floorplan(tpl, blocks, list(links), stripes, PROF, **kw)


def _block(name, x1, y1, x2, y2, pins=None, **kw):
    return {"name": name, "box": _box(x1, y1, x2, y2),
            "pins": {n: [("met3", _pt(*p))] for n, p in (pins or {}).items()}, **kw}


def test_floorplan_overlaps_the_die_the_stripes_and_the_template_pins():
    out = _plan([_block("a", 10, 10, 50, 50), _block("b", 40, 40, 80, 80), _block("c", 150, 20, 170, 40),
                 _block("d", 140, 222, 145, 225.5)])
    errs = "\n".join(out["errors"])
    assert not out["ok"]
    assert "a and b overlap" in errs
    assert "c [150.0, 20.0, 170.0, 40.0] leaves the die" in errs and "c overlaps the VGND stripe" in errs
    assert "d overlaps the template pin(s) clk, rst_n" in errs
    assert _plan([_block("d", 140, 222, 145, 225.5, on_pins=True)])["ok"]


def test_floorplan_gaps_narrower_than_a_lane_fail_and_abutted_blocks_do_not():
    out = _plan([_block("a", 10, 10, 50, 50), _block("b", 51, 10, 90, 50)])
    assert out["errors"] == ["a and b are 1.0 um apart along x: abut them or leave at least 2 um (a routing lane)"]
    assert _plan([_block("a", 10, 10, 50, 50), _block("b", 50, 10, 90, 50)])["ok"]
    assert _plan([_block("a", 10, 10, 50, 50), _block("b", 52, 10, 90, 50)])["ok"]
    assert _plan([_block("a", 10, 10, 50, 50), _block("b", 51, 60, 90, 90)])["ok"]       # not facing each other
    assert _plan([_block("a", 10, 10, 50, 50), _block("b", 51, 10, 90, 50)], min_gap_um=0.5)["ok"]


def test_floorplan_area_against_the_die():
    out = _plan([_block("a", 2, 2, 150, 200)])
    assert out["ok"] and out["area"]["utilisation_pct"] == pytest.approx(100 * 148 * 198 / (161 * 225.76), abs=0.1)
    assert "of the die is blocks (over 80 %)" in out["warnings"][0]
    assert _plan([_block("a", 2, 2, 150, 200)], max_util=0.9)["warnings"] == []
    out = _plan([_block("a", 0, 0, 152, 225), _block("b", 0, 0, 152, 225, on_pins=True)])
    assert any("a bigger tile (2x2)" in e for e in out["errors"])


def test_floorplan_a_pin_that_faces_away_from_its_other_end():
    a = _block("a", 10, 10, 30, 30, {"y": (10, 20), "z": (30, 20)})
    b = _block("b", 60, 10, 80, 30, {"a": (60, 20)})
    out = _plan([a, b], [{"from": "a.y", "to": "b.a"}])
    assert out["errors"] == ["a.y is on a's W edge, facing away from b.a: turn or mirror the block, or route round it"]
    assert {s["pin"]: s["faces"] for s in out["pin_sides"]} == {"a.y": False, "b.a": True}
    assert _plan([a, b], [{"from": "a.z", "to": "b.a"}])["ok"]
    top = _block("t", 130, 150, 140, 160, {"i": (138.46, 160)})
    out = _plan([top], [{"from": "ui_in[0]", "to": "t.i"}])
    assert out["ok"] and out["pin_sides"][0]["faces"] and out["groups"][0]["jogs"] == 0
    with pytest.raises(tt.AssemblyError, match="block b has no pin q"):
        _plan([a, b], [{"from": "a.z", "to": "b.q"}])


def test_floorplan_pitches_that_do_not_line_up_need_jogs_and_the_channel_their_tracks():
    """Four pins at 1 um on a's top edge into four at 2.76 um on b's bottom edge: three jogs. A 1 um channel has a met2
    and a met3 track (0.51 / 0.68 um pitch), too few; a 6 um one has 11 and 8."""
    assert (tt.track_pitch(PROF, "met2"), tt.track_pitch(PROF, "met3")) == (0.51, 0.68)

    def two(gap):
        a = _block("a", 20, 20, 40, 40, {f"o{i}": (25 + i, 40) for i in range(4)})
        b = _block("b", 20, 40 + gap, 40, 60 + gap, {f"i{i}": (25 + 2.76 * i, 40 + gap) for i in range(4)})
        return [a, b], [{"from": f"a.o{i}", "to": f"b.i{i}"} for i in range(4)]
    out = _plan(*two(1), min_gap_um=0.5)
    g = out["groups"][0]
    assert g["jogs"] == 3 and g["pitch_um"] == {"a": [1.0], "b": [2.76]} and g["max_offset_um"] == pytest.approx(5.28)
    assert out["channels"][0]["tracks"] == {"met2": 1, "met3": 1}
    assert any("needs 3 jog tracks and has 2" in e for e in out["errors"])
    assert any("different pitches" in w for w in out["warnings"])
    out = _plan(*two(6))
    assert out["ok"] and out["channels"][0]["capacity"] == 11 + 8
    out = _plan(*two(6), layers=("met2",))
    assert out["ok"] and out["channels"][0]["tracks"] == {"met2": 11}
    lined = [_block("a", 20, 20, 40, 40, {"o": (25, 40)}), _block("b", 20, 46, 40, 60, {"i": (25, 46)})]
    out = _plan(lined, [{"from": "a.o", "to": "b.i"}])
    assert out["ok"] and out["channels"] == [] and out["groups"][0]["jogs"] == 0


def test_floorplan_keeps_a_blocks_top_and_bottom_template_links_apart():
    """i0 / i1 under ui_in[0] / ui_in[1] (top edge, lined up) and o 3 um off ua[1] (bottom edge): two groups, the jog
    in the channel below the block; 0.3 um above the ua pins that channel has no track for it."""
    ly, top, r, tpl, stripes = _framed()
    x = lambda n: tpl.x(n) / UM                                                        # noqa: E731
    ua = tpl.pin("ua[1]")

    def blk(bottom):
        return _block("a", 105, bottom, 145, 120, {"i0": (x("ui_in[0]"), 120), "i1": (x("ui_in[1]"), 120),
                                                   "o": (x("ua[1]") + 3, bottom)})
    links = [{"from": "ui_in[0]", "to": "a.i0"}, {"from": "ui_in[1]", "to": "a.i1"}, {"from": "ua[1]", "to": "a.o"}]
    out = _plan([blk(80)], links)
    assert out["ok"] and out["warnings"] == [], out
    g = {tuple(x["between"]): x for x in out["groups"]}
    assert g[("a", "tt:top")]["jogs"] == 0 and g[("a", "tt:bottom")]["jogs"] == 1, g
    assert [c["between"] for c in out["channels"]] == [["a", "tt:bottom"]]
    ch = out["channels"][0]
    assert ch["box_um"][1] == round(ua.top / UM, 3) and ch["box_um"][3] == 80.0, ch
    low = ua.top / UM + 0.3
    out = _plan([blk(low)], links)
    assert any("between a and tt:bottom" in e and "has 0" in e for e in out["errors"]), out


def test_floorplan_takes_an_explicit_zero():
    assert _plan([_block("a", 10, 10, 50, 50), _block("b", 50.5, 10, 90, 50)], min_gap_um=0)["ok"]


# ------------------------------------------------------------------------------------------ refusals of the geometry


def test_macro_power_row_power_and_hop_refuse_what_they_cannot_draw():
    ly, top, r, tpl, stripes = _framed()
    v = [_box(110, 50, 111.6, 70)]
    g = [_box(120, 50, 121.6, 70)]
    mac = _box(105, 50, 130, 70)
    mp = lambda bbox=mac, vp=v, vg=g, yt=75, yb=45, st=stripes: tt.macro_power(r, st, bbox, vp, vg, yt * UM, yb * UM,
                                                                              1200)   # noqa: E731
    assert mp()
    with pytest.raises(tt.AssemblyError, match="needs vertical met4 straps of both supplies"):
        mp(vg=[])
    with pytest.raises(tt.AssemblyError, match="overlaps the VGND stripe"):
        mp(bbox=_box(105, 50, 155, 70))
    with pytest.raises(tt.AssemblyError, match="y_top is above the macro"):
        mp(yt=60)
    with pytest.raises(tt.AssemblyError, match="supply straps are horizontal"):
        mp(vp=[_box(106, 60, 128, 61.6)])
    swapped = {"VGND": stripes["VDPWR"], "VDPWR": stripes["VGND"]}                  # VDPWR between the macro and VGND
    with pytest.raises(tt.AssemblyError, match="would cross the VDPWR stripe"):
        mp(st=swapped)
    with pytest.raises(tt.AssemblyError, match="lies over the VGND stripe"):
        tt.row_power(r, stripes, 150 * UM, 155 * UM, 100 * UM)
    with pytest.raises(tt.AssemblyError, match="ends 1 um from the VGND stripe"):
        tt.row_power(r, stripes, 140 * UM, 153 * UM, 100 * UM)
    assert tt.row_power(r, stripes, 140 * UM, 150 * UM, 100 * UM)
    tgt = _pt(tpl.x("ui_in[0]") / UM - 10, 150)
    with pytest.raises(tt.AssemblyError, match="hop is a height between the pin and the run"):
        tt.connect_pin(r, tpl, "ui_in[0]", tgt, "met3", "met3", 300, hop=140 * UM)
    with pytest.raises(tt.AssemblyError, match="hop is too close to the run's height"):
        tt.connect_pin(r, tpl, "ui_in[0]", tgt, "met3", "met3", 300, hop=150 * UM + 500)
    assert tt.connect_pin(r, tpl, "ui_in[0]", tgt, "met3", "met3", 300, hop=190 * UM)


# ------------------------------------------------------------------------------------------ the connectivity check


def _sub(ly, name, shapes, texts):
    c = ly.create_cell(name)
    _put(ly, c, shapes, texts)
    return c


def test_connectivity_supplies_on_their_stripes_signals_off_them():
    ly, top, r, tpl, stripes = _framed()
    vg = stripes["VGND"][0]
    blk = _sub(ly, "blk", [("met4", _box(0, 0, 2, 10)), ("met4", _box(5, 0, 7, 10)), ("met4", _box(10, 0, 12, 10))],
               [("met4.label", "VSS", _pt(1, 5)), ("met4.label", "vdd", _pt(6, 5)), ("met4.label", "a", _pt(11, 5))])
    top.insert(kdb.CellInstArray(blk.cell_index(), kdb.Trans(100 * UM, 50 * UM)))
    out = tt.connectivity(ly, top, PROF)
    assert not out["ok"] and out["ground_labels"] == 2 and out["power_labels"] == 2
    assert sorted(out["errors"]) == sorted(["ground label VSS of blk at 101.000,55.000 is not on a VGND stripe's metal net",
                                     "power label vdd of blk at 106.000,55.000 is not on a VDPWR stripe's metal net"])
    # a met4 bus from VSS into VGND that crosses the block's vdd and a
    _put(ly, top, [("met4", _box(101, 58, vg.left / UM + 1, 59))])
    out = tt.connectivity(ly, top, PROF)
    assert sorted(out["errors"]) == ["power label vdd of blk at 106.000,55.000 is not on a VDPWR stripe's metal net",
                             "signal label a of blk at 111.000,55.000 is on the VGND net"]
    # and a short of the stripes
    _put(ly, top, [("met4", _box(150, 100, 160, 101))])
    assert "VGND and VDPWR are one metal net (short)" in tt.connectivity(ly, top, PROF)["errors"]


def test_connectivity_opens_and_shorts_against_the_expected_nets():
    ly, top, r, tpl, stripes = _framed()
    _put(ly, top, [("met3", _box(10, 10, 30, 10.5)), ("met3", _box(40, 10, 60, 10.5)), ("met3", _box(10, 20, 60, 20.5))],
         [("met3.label", "n1", _pt(10.2, 10.2))])
    exp = {"n1": [("met3", _pt(29, 10.2), "x1.a"), ("met3", _pt(41, 10.2), "x2.b")],
           "n2": [("met3", _pt(11, 20.2), "x3.y"), ("met3", _pt(59, 20.2), "x4.a")]}
    out = tt.connectivity(ly, top, PROF, exp)
    assert out["expected"] == 4
    assert out["errors"] == ["x2.b at 41.000,10.200 does not reach n1 in metal"]
    _put(ly, top, [("met3", _box(30, 10, 40, 10.5))])
    assert tt.connectivity(ly, top, PROF, exp)["ok"]
    _put(ly, top, [("met3", _box(50, 10, 50.5, 20.5))])                  # n1 and n2 joined
    errs = tt.connectivity(ly, top, PROF, exp)["errors"]
    assert errs == ["net n2 is on the top label(s) n1 in metal (short)", "nets n1 and n2 are one metal net (short)"]
    _put(ly, top, texts=[("met3.label", "n2", _pt(11, 20.2))])
    assert "top labels ['n1', 'n2'] are one metal net (short)" in tt.connectivity(ly, top, PROF, exp)["errors"]
    out = tt.connectivity(ly, top, PROF, {"n3": [("met2", _pt(80, 80), "x5.a")]})
    assert "x5.a at 80.000,80.000 is on no metal (it should be on n3)" in out["errors"]


def test_connectivity_takes_a_via3_on_a_mim_plate_as_the_plates_not_the_met3_under_it():
    """sky130's MIM: capm on met3, via3 from the top plate (capm) to met4. A met3 bottom plate labelled b and the met4
    on the via labelled t are two nets; the same via3 without the capm under it joins them."""
    for mim, joined in ((True, False), (False, True)):
        ly, top, r, tpl, stripes = _framed()
        shapes = [("met3", _box(20, 20, 30, 30)), ("via3", _box(24.9, 24.9, 25.1, 25.1)), ("met4", _box(24, 24, 26, 40))]
        if mim:
            shapes.append(("capm", _box(21, 21, 29, 29)))
        _put(ly, top, shapes, [("met3.label", "b", _pt(20.5, 20.5)), ("met4.label", "t", _pt(25, 39))])
        errs = tt.connectivity(ly, top, PROF)["errors"]
        assert (errs == ["top labels ['b', 't'] are one metal net (short)"]) is joined, errs
        assert (errs == []) is not joined


def test_connectivity_ties_by_design_standard_cells_and_the_target_check():
    """A sub-cell input tied to VGND (VREFN of a CDAC), a standard cell's input tied off inside a macro, outputs tied
    to VGND in metal: the standard cell is never an error; the other two are errors of tt_connectivity unless tied,
    and only warnings of the target's tt_metal."""
    ly, top, r, tpl, stripes = _framed()
    vg = stripes["VGND"][0]
    cdac = _sub(ly, "cdac", [("met4", _box(0, 0, 2, 10))], [("met4.label", "VREFN", _pt(1, 5))])
    std = _sub(ly, "sky130_fd_sc_hd__dlygate4sd3_1", [("met4", _box(0, 0, 2, 10))], [("met4.label", "A", _pt(1, 5))])
    mac = _sub(ly, "mac", [], [])
    mac.insert(kdb.CellInstArray(std.cell_index(), kdb.Trans(0, 0)))
    i = top.insert(kdb.CellInstArray(cdac.cell_index(), kdb.Trans(100 * UM, 50 * UM)))
    i.set_property("undine_inst", "xc")
    top.insert(kdb.CellInstArray(mac.cell_index(), kdb.Trans(100 * UM, 80 * UM)))
    _put(ly, top, [("met4", _box(101, 58, vg.left / UM + 1, 59)), ("met4", _box(101, 88, vg.left / UM + 1, 89))])
    out = tt.connectivity(ly, top, PROF)
    assert out["errors"] == ["signal label VREFN of cdac at 101.000,55.000 is on the VGND net"], out
    for tied in (["xc.VREFN"], ["cdac.VREFN"], ["VREFN"]):
        assert tt.connectivity(ly, top, PROF, tied=tied)["ok"], tied
    tm = lambda: next(c for c in tapeout.run_checks(ly, "tt_um_t", PDK, "tt-sky130-analog", P) if c["id"] == "tt_metal")
    c = tm()
    assert c["status"] == "warn" and c["detail"].startswith("1 label on a supply or shared net"), c
    # an output tied to VGND in metal: a top label on the VGND net
    _put(ly, top, [("met4", _box(140, 120, vg.left / UM + 1, 121))], [("met4.label", "uo_out[7]", _pt(141, 120.5))])
    out = tt.connectivity(ly, top, PROF, tied=["xc.VREFN"])
    assert out["errors"] == ["top labels ['VGND', 'uo_out[7]'] are one metal net (short)"], out
    assert tt.connectivity(ly, top, PROF, tied=["xc.VREFN", "uo_out[7]"])["ok"]
    c = tm()
    assert c["status"] == "warn" and c["detail"].startswith("2 labels"), c
    # what is always wrong still fails the target: a supply label off its stripe
    blk = _sub(ly, "blk", [("met4", _box(0, 0, 2, 10))], [("met4.label", "VSS", _pt(1, 5))])
    top.insert(kdb.CellInstArray(blk.cell_index(), kdb.Trans(20 * UM, 50 * UM)))
    c = tm()
    assert c["status"] == "fail" and c["detail"].startswith("1 problem: ground label VSS of blk"), c


def test_the_http_api_serves_both_checks_of_a_tile(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from undine.server.api import Server, create_app
    from undine.store.project import Project
    ly, top, r, tpl, stripes = _framed()
    blk = _sub(ly, "blk", [("met4", _box(0, 0, 2, 10)), ("prBoundary", _box(0, 0, 10, 10))],
               [("met4.label", "VSS", _pt(1, 5))])
    top.insert(kdb.CellInstArray(blk.cell_index(), kdb.Trans(100 * UM, 50 * UM)))
    ly.write(str(tmp_path / "t.gds"))
    srv = Server(tmp_path / "projects", {}, [])
    srv.store.create("p").create_library("l")
    srv.db("p", "l").import_oas(tmp_path / "t.gds")
    c = TestClient(create_app(srv, None))
    url = "/api/p/p/l/l/tapeout/tt_um_t/"
    assert c.post(url + "connectivity", json={}).status_code == 400                # no sky130 PDK
    monkeypatch.setattr(Project, "pdk", property(lambda self: PDK))
    fp = c.post(url + "floorplan", json={"min_gap": 3}).json()
    assert fp["ok"] and fp["placement"] == {"blk@100,50": [100.0, 50.0, 110.0, 60.0]} and fp["min_gap_um"] == 3, fp
    fp = c.post(url + "floorplan", json={"blocks": [{"name": "a", "w": 10, "h": 10, "x": 150, "y": 50}]}).json()
    assert fp["errors"] == ["a overlaps the VGND stripe", "a overlaps the VDPWR stripe"], fp
    cn = c.post(url + "connectivity", json={}).json()
    assert not cn["ok"] and cn["errors"] == ["ground label VSS of blk at 101.000,55.000 is not on a VGND stripe's metal "
                                             "net"] and cn["schematic"] is False, cn
    assert c.post(url + "connectivity", json={"ground": []}).status_code == 200
    assert c.post("/api/p/p/l/l/tapeout/none/connectivity", json={}).status_code == 404


def test_the_tools_refuse_a_busy_cell_an_odd_boundary_unlabelled_straps_and_used_pins():
    """Through the tools (a sky130 profile without its files is enough: nothing here needs a standard cell)."""
    import test_layout_drawing as D
    root, srv, ctx = D._server(PDK)
    try:
        lib = "l"
        on = lambda cell: (lambda tool, **a: D._call(ctx, tool, lib=lib, cell=cell, **a))      # noqa: E731
        ref = lambda tool, cell, **a: D._refused(ctx, tool, lib=lib, cell=cell, **a)          # noqa: E731
        # a macro whose supply straps are met4 pin shapes without labels
        gds = kdb.Layout()
        gds.dbu = 0.001
        m = gds.create_cell("mac")
        for x in (2, 8):
            m.shapes(gds.layer(*PROF.layers["met4"])).insert(_box(x, 0, x + 1.6, 20))
            m.shapes(gds.layer(*PROF.layers["met4.pin"])).insert(_box(x, 0, x + 1.6, 20))
        m.shapes(gds.layer(*PROF.layers["prBoundary"])).insert(_box(0, 0, 12, 20))
        # a cell with a met4 box where the stripes go, one with a prBoundary of no TT size
        gds.create_cell("tt_um_b").shapes(gds.layer(*PROF.layers["met4"])).insert(_box(150, 100, 160, 101))
        gds.create_cell("tt_um_c").shapes(gds.layer(*PROF.layers["prBoundary"])).insert(_box(0, 0, 50, 50))
        gds.write(str(root / "mac.gds"))
        D._call(ctx, "import_layout", lib=lib, path=str(root / "mac.gds"))
        t = on("tt_um_t")
        t("tt_frame")
        t("place_cell", child="mac", x=100, y=100, name="xm")
        assert "2 met4 pin shape(s) without a label" in ref("tt_power", "tt_um_t", instance="xm")
        t("tt_connect_pin", pin="uo_out[0]", to=[60, 150], to_layer="met3")
        assert "uo_out[0] has a label already" in ref("tt_tie_row", "tt_um_t", pins=["uo_out[0]", "uo_out[1]"])
        assert t("tt_floorplan", min_gap=0, max_utilisation=0)["min_gap_um"] == 0
        # the frame over something drawn already, and a prBoundary of no TT size
        assert "the frame not drawn" in ref("tt_frame", "tt_um_b")
        assert "is not a 1x2 or 2x2 TT die" in ref("tt_connect_pin", "tt_um_c", pin="ua[0]", to=[10, 30])
    finally:
        shutil.rmtree(root)


# ------------------------------------------------------------------------------------------ a real tile


def _macro_gds(path: Path, sky) -> None:
    """A hardened macro as a place-and-route run leaves it: one row (tap, fill_8, inv_1, fill_8, tap), the rails up a
    via stack each to a vertical met4 strap (VGND, VPWR: met4 and met4.pin, labelled), the inverter's A out of the west
    edge and Y out of the east edge on met3 (met3.pin, labelled), a prBoundary."""
    gds = kdb.Layout()
    gds.read(str(sky.root / "libs.ref/sky130_fd_sc_hd/gds/sky130_fd_sc_hd.gds"))
    ly = kdb.Layout()
    ly.dbu = 0.001
    prof = sky.profile
    r = drawing.Rules(prof, ly.dbu)
    mac = ly.create_cell("dig_inv")
    x = 0
    at = {}
    for name in ("tapvpwrvgnd_1", "fill_8", "inv_1", "fill_8", "tapvpwrvgnd_1"):
        full = tt.SC + name
        c = ly.cell(full)
        if c is None:
            c = ly.create_cell(full)
            c.copy_tree(gds.cell(full))
        mac.insert(kdb.CellInstArray(c.cell_index(), kdb.Trans(x, 0)))
        at.setdefault(name, x)
        x += tt.sites(gds, gds.cell(full)) * 460
    w = x
    L = lambda n: ly.layer(*prof.layers[n])
    put = lambda shapes: [mac.shapes(L(n)).insert(b) for n, b in shapes]
    for net, sx, y in (("VGND", 2300, 0), ("VPWR", 7360, 2720)):
        put(drawing.via_stack(r, sx, y, "met1", "met4")["shapes"])
        strap = kdb.Box(sx - 800, -1500, sx + 800, 4220)
        put([("met4", strap), ("met4.pin", strap)])
        mac.shapes(L("met4.label")).insert(kdb.Text(net, kdb.Trans(sx, 1360)))
    inv = at["inv_1"]
    a, y = (inv + 445, 1190), (inv + 885, 2000)          # A on its li1 pad, Y high on its strip (clear of A)
    put(drawing.via_stack(r, *a, "li1", "met2")["shapes"])
    put(drawing.segments(r, "met2", [(a[0], a[1]), (600, a[1])], 140))
    put(drawing.via_stack(r, 600, a[1], "met2", "met3")["shapes"])
    put(drawing.via_stack(r, *y, "li1", "met3")["shapes"])
    for name, x1, x2, py in (("A", 0, 760, a[1]), ("Y", y[0], w, y[1])):
        b = kdb.Box(x1, py - 150, x2, py + 150)
        put([("met3", b), ("met3.pin", kdb.Box(w - 760 if name == "Y" else 0, py - 150, w if name == "Y" else 760, py + 150))])
        mac.shapes(L("met3.label")).insert(kdb.Text(name, kdb.Trans((x1 + 380) if name == "A" else w - 380, py)))
    mac.shapes(L("prBoundary")).insert(kdb.Box(0, -1500, w, 4220))
    ly.write(str(path))


def _analog_inverter(call):
    """The inverter of test_layout_drawing, routed with route only: ports in, out, vdd, vss (labels on met1 / met2)."""
    call("create_cell", views=["schematic", "layout"])
    call("add_instance", symbol="sky130_fd_pr/nfet_01v8.sym", x=0, y=200, params={"name": "XN", "W": "1", "L": "0.15"})
    call("add_instance", symbol="sky130_fd_pr/pfet_01v8.sym", x=0, y=0, params={"name": "XP", "W": "2", "L": "0.15"})
    for i, (pin, kind) in enumerate((("in", "ipin"), ("out", "opin"), ("vdd", "iopin"), ("vss", "iopin"))):
        call("add_instance", symbol=f"devices/{kind}.sym", x=-200, y=100 * i, params={"lab": pin})
    call("connect_nets", nets={"in": ["XN:G", "XP:G"], "out": ["XN:D", "XP:D"], "vdd": ["XP:S", "XP:B"],
                               "vss": ["XN:S", "XN:B"]}, style="label")
    call("sync_layout")
    call("move_instance", instance="XP", dx=0, dy=4)
    route = lambda a, b, layer, **kw: call("route", layer=layer, **{"from": a, "to": b}, **kw)
    gate = route("XN:G", "XP:G", "met1")
    out = route("XN:D", "XP:D", "met2")
    vss = route("XN:S", [-2, -1], "met2", width=0.3)
    vdd = route("XP:S", [-2, 11], "met2", width=0.3)
    mid = lambda r, i: [(r["points"][i][0] + r["points"][i + 1][0]) / 2, (r["points"][i][1] + r["points"][i + 1][1]) / 2]
    for text, layer, (x, y) in (("in", "met1.label", mid(gate, 1)), ("out", "met2.label", mid(out, 0)),
                                ("vss", "met2.label", vss["points"][-1]), ("vdd", "met2.label", vdd["points"][-1])):
        call("add_label", layer=layer, text=text, x=x, y=y)
    call("sync_symbol")


def test_a_tile_assembled_with_the_tools_passes_the_tt_checks_drc_lvs_and_the_antenna_check():
    """A 1x2 tile built only with tools in a changeset: a hardened macro (its GDS imported, a gate-level schematic) and
    the analog inverter, planned (tt_floorplan) and placed, ui_in[0] into the macro over an antenna hop, its output to
    uo_out[0], ua[0] into the inverter with an antenna diode, the inverter's output to ua[1], the macro's straps and the
    inverter's supplies to the stripes, the unused outputs tied low (the tie cells and diode also in the schematic).
    The metal connectivity check, every TT check, KLayout and Magic DRC, Magic's antenna check and both LVS pass."""
    import test_layout_drawing as D
    from undine import tools
    from undine.pdks import pcell
    if not (D.SKY is not None and pcell.available(D.SKY) and tools.find("klayout") and tools.find("magic")
            and tools.find("netgen")):
        pytest.skip("sky130A with its PCell environment, KLayout, Magic or Netgen is not installed")
    root, srv, ctx = D._server()
    try:
        _assemble(root, srv, ctx, D)
    finally:
        shutil.rmtree(root)


def _assemble(root, srv, ctx, D):
    sky, lib, top = D.SKY, "l", "tt_um_x"
    on = lambda cell: (lambda tool, **a: D._call(ctx, tool, lib=lib, cell=cell, **a))       # noqa: E731
    # the hardened macro: its GDS imported, its gate-level schematic and symbol drawn
    _macro_gds(root / "dig_inv.gds", sky)
    mac = on("dig_inv")
    mac("create_cell", views=["schematic"])
    D._call(ctx, "import_layout", lib=lib, path=str(root / "dig_inv.gds"))
    sup = {"VPWR": "VPWR", "VPB": "VPWR", "VGND": "VGND", "VNB": "VGND"}
    mac("add_instance", symbol="sky130_stdcells/inv_1.sym", x=0, y=0, params={"name": "x1", **sup})
    for i, (pin, kind) in enumerate((("A", "ipin"), ("Y", "opin"), ("VPWR", "iopin"), ("VGND", "iopin"))):
        mac("add_instance", symbol=f"devices/{kind}.sym", x=-300, y=100 * i, params={"lab": pin})
    mac("connect_nets", nets={"A": ["x1:A"], "Y": ["x1:Y"]}, style="label")
    mac("sync_symbol")
    _analog_inverter(on("ainv"))
    # the tile's schematic: the two cells and the ports they use
    t = on(top)
    t("create_cell", views=["schematic"])
    for i, (pin, kind) in enumerate((("ui_in[0]", "ipin"), ("uo_out[0]", "opin"), ("ua[0]", "iopin"), ("ua[1]", "iopin"),
                                     ("VDPWR", "iopin"), ("VGND", "iopin"))):
        t("add_instance", symbol=f"devices/{kind}.sym", x=-400, y=100 * i, params={"lab": pin})
    t("add_instance", symbol=f"{lib}/dig_inv/dig_inv.sym", x=0, y=0, params={"name": "xdig"})
    t("add_instance", symbol=f"{lib}/ainv/ainv.sym", x=0, y=400, params={"name": "xinv"})
    t("connect_nets", nets={"ui_in[0]": ["xdig:A"], "uo_out[0]": ["xdig:Y"], "VDPWR": ["xdig:VPWR", "xinv:vdd"],
                            "VGND": ["xdig:VGND", "xinv:vss"], "ua[0]": ["xinv:in"], "ua[1]": ["xinv:out"]}, style="label")
    # the frame, then the plan: the macro as placed unmirrored has A on its west edge, away from ui_in[0]
    fr = t("tt_frame")
    assert fr["die_um"] == [161.0, 225.76] and fr["stripes"]["VGND"] == [[154.0, 5.0, 156.0, 220.76]], fr
    links = [["ui_in[0]", "xdig.A"], ["uo_out[0]", "xdig.Y"]]
    plan = t("tt_floorplan", blocks=[{"name": "xdig", "cell": "dig_inv", "x": 110.34, "y": 150}], links=links)
    assert not plan["ok"] and "xdig.A is on xdig's W edge, facing away from ui_in[0]" in plan["errors"][0], plan
    plan = t("tt_floorplan", blocks=[{"name": "xdig", "cell": "dig_inv", "x": 120, "y": 150, "rot": 180, "mirror": True}],
             links=links)
    assert plan["ok"] and plan["placement"]["xdig"] == [110.34, 148.5, 120.0, 154.22], plan
    assert {s["pin"]: s["edge"] for s in plan["pin_sides"]} == {"xdig.A": "E", "xdig.Y": "W"}
    t("place_cell", child="dig_inv", x=120, y=150, rot=180, mirror=True, name="xdig")
    t("place_cell", child="ainv", x=140, y=15, name="xinv")
    placed = t("tt_floorplan")                          # as placed, with the schematic's nets as the links
    assert placed["links_from"] == "the schematic's nets" and placed["links"] == 4, placed
    assert placed["errors"] == ["xinv.out is on xinv's E edge, facing away from ua[1]: turn or mirror the block, or "
                                "route round it"], placed          # true, and routed round below
    # the pins
    p = t("tt_connect_pin", pin="ui_in[0]", to={"instance": "xdig", "pin": "A"}, hop=190)
    assert p["at_um"] == [119.62, 151.19] and p["labelled"] and p["drawn"]["met2"] >= 1, p
    t("tt_connect_pin", pin="uo_out[0]", to={"instance": "xdig", "pin": "Y"})
    t("tt_power", instance="xdig")
    t("tt_connect_pin", pin="ua[0]", to={"instance": "xinv", "pin": "in"})
    t("tt_connect_pin", pin="ua[1]", to={"instance": "xinv", "pin": "out"})
    t("tt_power", at=[138, 26], net="VDPWR", layer="met2")         # the inverter's vdd / vss label points
    t("tt_power", at=[138, 14], net="VGND", layer="met2")
    dio = t("tt_antenna_diode", at=[142, 5], net="ua[0]")
    assert dio["schematic"]["instances"] == ["x_dio_ua0"] and dio["diode_um"] == [142.92, 6.36], dio
    # a run on met3 along the inverter's vdd strap, 0.1 um from it: refused, nothing drawn
    err = D._refused(ctx, "tt_connect_pin", lib=lib, cell=top, pin="ua[2]", to=[150, 26.5], to_layer="met3")
    assert "the route from ua[2] to 150.0,26.5 not drawn: comes closer than 0.3 um to a met3 shape at [137.635, 25.75" \
        in err, err
    t("tt_connect_pin", pin="ua[0]", to=dio["diode_um"], to_layer="met2", layer="met2", run_y=11)
    dry = t("tt_tie_row", dry_run=True)
    assert dry["dry_run"] and len(dry["tied"]) == 23 and "uo_out[0]" not in dry["tied"], dry
    tie = t("tt_tie_row")
    assert tie["row_um"] == [29.765, 214.0, 93.245, 216.72] and len(tie["schematic"]["instances"]) == 23, tie
    assert "uo_out[1]" in tie["schematic"]["ports_added"]
    conn = t("tt_connectivity")
    assert conn["ok"] and conn["schematic"] and conn["expected"] == 4, conn
    # the checks
    srv.db(ctx.work, lib).save()
    params = {"top_module": top, "tiles": "1x2", "analog_pins": "2", "ua": "inverter input, inverter output"}
    checks = {c["id"]: c for c in tapeout.run_checks(srv.db(ctx.work, lib).layout, top, sky, "tt-sky130-analog", params)}
    assert all(c["status"] == "pass" for k, c in checks.items() if k.startswith("tt_") and k != "tt_verilog"), checks
    assert checks["tt_metal"]["detail"].endswith("29 top nets")
    jobs = {}
    for name, run in srv.suite(ctx.work, lib, top, "tt-sky130-analog"):
        assert not isinstance(run, Exception), (name, run)
        jobs[name] = run.launch()
    assert {"KLayout sky130A_mr.drc", "Magic DRC", "Magic antenna", "KLayout LVS", "Magic + Netgen LVS"} <= set(jobs)
    for name, job in jobs.items():
        s = D._wait(job)
        if "LVS" in name:
            assert s["match"], (name, s)
        else:
            assert s["total"] == 0, (name, s)
