"""A schematic of standard cells as a gate-level netlist (gatelevel.py), the LibreLane flow built from it (source
schematic), flow configurations proposed in a changeset (write_flow, FlowEditor), the KLayout LVS reading of standard
cells (stdcells.py), and Verilator with the PDK's cell models (lint_rtl / run_rtl_sim of a gate-level netlist)."""
import dataclasses
import json
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import klayout.db as kdb  # noqa: E402
import pytest  # noqa: E402

from undine import tools  # noqa: E402
from undine.agents import agent_tools as T  # noqa: E402
from undine.checks import stdcells  # noqa: E402
from undine.design import gatelevel, librelane  # noqa: E402
from undine.pdks.pdk import default_pdk_roots, discover  # noqa: E402
from undine.store.changeset import Changesets  # noqa: E402

SKY = next((p for p in discover(default_pdk_roots()).values() if p.name == "sky130A" and
            (p.root / "libs.ref/sky130_fd_sc_hd/spice/sky130_fd_sc_hd.spice").is_file()), None)
needs_sky = pytest.mark.skipif(SKY is None, reason="sky130A with its standard cells is not installed")


def _f(lib, name):
    """A cell's file in its cell folder (libs/<lib>/<cell>/<cell>.sv), the folder made."""
    from undine.store import cellpath
    cell, suffix = name.split(".", 1)
    cellpath.ensure_dir(lib, cell)
    return cellpath.cell_file(lib, cell, "." + suffix)


def _sky_with(**rules):
    """sky130A with its profile's stdcell_lvs fields replaced by `rules`."""
    prof = dataclasses.replace(SKY.profile, stdcell_lvs=dataclasses.replace(SKY.profile.stdcell_lvs, **rules))

    class Sky(type(SKY)):
        profile = property(lambda self: prof)
    return Sky(**{f.name: getattr(SKY, f.name) for f in dataclasses.fields(SKY)})


def _call(ctx, tool, **a):
    res, err = T.call(ctx, tool, {"reason": "x", **a})
    assert not err, res
    return json.loads(res)


def _logic():
    """A project on sky130A with lib l / cell blk drawn from standard cells: a tie cell's HI into a NAND, an inverter,
    a flop; ports a, clk (in), q (out), vdd / vss (the cells' supply parameters)."""
    from undine.server.api import Server
    root = Path(tempfile.mkdtemp())
    srv = Server(root, {SKY.id: SKY}, [root])
    srv.store.create("p", SKY.id).create_library("l")
    ctx = T.ToolCtx(srv, "p", actor="agent:t")
    assert not T.call(ctx, "open_changeset", {"title": "logic", "reason": "r"})[1]
    _call(ctx, "create_cell", lib="l", cell="blk", views=["schematic"])
    ed = srv.editor(ctx.work, "l", "blk", "schematic")
    if ed.resolver.load("sky130_stdcells/conb_1.sym", ed.path.parent) is None:
        shutil.rmtree(root)
        pytest.skip("Xschem's sky130 symbols are not installed")
    sup = {"VPWR": "vdd", "VPB": "vdd", "VGND": "vss", "VNB": "vss"}
    for i, (sym, name) in enumerate([("conb_1", "xt"), ("inv_1", "x1"), ("nand2_1", "x2"), ("dfxtp_1", "x3")]):
        _call(ctx, "add_instance", lib="l", cell="blk", symbol=f"sky130_stdcells/{sym}.sym", x=300 * i, y=0,
              params={"name": name, **sup})
    for i, (sym, lab) in enumerate([("ipin", "a"), ("ipin", "clk"), ("opin", "q"), ("iopin", "vdd"), ("iopin", "vss")]):
        _call(ctx, "add_instance", lib="l", cell="blk", symbol=f"devices/{sym}.sym", x=-300, y=100 * i,
              params={"name": f"p{i}", "lab": lab})
    for net, pins in {"a": ["x1:A"], "n1": ["x1:Y", "x2:A"], "hi": ["xt:HI", "x2:B"], "y": ["x2:Y", "x3:D"],
                      "clk": ["x3:CLK"], "q": ["x3:Q"]}.items():
        _call(ctx, "connect_pins", lib="l", cell="blk", net=net, pins=pins, style="label")
    return root, srv, ctx


@needs_sky
def test_a_schematic_of_standard_cells_as_gate_level_verilog():
    root, srv, ctx = _logic()
    out = _call(ctx, "export_verilog", lib="l", cell="blk")
    text = out["text"]
    assert out["instances"] == 4 and out["power_ports"] == ["vdd", "vss"] and out["warnings"] == []
    assert out["ports"] == [["a", "input"], ["clk", "input"], ["q", "output"]]
    assert "`ifdef USE_POWER_PINS\n    inout vdd,\n    inout vss,\n`endif\n    input a," in text
    assert "    wire hi;" in text and "    wire n1;" in text and "    wire y;" in text
    assert "sky130_fd_sc_hd__conb_1 xt (\n`ifdef USE_POWER_PINS\n        .VGND(vss), .VNB(vss), .VPB(vdd), .VPWR(vdd),\n" \
           "`endif\n        .HI(hi), .LO());" in text                       # an output nothing reads: left open
    assert ".A(n1), .B(hi), .Y(y));" in text.replace("\n", " ").replace("  ", " ") or ".A(n1)" in text
    # an input straight on a supply: written as a constant, with a warning (a tie cell gives it its own driver)
    _call(ctx, "connect_pins", lib="l", cell="blk", net="vdd", pins=["x2:B"], style="label", move=True)
    out = _call(ctx, "export_verilog", lib="l", cell="blk")
    assert ".B(1'b1)" in out["text"] and any("x2.B is on the supply vdd" in w for w in out["warnings"])
    # anything but a standard cell is refused
    _call(ctx, "add_instance", lib="l", cell="blk", symbol="sky130_fd_pr/res_generic_po.sym", x=0, y=400,
          params={"name": "R1"})
    res, err = T.call(ctx, "export_verilog", {"lib": "l", "cell": "blk"})
    assert err and "R1" in res and "is not a standard cell" in res
    shutil.rmtree(root)


def test_what_a_run_did_to_the_drawn_netlist():
    drawn = gatelevel.instances("module m (input a);\n  sky130_fd_sc_hd__inv_1 x1 (.A(a), .Y(b));\n"
                                "  sky130_fd_sc_hd__conb_1 \\xt[0]  (.HI(h), .LO());\nendmodule\n")
    assert drawn == {"x1": "sky130_fd_sc_hd__inv_1", "xt[0]": "sky130_fd_sc_hd__conb_1"}
    built = {**drawn, "TAP_1": "sky130_fd_sc_hd__tapvpwrvgnd_1", "FILLER_0_1": "sky130_fd_sc_hd__decap_3",
             "ANTENNA_1": "sky130_fd_sc_hd__diode_2"}
    same = gatelevel.compare(drawn, built)
    assert same["kept"] and same["physical"] == {"sky130_fd_sc_hd__decap_3": 1, "sky130_fd_sc_hd__diode_2": 1,
                                                 "sky130_fd_sc_hd__tapvpwrvgnd_1": 1}
    changed = gatelevel.compare(drawn, {"x1": "sky130_fd_sc_hd__inv_2", "rebuffer1": "sky130_fd_sc_hd__buf_1"})
    assert not changed["kept"] and changed["added"] == ["rebuffer1 (sky130_fd_sc_hd__buf_1)"]
    assert changed["removed"] == ["xt[0] (sky130_fd_sc_hd__conb_1)"]
    assert changed["changed"] == ["x1: sky130_fd_sc_hd__inv_1 -> sky130_fd_sc_hd__inv_2"]


@needs_sky
def test_a_flow_from_the_schematic_keeps_the_netlist_as_drawn():
    root, srv, ctx = _logic()
    prj = srv.project(ctx.work)
    lib = prj.library("l").path
    flow = librelane.normalize_flow({"top": {"lib": "l", "cell": "blk"}, "source": "schematic",
                                     "clock": {"port": "clk", "period_ns": 10}, "floorplan": {"die_area_um": [0, 0, 40, 40]},
                                     "variables": {"RUN_CTS": True}})
    assert flow["source"] == "schematic"
    with pytest.raises(ValueError, match="source is rtl"):
        librelane.normalize_flow({"source": "netlist"})
    ed = srv.intent_editor(ctx.work, "l", "blk")
    gate = librelane.gate_netlist(prj, flow, ed.model())
    missing = [m["message"] for m in librelane.requirements(flow, lib, ed.model(), prj.path, gate)]
    assert missing == [f"the side of port {p} (or auto to let LibreLane place it)" for p in ("a", "clk", "q")]
    # (vdd / vss are the PDN's: no side needed)
    for port, side in (("a", "W"), ("clk", "W"), ("q", "E"), ("vdd", "N"), ("vss", "S")):
        ed.set_port(port, {"side": side})
    assert librelane.requirements(flow, lib, ed.model(), prj.path, gate) == []
    d = librelane.derive(flow, lib, ed.model(), "sky130A", prj.path, gate)
    cfg = d["config"]
    assert cfg["VERILOG_FILES"] == ["dir::src/blk.v"] and d["generated"]["blk.v"] == gate["text"]
    assert cfg["SYNTH_ELABORATE_ONLY"] is True and cfg["RSZ_DONT_TOUCH_RX"] == ".*" and cfg["DIODE_ON_PORTS"] == "none"
    assert cfg["RUN_CTS"] is True                                    # a flow variable overrides the derived setting
    assert "vdd" not in d["pin_order"] and "#W\na(" in d["pin_order"]   # the supplies are the PDN's pins
    by = {x["variable"]: x["derived_from"] for x in d["derived"] if x["variable"] == "RUN_POST_GRT_RESIZER_TIMING"}
    assert by == {"RUN_POST_GRT_RESIZER_TIMING": ["flow.source"]}
    # a schematic that is not all standard cells: what the run misses says so
    with pytest.raises(ValueError, match="source rtl"):
        librelane.normalize_flow({"source": "schematic", "caravel": {"role": "wrapper"}})
    bad = librelane.requirements(flow, lib, ed.model(), prj.path, {"error": "R1 (x.sym) is not a standard cell of the PDK"})
    assert bad == [{"entry": "flow.source", "message": "R1 (x.sym) is not a standard cell of the PDK"}]
    shutil.rmtree(root)


def test_a_flow_proposed_in_a_changeset():
    import test_changeset as tc
    root, srv, cs = tc.setup()
    lib = srv.project("p").library("l").path
    _f(lib, "counter.sv").write_text("module counter (input clk, output q);\nendmodule\n")
    ctx = T.ToolCtx(srv, "p", actor="agent:t")
    assert not T.call(ctx, "open_changeset", {"title": "flow", "reason": "r"})[1]
    config = {"top": {"lib": "l", "cell": "counter"}, "clock": {"port": "clk", "period_ns": 20},
              "floorplan": {"core_util": 40}}
    checked = _call(ctx, "check_flow", config=config)                 # inline: no flow saved yet
    assert checked["missing"] == [f"the side of port {p} (or auto to let LibreLane place it)" for p in ("clk", "q")]
    res, err = T.call(ctx, "check_flow", {})
    assert err and "give flow" in res
    out = _call(ctx, "write_flow", flow="counter", config=config, reason="harden the counter")
    assert out["changed"] and out["file"] == "flows/counter.yaml" and out["missing"] == checked["missing"]
    work = srv.project(ctx.work).path
    assert (work / "flows" / "counter.yaml").is_file() and not (srv.project("p").path / "flows").exists()
    assert [f["name"] for f in _call(ctx, "list_flows")["flows"]] == ["counter"]
    ops = [o for lc in cs.get("p", ctx.changeset)["changes"] for o in lc["ops"]]
    assert [(o["op"], o["view"], o["cell"]) for o in ops] == [("write_flow", "flow", "counter")]
    assert ops[0]["effects"][0]["file"] == "flows/counter.yaml" and ops[0]["effects"][0]["changes"]["text"][0] == ""
    # undo / redo through the server's editor, as the review does
    ed = srv.editor(ctx.work, "l", "counter", "flow")
    assert ed.undo() and not (work / "flows" / "counter.yaml").exists()
    assert ed.redo() and "core_util: 40.0" in (work / "flows" / "counter.yaml").read_text()
    out = _call(ctx, "write_flow", flow="counter", config={**config, "floorplan": {"core_util": 30}})
    assert out["changed"] and not _call(ctx, "write_flow", flow="counter", config={**config, "floorplan": {"core_util": 30}})["changed"]
    res, err = T.call(ctx, "write_flow", {"flow": "x", "config": {"top": {"lib": "l", "cell": "counter"}, "target": "make"},
                                          "reason": "x"})
    assert err and "target is librelane" in res
    # a restore to the start takes the file away; the flow comes back with a redo-free write, then the apply
    cs.restore("p", ctx.changeset, 0, "user")
    assert not (work / "flows" / "counter.yaml").exists()
    _call(ctx, "write_flow", flow="counter", config=config)
    cs.apply("p", ctx.changeset, "user")
    assert librelane.load_flow(srv.project("p").path, "counter")["floorplan"] == {"core_util": 40.0}
    shutil.rmtree(root)


@needs_sky
def test_standard_cells_in_the_lvs_reference_and_layout():
    ref = ("* top\n.subckt blk a y vdd vss\n"
           "xt vss vss vdd vdd hi net1 sky130_fd_sc_hd__conb_1\n"
           "x1 a vss vss vdd vdd n1 sky130_fd_sc_hd__inv_1\n"
           "x2 n1 hi vss vss vdd vdd y sky130_fd_sc_hd__nand2_1\n"
           "x3 clk hi vss vss vdd vdd n2 sky130_fd_sc_hd__dfxtp_1\n.ends\n")
    text, info = stdcells.reference(ref, SKY)
    # the tie cell's poly resistors are compared as resistors (the layout's copy marks them): HI / LO stay nets
    assert info["ties"] == [] and info["joined"] == {}
    assert info["cells"] == ["sky130_fd_sc_hd__conb_1", "sky130_fd_sc_hd__dfxtp_1", "sky130_fd_sc_hd__inv_1",
                             "sky130_fd_sc_hd__nand2_1"]
    assert "xt vss vss vdd vdd hi net1 sky130_fd_sc_hd__conb_1" in text
    assert "x2 n1 hi vss vss vdd vdd y sky130_fd_sc_hd__nand2_1" in text
    conb = text[text.index(".subckt sky130_fd_sc_hd__conb_1"):].split(".ends")[0].splitlines()
    assert conb[0] == ".subckt sky130_fd_sc_hd__conb_1 VGND VNB VPB VPWR HI LO"
    assert sorted(conb[1:]) == ["R0 VGND LO sky130_fd_pr__res_generic_po W=0.48 L=0.045",
                                "R1 HI VPWR sky130_fd_pr__res_generic_po W=0.48 L=0.045"], conb
    inv = text[text.index(".subckt sky130_fd_sc_hd__inv_1"):]
    assert inv.splitlines()[1].startswith("M") and "W=" in inv and "w=" not in inv.split(".ends")[0]
    dff = text[text.index(".subckt sky130_fd_sc_hd__dfxtp_1"):].split(".ends")[0]
    assert "special_nfet" not in dff and "sky130_fd_pr__nfet_01v8 W=0.36 L=0.15" in dff
    assert stdcells.reference(".subckt t a\nR1 a 0 1k\n.ends\n", SKY) == (".subckt t a\nR1 a 0 1k\n.ends\n", {})
    # the layout: the pwell labels out of the standard cells, the devices out of the decap (its wells and rails stay)
    gds = kdb.Layout()
    gds.read(str(SKY.root / "libs.ref/sky130_fd_sc_hd/gds/sky130_fd_sc_hd.gds"))
    ly = kdb.Layout()
    ly.dbu = gds.dbu
    top = ly.create_cell("blk")
    for i, name in enumerate(["sky130_fd_sc_hd__dfxtp_1", "sky130_fd_sc_hd__decap_3", "sky130_fd_sc_hd__conb_1"]):
        c = ly.create_cell(name)
        c.copy_tree(gds.cell(name))
        top.insert(kdb.CellInstArray(c.cell_index(), kdb.Trans(i * 10000, 0)))
    mine = ly.create_cell("myres")                     # a user cell with poly.short gets no resistor marker
    mine.shapes(ly.layer(66, 15)).insert(kdb.Box(0, 0, 480, 45))
    top.insert(kdb.CellInstArray(mine.cell_index(), kdb.Trans(40000, 0)))
    out = stdcells.layout_for_lvs(ly, "blk", SKY)
    short, res = out.find_layer(66, 15), out.find_layer(66, 13)
    region = lambda c, li: kdb.Region(c.shapes(li)) if li is not None else kdb.Region()   # noqa: E731
    marked = region(out.cell("sky130_fd_sc_hd__conb_1"), res)
    assert marked.count() == 2 and (marked ^ region(out.cell("sky130_fd_sc_hd__conb_1"), short)).is_empty()
    assert region(ly.cell("sky130_fd_sc_hd__conb_1"), ly.find_layer(66, 13)).is_empty()   # the layout is untouched
    assert region(out.cell("myres"), res).is_empty() and not region(out.cell("myres"), short).is_empty()
    pw, diff, nwell = (out.find_layer(64, 59), out.find_layer(65, 20), out.find_layer(64, 20))
    texts = lambda c, li: [s.text_string for s in c.shapes(li).each() if s.is_text()]      # noqa: E731
    assert texts(out.cell("sky130_fd_sc_hd__dfxtp_1"), pw) == [] and texts(ly.cell("sky130_fd_sc_hd__dfxtp_1"), pw)
    assert not out.cell("sky130_fd_sc_hd__dfxtp_1").shapes(diff).is_empty()           # a logic cell keeps its devices
    assert out.cell("sky130_fd_sc_hd__decap_3").shapes(diff).is_empty()
    assert not out.cell("sky130_fd_sc_hd__decap_3").shapes(nwell).is_empty()
    assert not ly.cell("sky130_fd_sc_hd__decap_3").shapes(diff).is_empty()            # the layout itself is untouched
    plain = kdb.Layout()
    plain.create_cell("x")
    assert stdcells.layout_for_lvs(plain, "x", SKY) is None


@needs_sky
@pytest.mark.skipif(not tools.find("verilator"), reason="Verilator is not installed")
def test_verilator_reads_a_gate_level_netlist_with_the_cell_models():
    root, srv, ctx = _logic()
    # a decap drawn on purpose: supply pins alone, written with no comma after them
    _call(ctx, "add_instance", lib="l", cell="blk", symbol="sky130_stdcells/decap_4.sym", x=1500, y=0,
          params={"name": "xc", "VPWR": "vdd", "VPB": "vdd", "VGND": "vss", "VNB": "vss"})
    text = _call(ctx, "export_verilog", lib="l", cell="blk")["text"]
    assert "sky130_fd_sc_hd__decap_4 xc (\n`ifdef USE_POWER_PINS\n        .VGND(vss), .VNB(vss), .VPB(vdd), .VPWR(vdd)\n" \
           "`endif\n        );" in text, text
    out = _call(ctx, "lint_rtl", lib="l", cell="blk")            # no RTL: its schematic's netlist
    assert out["ok"], out
    assert out["gate_level"]["from_schematic"] == ["blk"] and "FUNCTIONAL" in out["gate_level"]["defines"]
    assert out["files"][:1] == ["blk.v"] and "sky130_fd_sc_hd.v" in out["files"]
    assert not [m for m in out["messages"] if m["file"] in ("primitives.v", "sky130_fd_sc_hd.v")]
    # a testbench in RTL around it: q follows NAND(NOT a, 1) = a, clocked
    tb = """`timescale 1ns/1ps
module tb_blk;
  reg a = 0, clk = 0;
  wire q;
  blk dut (.a(a), .clk(clk), .q(q));
  always #5 clk = ~clk;
  initial begin
    a = 1; #12; if (q !== 1'b1) $error("q is %b, not 1", q);
    a = 0; #10; if (q !== 1'b0) $error("q is %b, not 0", q);
    $display("checked"); $finish;
  end
endmodule
"""
    _call(ctx, "write_rtl", lib="l", cell="tb_blk", text=tb)
    out = _call(ctx, "run_rtl_sim", lib="l", cell="tb_blk")
    job = srv.jobs.get(srv.project(ctx.work).path, out["job"])
    t0 = time.time()
    while job.status()["state"] in ("queued", "running") and time.time() - t0 < 300:
        time.sleep(1)
    st = job.status()
    assert st["state"] == "done", (st.get("error"), job.log(400)[:3000])
    assert "checked" in st["summary"]["printed"] and st["from_schematic"] == ["blk"]
    assert (job.path / "src" / "blk.v").is_file()
    shutil.rmtree(root)


@needs_sky
def test_a_flow_from_the_schematic_takes_its_supplies_and_refuses_what_it_cannot_build():
    root, srv, ctx = _logic()
    prj = srv.project(ctx.work)
    lib = prj.library("l").path
    ed = srv.intent_editor(ctx.work, "l", "blk")
    for port, side in (("a", "W"), ("clk", "W"), ("q", "E"), ("vdd", "N")):
        ed.set_port(port, {"side": side})
    assert ed.model()["supplies"] == {}                  # the intent names no supply: the cells' VPWR / VGND do
    flow = librelane.normalize_flow({"top": {"lib": "l", "cell": "blk"}, "source": "schematic",
                                     "clock": {"port": "clk", "period_ns": 10}, "floorplan": {"core_util": 30}})
    gate = librelane.gate_netlist(prj, flow, ed.model())
    assert gate["supplies"] == {"vdd": "supply", "vss": "ground"} and gate["tie_cell"].startswith("sky130_fd_sc_hd__conb_1")
    assert librelane.requirements(flow, lib, ed.model(), prj.path, gate) == []
    d = librelane.derive(flow, lib, ed.model(), "sky130A", prj.path, gate)
    assert d["config"]["VDD_NETS"] == ["vdd"] and d["config"]["GND_NETS"] == ["vss"]
    by = {x["variable"]: x["derived_from"] for x in d["derived"]}
    assert by["VDD_NETS"] == ["flow.source", "schematic.vdd"] and by["GND_NETS"] == ["flow.source", "schematic.vss"]
    # the side the intent gives a supply port is not used (the PDN makes its pins): said, not dropped silently
    assert "vdd" not in d["pin_order"]
    assert [(i["entry"], i["value"]) for i in d["ignored"]] == [("ports.vdd.side", "N")]
    checked = _call(ctx, "check_flow", config=flow)
    assert checked["ignored"] == [d["ignored"][0]["message"]] and "PDN" in checked["ignored"][0]
    # an input on a supply, an input nothing drives, a supply that is no port: refused before a run
    _call(ctx, "connect_pins", lib="l", cell="blk", net="vdd", pins=["x2:B"], style="label", move=True)
    _call(ctx, "connect_pins", lib="l", cell="blk", net="nd", pins=["x3:D"], style="label", move=True)
    _call(ctx, "set_instance_params", lib="l", cell="blk", instance="x1", params={"VPWR": "vpi"})
    gate = librelane.gate_netlist(prj, flow, ed.model())
    missing = [m["message"] for m in librelane.requirements(flow, lib, ed.model(), prj.path, gate)]
    assert any(m.startswith("x2.B is on the supply vdd: a run from the schematic inserts no tie cell") and
               "sky130_fd_sc_hd__conb_1" in m for m in missing), missing
    assert any(m.startswith("net nd has no driver (only inputs: x3.D)") for m in missing), missing
    assert any(m.startswith("a port for each supply of blk's standard cells (vpi") for m in missing), missing
    assert len(missing) == 3, missing                   # x2.Y, which now drives nothing, is left open: no refusal
    shutil.rmtree(root)


def test_a_flow_written_in_a_batch_that_is_not_kept_leaves_no_file():
    import test_changeset as tc
    root, srv, cs = tc.setup()
    lib = srv.project("p").library("l").path
    _f(lib, "counter.sv").write_text("module counter (input clk, output q);\nendmodule\n")
    ctx = T.ToolCtx(srv, "p", actor="agent:t")
    assert not T.call(ctx, "open_changeset", {"title": "flow", "reason": "r"})[1]
    work = srv.project(ctx.work).path
    config = {"top": {"lib": "l", "cell": "counter"}, "clock": {"port": "clk", "period_ns": 20}}
    out = _call(ctx, "batch", ops=[{"tool": "write_flow", "args": {"flow": "counter", "config": config}}], dry_run=True)
    assert out["dry_run"] and not (work / "flows" / "counter.yaml").exists()
    res, err = T.call(ctx, "batch", {"reason": "x", "ops": [
        {"tool": "write_flow", "args": {"flow": "c2", "config": config}},
        {"tool": "write_flow", "args": {"flow": "c3", "config": {**config, "target": "make"}}}]})
    assert err and "taken back" in res and not (work / "flows" / "c2.yaml").exists()
    assert not [o for lc in cs.get("p", ctx.changeset)["changes"] for o in lc["ops"]]
    # a restore that fails puts the flow back as it was
    _call(ctx, "write_flow", flow="counter", config=config)
    text = (work / "flows" / "counter.yaml").read_text()

    def broken(*a, **k):
        raise RuntimeError("broken on purpose")
    cs._drop_made = broken
    with pytest.raises(Exception, match="nothing was changed"):
        cs.restore("p", ctx.changeset, 0, "user")
    assert (work / "flows" / "counter.yaml").read_text() == text
    shutil.rmtree(root)


def test_what_a_run_did_to_a_netlist_with_drawn_physical_cells_and_its_signoff(tmp_path):
    drawn = {"x1": "sky130_fd_sc_hd__inv_1", "xd": "sky130_fd_sc_hd__diode_2", "xc": "sky130_fd_sc_hd__decap_4"}
    same = gatelevel.compare(drawn, dict(drawn))
    assert same["kept"] and same["removed"] == [] and same["physical"] == {}
    gone = gatelevel.compare(drawn, {"x1": "sky130_fd_sc_hd__inv_1", "FILLER_1": "sky130_fd_sc_hd__decap_4"})
    assert not gone["kept"] and gone["removed"] == ["xc (sky130_fd_sc_hd__decap_4)", "xd (sky130_fd_sc_hd__diode_2)"]
    assert gone["physical"] == {"sky130_fd_sc_hd__decap_4": 1}
    # a finished run from a schematic: the drawn netlist kept, the signoff violations and the generic SDC said
    run = tmp_path / "run"
    (run / "src").mkdir(parents=True)
    (run / "src" / "blk.v").write_text("module blk (input a, output y);\n  sky130_fd_sc_hd__inv_1 x1 (.A(a), .Y(y));\n"
                                       "  sky130_fd_sc_hd__diode_2 xd (.DIODE(a));\nendmodule\n")
    final = run / "runs" / librelane.TAG / "final"
    (final / "nl").mkdir(parents=True)
    (final / "nl" / "blk.nl.v").write_text("module blk (a, y);\n sky130_fd_sc_hd__inv_1 x1 (.A(a), .Y(y));\n"
                                           " sky130_fd_sc_hd__diode_2 xd (.DIODE(a));\n"
                                           " sky130_fd_sc_hd__tapvpwrvgnd_1 TAP_1 ();\nendmodule\n")
    metrics = {"design__max_slew_violation__count": 34, "design__max_fanout_violation__count": 4,
               "design__max_cap_violation__count": 0, "timing__setup__ws": 57.0,
               "design__max_slew_violation__count__corner:nom_ss_100C_1v60": 34,
               "design__max_slew_violation__count__corner:nom_tt_025C_1v80": 0,
               "design__max_fanout_violation__count__corner:nom_tt_025C_1v80": 4}
    (final / "metrics.json").write_text(json.dumps(metrics))
    res = librelane.results(run)
    assert res["key_metrics"]["max slew violations"] == 34 and res["key_metrics"]["max fanout violations"] == 4
    s = librelane.summary(run, {"source": "schematic", "cell": "blk", "sdc": False, "ignored": ["side"]}, res, [])
    assert s["netlist"]["kept"] and s["netlist"]["physical"] == {"sky130_fd_sc_hd__tapvpwrvgnd_1": 1}
    assert s["signoff"] == {"violations": {"max slew": 34, "max fanout": 4},
                            "corners": {"max slew": ["nom_ss_100C_1v60"], "max fanout": ["nom_tt_025C_1v80"]}}
    assert any(h.startswith("the run ends with 34 max slew, 4 max fanout violations: the drawn netlist is kept")
               for h in s["hints"]), s["hints"]
    assert any("generic SDC" in h for h in s["hints"]) and s["ignored"] == ["side"]
    assert "signoff" not in librelane.summary(run, {"source": "rtl"}, {"metrics": {}}, [])


@needs_sky
def test_standard_cells_the_lvs_reference_cannot_take_are_refused_clearly():
    tie = (".subckt blk a y one vdd vss\nxt vss vss vdd vdd one net1 sky130_fd_sc_hd__conb_1\n"
           "x1 a vss vss vdd vdd y sky130_fd_sc_hd__inv_1\n.ends\n")
    # sky130: a port on a tie cell's HI is a net of its own, the resistor to VPWR between it and vdd
    text, info = stdcells.reference(tie, SKY)
    assert "xt vss vss vdd vdd one net1 sky130_fd_sc_hd__conb_1" in text and info["ties"] == []
    assert "R1 HI VPWR sky130_fd_pr__res_generic_po W=0.48 L=0.045" in text
    # a PDK whose layout joins the resistor's ends (short): one net in the layout, two pins in the schematic
    pdk = _sky_with(resistor="$^", short=r"sky130_fd_pr__res_generic_\w+")
    with pytest.raises(ValueError, match="joins the ports one and vdd"):
        stdcells.reference(tie, pdk)
    text, info = stdcells.reference(tie.replace(" one net1 ", " hi9 net1 ").replace("blk a y one", "blk a y"), pdk)
    assert info["ties"] == ["xt"] and info["joined"] == {"hi9": "vdd", "net1": "vss"} and "conb_1" not in text
    # a resistor whose size is no number cannot be compared
    with pytest.raises(ValueError, match="sky130_fd_sc_hd__conb_1: its resistor XR0 .* has no numeric W and L"):
        stdcells._cell("sky130_fd_sc_hd__conb_1", ["VGND", "LO"],
                       ["XR0 VGND LO sky130_fd_pr__res_generic_po w=wr l=45000u"], SKY.profile.stdcell_lvs)
    # physical cells the schematic draws leave the reference, as their devices leave the layout
    text, info = stdcells.reference(".subckt blk a d vdd vss\nx1 a vss vss vdd vdd y sky130_fd_sc_hd__inv_1\n"
                                    "xd d vss vss vdd vdd sky130_fd_sc_hd__diode_2\n"
                                    "xc vss vss vdd vdd sky130_ef_sc_hd__decap_12\n.ends\n", SKY)
    assert info["physical"] == ["xd", "xc"] and "diode" not in text and "decap" not in text
    assert info["cells"] == ["sky130_fd_sc_hd__inv_1"]
    # a cell in a file of its own (sky130_ef_sc_hd__*) is found there; one the PDK has no SPICE of is named
    d, where = stdcells._definition(SKY, "sky130_ef_sc_hd__decap_12", "sky130_fd_sc_hd")
    assert d is not None and where[0].name == "sky130_ef_sc_hd__decap_12.spice"
    with pytest.raises(ValueError, match="no SPICE of the standard cells sky130_fd_sc_hd__nosuch_1"):
        stdcells.reference(".subckt blk a\nx1 a sky130_fd_sc_hd__nosuch_1\n.ends\n", SKY)
    with pytest.raises(ValueError, match="sky130_fd_sc_hd__macro_sparecell: LVS cannot read"):
        stdcells.reference(".subckt blk a b c d e f\nx1 a b c d e f sky130_fd_sc_hd__macro_sparecell\n.ends\n", SKY)


@needs_sky
def test_every_standard_cell_symbol_netlists_one_node_per_pin_of_its_cell():
    """Each sky130_stdcells symbol writes the nets of its pins (and its supply properties) in the order of the PDK's
    .subckt: nand4b_* (@@A for A_N) and nand4bb_* (@@A @@B for A_N / B_N) as well, through the pin no @@ names."""
    from undine.schematics import schematic, xschem
    if SKY.xschem_dir is None or not (SKY.xschem_dir / "sky130_stdcells").is_dir():
        pytest.skip("Xschem's sky130 symbols are not installed")
    spice = SKY.root / "libs.ref/sky130_fd_sc_hd/spice"
    defs = dict(stdcells.definitions(spice / "sky130_fd_sc_hd.spice"))
    for f in spice.glob("sky130_ef_sc_hd__*.spice"):
        defs.update(stdcells.definitions(f))
    bad, n, repaired = [], 0, set()
    for f in sorted((SKY.xschem_dir / "sky130_stdcells").glob("*.sym")):
        sym = xschem.parse(f.read_text())
        pins = [p.name for p in schematic.sym_pins(sym)]
        comp = xschem.XComp(f"sky130_stdcells/{f.name}", 0, 0, 0, 0, {"name": "x1"})
        dev = schematic.Device("x1", comp, 0, sym, f.stem, sym.global_props.get("type", ""),
                               [(p, 0, 0) for p in pins], {p: f"N_{p}" for p in pins})
        alias, loose = schematic._format_pins(sym.global_props["format"], tuple(pins))
        line = schematic._fmt(sym.global_props["format"], schematic.inst_props(comp, sym), dev, {"savecurrent": ""}, alias)
        t = line.split()
        if (d := defs.get(t[-1].lower())) is None:
            continue
        n += 1
        if alias:
            repaired.add(f.stem)
        if loose or t != ["x1", *(f"N_{p}" if p in pins else p for p in d[0]), t[-1]]:
            bad.append(f"{f.name}: {line}")
    assert n > 400 and bad == [], bad
    assert {"nand4b_1", "nand4b_2", "nand4bb_1"} <= repaired and len(repaired) <= 6, repaired


@needs_sky
def test_a_nand4b_drawn_from_its_symbol_is_in_the_lvs_reference_with_its_a_n():
    root, srv, ctx = _logic()
    sup = {"VPWR": "vdd", "VPB": "vdd", "VGND": "vss", "VNB": "vss"}
    for i, (sym, name) in enumerate([("nand4b_2", "x4"), ("nand4bb_1", "x5")]):
        _call(ctx, "add_instance", lib="l", cell="blk", symbol=f"sky130_stdcells/{sym}.sym", x=300 * i, y=600,
              params={"name": name, **sup})
    for net, pins in {"an": ["x4:A_N", "x5:A_N"], "bn": ["x5:B_N", "x4:B"], "c": ["x4:C", "x5:C"],
                      "d": ["x4:D", "x5:D"], "o4": ["x4:Y"], "o5": ["x5:Y"]}.items():
        _call(ctx, "connect_pins", lib="l", cell="blk", net=net, pins=pins, style="label")
    info = {}
    text, warnings = srv.reference_netlist(srv.project(ctx.work), "l", "blk", "blk", "lvs", stdcell_info=info)
    assert "x4 an bn c d vss vss vdd vdd o4 sky130_fd_sc_hd__nand4b_2" in text, text
    assert "x5 an bn c d vss vss vdd vdd o5 sky130_fd_sc_hd__nand4bb_1" in text, text
    assert ".subckt sky130_fd_sc_hd__nand4b_2 A_N B C D VGND VNB VPB VPWR Y" in text
    assert {"sky130_fd_sc_hd__nand4b_2", "sky130_fd_sc_hd__nand4bb_1"} <= set(info["cells"])
    assert any("nand4b_2.sym: its format names @@A, a pin it does not have; netlisted as its pin A_N" in w
               for w in warnings), warnings
    assert any("nand4bb_1.sym: its format names @@A, a pin it does not have; netlisted as its pin A_N" in w
               and "@@B, a pin it does not have; netlisted as its pin B_N" in w for w in warnings), warnings
    # a call that lost a node (as the symbol wrote it before) is refused with the cell's pins, never padded
    with pytest.raises(ValueError, match=r"x1 calls sky130_fd_sc_hd__nand4b_1 with 8 nets; the cell has 9 pins "
                                         r"\(A_N B C D VGND VNB VPB VPWR Y\)"):
        stdcells.reference(".subckt blk b c d y vdd vss\nx1 b c d vss vss vdd vdd y sky130_fd_sc_hd__nand4b_1\n"
                           ".ends\n", SKY)
    with pytest.raises(ValueError, match="x9 calls sky130_fd_sc_hd__decap_3 with 3 nets; the cell has 4 pins"):
        stdcells.reference(".subckt blk vdd vss\nx9 vss vdd vdd sky130_fd_sc_hd__decap_3\n.ends\n", SKY)
    shutil.rmtree(root)


def _std_layout(rows):
    """A layout `blk` of the PDK's hd cells abutted in rows: [(y, mirrored, [cell names])]; a mirrored row is flipped
    about its top (the row above another, as a place-and-route run puts it). Returns it and {(row, name): x}."""
    gds = kdb.Layout()
    gds.read(str(SKY.root / "libs.ref/sky130_fd_sc_hd/gds/sky130_fd_sc_hd.gds"))
    ly = kdb.Layout()
    ly.dbu = gds.dbu
    top = ly.create_cell("blk")
    at = {}
    for r, (y, mirrored, names) in enumerate(rows):
        x = 0.0
        for name in names:
            full = f"sky130_fd_sc_hd__{name}"
            c = ly.cell(full)
            if c is None:
                c = ly.create_cell(full)
                c.copy_tree(gds.cell(full))
            tr = kdb.DTrans(kdb.DTrans.M0, x, y + 2.72) if mirrored else kdb.DTrans(x, y)
            top.insert(kdb.DCellInstArray(c.cell_index(), tr))
            at.setdefault((r, name), x)
            x += round((gds.cell(full).dbbox().width() - 0.38) / 0.46) * 0.46          # the cell's sites
    return ly, top, at


def _std_lvs(ly, sch, pdk=None, check=None):
    """KLayout LVS (deep, as an Undine job) of layout `ly` (top blk) against the reference of netlist `sch`; `check`
    (info) runs on what stdcells.reference did. Returns the job's status and log."""
    from undine.checks import verify
    from undine.server.api import Server
    pdk = pdk or SKY
    root = Path(tempfile.mkdtemp())
    try:
        srv = Server(root / "projects", {SKY.id: SKY}, [root])
        srv.store.create("p", SKY.id).create_library("l")
        ly.write(str(root / "blk.gds"))
        srv.db("p", "l").import_oas(root / "blk.gds")
        text, info = stdcells.reference(sch, pdk)
        if check:
            check(info)
        job = verify.start_lvs(srv.jobs, srv.project("p").path, pdk, srv.db("p", "l").layout, "blk", "l", text,
                               options={"schematic_simplify": True})
        t0 = time.time()
        while job.status()["state"] in ("queued", "running") and time.time() - t0 < 300:
            time.sleep(0.5)
        return job.status(), job.log(40)
    finally:
        shutil.rmtree(root)


@needs_sky
@pytest.mark.skipif(not tools.find("klayout"), reason="KLayout is not installed")
def test_klayout_lvs_of_a_row_of_standard_cells_matches_its_schematic():
    """tap, inv_1, conb_1, decap_3, diode_2, tap abutted in a row: the rails join, inv_1 is a / y, the tie cell's HI and
    LO are inner nets nothing else is on, the diode on its own net d; the schematic draws them all."""
    ly, top, at = _std_layout([(0, False, ["tapvpwrvgnd_1", "inv_1", "conb_1", "decap_3", "diode_2", "tapvpwrvgnd_1"])])
    li, m1 = ly.layer(67, 5), ly.layer(68, 5)
    for t, layer, px, py in (("a", li, at[0, "inv_1"] + 0.445, 1.19), ("y", li, at[0, "inv_1"] + 0.905, 1.53),
                             ("d", li, at[0, "diode_2"] + 0.69, 1.53), ("vdd", m1, 0.23, 2.72), ("vss", m1, 0.23, 0)):
        top.shapes(layer).insert(kdb.DText(t, px, py))
    sch = (".subckt blk a y d vdd vss\nxt vss vss vdd vdd hi lo sky130_fd_sc_hd__conb_1\n"
           "x1 a vss vss vdd vdd y sky130_fd_sc_hd__inv_1\nxc vss vss vdd vdd sky130_fd_sc_hd__decap_3\n"
           "xd d vss vss vdd vdd sky130_fd_sc_hd__diode_2\nxtap vdd vss sky130_fd_sc_hd__tapvpwrvgnd_1\n.ends\n")

    def check(info):
        assert info["ties"] == [] and info["physical"] == ["xc", "xd", "xtap"]
        assert "sky130_fd_sc_hd__conb_1" in info["cells"]
    st, log = _std_lvs(ly, sch, check=check)
    assert st["state"] == "done" and st["summary"]["match"], (st.get("summary"), log)


@needs_sky
@pytest.mark.skipif(not tools.find("klayout"), reason="KLayout is not installed")
def test_klayout_lvs_of_ports_driven_by_a_tie_cell_matches_and_a_port_shorted_to_a_supply_does_not():
    """tap, inv_1, conb_1, tap: the tie cell's HI is the port one and LO the port zero (LibreLane's `assign pready =
    net625` from a conb_1). Its poly resistors are compared on both sides, so the ports are nets of their own and LVS
    matches. An li1 bridge from HI to the VPWR rail is a real short of a port to a supply: LVS runs and does not match
    (nothing hides it, nothing refuses it); so does a layout whose resistors carry no marker for the deck. Two conb_1s
    whose HI share the port one, which also drives the inv_1's input, match too."""
    sch = (".subckt blk a y one zero vdd vss\nxt vss vss vdd vdd one zero sky130_fd_sc_hd__conb_1\n"
           "x1 a vss vss vdd vdd y sky130_fd_sc_hd__inv_1\nxtap vdd vss sky130_fd_sc_hd__tapvpwrvgnd_1\n.ends\n")

    def layout(short=False):
        ly, top, at = _std_layout([(0, False, ["tapvpwrvgnd_1", "inv_1", "conb_1", "tapvpwrvgnd_1"])])
        li, m1, x = ly.layer(67, 5), ly.layer(68, 5), at[0, "conb_1"]
        for t, layer, px, py in (("a", li, at[0, "inv_1"] + 0.445, 1.19), ("y", li, at[0, "inv_1"] + 0.905, 1.53),
                                 ("one", li, x + 0.42, 1.21), ("zero", li, x + 1.055, 1.53),
                                 ("vdd", m1, 0.23, 2.72), ("vss", m1, 0.23, 0)):
            top.shapes(layer).insert(kdb.DText(t, px, py))
        if short:                                       # HI's li (to y 1.74) bridged to the VPWR rail's li (from 1.91)
            top.shapes(ly.layer(67, 20)).insert(kdb.DBox(x + 0.30, 1.70, x + 0.58, 1.95))
        return ly

    st, log = _std_lvs(layout(), sch, check=lambda info: info["ties"] == [] or pytest.fail(str(info)))
    assert st["state"] == "done" and st["summary"]["match"], (st.get("summary"), log)
    st, log = _std_lvs(layout(short=True), sch)
    assert st["state"] == "done" and st["summary"]["match"] is False, (st.get("summary"), log)
    st, log = _std_lvs(layout(), sch, pdk=_sky_with(mark=()))
    assert st["state"] == "done" and st["summary"]["match"] is False, (st.get("summary"), log)
    # two conb_1s whose HI are one net, which is a port and also the inv_1's input (LibreLane's net625 feeds logic
    # too): parallel res_generic_po on both sides, combined alike; the HIs and the inv_1's A joined by met1 over mcons
    ly, top, at = _std_layout([(0, False, ["tapvpwrvgnd_1", "inv_1", "conb_1", "conb_1", "tapvpwrvgnd_1"])])
    li, m1, ct = ly.layer(67, 5), ly.layer(68, 20), ly.layer(67, 44)
    xs = sorted(i.dcplx_trans.disp.x for i in top.each_inst() if i.cell.name == "sky130_fd_sc_hd__conb_1")
    pins = [(at[0, "inv_1"] + 0.445, 1.19)] + [(x + 0.42, 1.21) for x in xs]
    for px, py in pins:
        top.shapes(ct).insert(kdb.DBox(px - 0.085, py - 0.085, px + 0.085, py + 0.085))
        top.shapes(m1).insert(kdb.DBox(px - 0.15, py - 0.15, px + 0.15, 1.36))
    top.shapes(m1).insert(kdb.DBox(pins[0][0] - 0.15, 1.06, pins[-1][0] + 0.15, 1.36))
    for t, layer, px, py in (("y", li, at[0, "inv_1"] + 0.905, 1.53), ("one", li, xs[0] + 0.42, 1.21),
                             ("zero", li, xs[0] + 1.055, 1.53), ("vdd", ly.layer(68, 5), 0.23, 2.72),
                             ("vss", ly.layer(68, 5), 0.23, 0)):
        top.shapes(layer).insert(kdb.DText(t, px, py))
    two = (".subckt blk y one zero vdd vss\nxt vss vss vdd vdd one zero sky130_fd_sc_hd__conb_1\n"
           "xu vss vss vdd vdd one lo2 sky130_fd_sc_hd__conb_1\nx1 one vss vss vdd vdd y sky130_fd_sc_hd__inv_1\n"
           "xtap vdd vss sky130_fd_sc_hd__tapvpwrvgnd_1\n.ends\n")
    st, log = _std_lvs(ly, two, check=lambda info: info["ties"] == [] or pytest.fail(str(info)))
    assert st["state"] == "done" and st["summary"]["match"], (st.get("summary"), log)
    # the same layout against a schematic that leaves the second tie cell's HI off the net does not match
    loose = two.replace("one lo2 sky130", "hi2 lo2 sky130")
    st, log = _std_lvs(ly, loose)
    assert st["state"] == "done" and st["summary"]["match"] is False, (st.get("summary"), log)


@needs_sky
def test_standard_cells_in_the_netgen_reference_and_layout():
    """Netgen's reference gets the cells' SPICE as it is; the physical cells leave it and lose their devices in the
    layout copy Magic extracts (the same cells and layers as KLayout's), so a macro's decaps drop out of both sides."""
    ref = (".subckt blk a y vdd vss\nxt vss vss vdd vdd hi lo sky130_fd_sc_hd__conb_1\n"
           "x1 a vss vss vdd vdd y sky130_fd_sc_hd__inv_1\nxc vss vss vdd vdd sky130_fd_sc_hd__decap_3\n"
           "xd y vss vss vdd vdd sky130_fd_sc_hd__diode_2\nxtap vdd vss sky130_fd_sc_hd__tapvpwrvgnd_1\n"
           "xf vss vss vdd vdd sky130_fd_sc_hd__fill_1\n.ends\n")
    text, info = stdcells.netgen_reference(ref, SKY)
    assert info["cells"] == ["sky130_fd_sc_hd__conb_1", "sky130_fd_sc_hd__inv_1"]
    assert info["physical"] == ["xc", "xd", "xtap", "xf"] and len(info["libraries"]) == 1
    assert "xc " not in text and "decap_3" not in text and "tapvpwrvgnd" not in text
    inv = text[text.index(".subckt sky130_fd_sc_hd__inv_1"):].split(".ends")[0].splitlines()
    assert inv[0] == ".subckt sky130_fd_sc_hd__inv_1 A VGND VNB VPB VPWR Y"
    assert sorted(inv[1:]) == ["X0 VGND A Y VNB sky130_fd_pr__nfet_01v8 w=650000u l=150000u",
                               "X1 VPWR A Y VPB sky130_fd_pr__pfet_01v8_hvt w=1e+06u l=150000u"]     # as the PDK has it
    assert "XR0 VGND LO sky130_fd_pr__res_generic_po w=480000u l=45000u" in text
    assert stdcells.netgen_reference(".subckt t a\nR1 a 0 1k\n.ends\n", SKY) == (".subckt t a\nR1 a 0 1k\n.ends\n", {})
    with pytest.raises(ValueError, match="no SPICE of the standard cells sky130_fd_sc_hd__nosuch_1"):
        stdcells.netgen_reference(".subckt blk a\nx1 a sky130_fd_sc_hd__nosuch_1\n.ends\n", SKY)
    with pytest.raises(ValueError, match="x1 calls sky130_fd_sc_hd__inv_1 with 3 nets"):
        stdcells.netgen_reference(".subckt blk a\nx1 a vss vdd sky130_fd_sc_hd__inv_1\n.ends\n", SKY)
    # without strip layers nothing is left out on either side
    keep = _sky_with(strip=())
    text, info = stdcells.netgen_reference(ref, keep)
    assert info["physical"] == [] and ".subckt sky130_fd_sc_hd__decap_3 VGND VNB VPB VPWR" in text
    ly, top, at = _std_layout([(0, False, ["tapvpwrvgnd_1", "inv_1", "decap_3", "diode_2", "tapvpwrvgnd_1"])])
    assert stdcells.layout_for_netgen(ly, "blk", keep) is None
    out = stdcells.layout_for_netgen(ly, "blk", SKY)
    diff, poly, nwell, li = (out.find_layer(65, 20), out.find_layer(66, 20), out.find_layer(64, 20),
                             out.find_layer(67, 20))
    for name in ("decap_3", "diode_2"):
        c = out.cell(f"sky130_fd_sc_hd__{name}")
        assert c.shapes(diff).is_empty() and c.shapes(poly).is_empty() and not c.shapes(li).is_empty()
        assert not ly.cell(f"sky130_fd_sc_hd__{name}").shapes(diff).is_empty()      # the layout itself is untouched
    assert not out.cell("sky130_fd_sc_hd__decap_3").shapes(nwell).is_empty()
    assert not out.cell("sky130_fd_sc_hd__inv_1").shapes(diff).is_empty()
    assert out.cell("sky130_fd_sc_hd__inv_1").shapes(diff).size() == ly.cell("sky130_fd_sc_hd__inv_1").shapes(diff).size()
    plain, _, _ = _std_layout([(0, False, ["inv_1"])])
    assert stdcells.layout_for_netgen(plain, "blk", SKY) is None


@needs_sky
def test_the_netgen_reference_of_a_schematic_of_standard_cells_defines_them():
    """reference_netlist in mode netgen (Magic + Netgen LVS) adds the cells the schematic calls, as KLayout's does."""
    root, srv, ctx = _logic()
    try:
        info: dict = {}
        text, _ = srv.reference_netlist(srv.project(ctx.work), "l", "blk", "blk", "netgen", stdcell_info=info)
        assert ".subckt sky130_fd_sc_hd__inv_1 A VGND VNB VPB VPWR Y" in text
        assert ".subckt sky130_fd_sc_hd__dfxtp_1 " in text and "sky130_fd_pr__nfet_01v8 w=" in text
        assert info["cells"] == ["sky130_fd_sc_hd__conb_1", "sky130_fd_sc_hd__dfxtp_1", "sky130_fd_sc_hd__inv_1",
                                 "sky130_fd_sc_hd__nand2_1"] and info["physical"] == []
    finally:
        shutil.rmtree(root)


def _netgen_lvs(ly, sch, cell="blk", pdk=None):
    """Magic + Netgen LVS (an Undine job) of layout `ly` against the Netgen reference of netlist `sch` (on `pdk`,
    default SKY). Returns the job's status and the tail of lvs.out."""
    pdk = pdk or SKY
    from undine.checks import magicflow
    from undine.server.api import Server
    root = Path(tempfile.mkdtemp())
    try:
        srv = Server(root / "projects", {SKY.id: SKY}, [root])
        srv.store.create("p", SKY.id).create_library("l")
        ly.write(str(root / "blk.gds"))
        srv.db("p", "l").import_oas(root / "blk.gds")
        text, _ = stdcells.netgen_reference(sch, pdk)
        job = magicflow.start_lvs(srv.jobs, srv.project("p").path, pdk, srv.db("p", "l").layout, cell, "l", text)
        t0 = time.time()
        while job.status()["state"] in ("queued", "running") and time.time() - t0 < 300:
            time.sleep(0.5)
        out = job.path / "lvs.out"
        return job.status(), (out.read_text()[-3000:] if out.is_file() else job.log(40))
    finally:
        shutil.rmtree(root)


def _tie_into_inv(cells, bridge=True):
    """A row `cells` (with an inv_1 and a conb_1) whose conb_1 HI drives the inv_1's A through met1 over mcons when
    `bridge`; labels y (inv_1's output), vdd and vss. Returns the layout and its top."""
    ly, top, at = _std_layout([(0, False, cells)])
    li, m1, ct = ly.layer(67, 5), ly.layer(68, 20), ly.layer(67, 44)
    pins = [(at[0, "inv_1"] + 0.445, 1.19), (at[0, "conb_1"] + 0.42, 1.21)]
    if bridge:
        for px, py in pins:
            top.shapes(ct).insert(kdb.DBox(px - 0.085, py - 0.085, px + 0.085, py + 0.085))
            top.shapes(m1).insert(kdb.DBox(px - 0.15, py - 0.15, px + 0.15, 1.36))
        top.shapes(m1).insert(kdb.DBox(min(p[0] for p in pins) - 0.15, 1.06, max(p[0] for p in pins) + 0.15, 1.36))
    for t, layer, px, py in (("y", li, at[0, "inv_1"] + 0.905, 1.53), ("vdd", ly.layer(68, 5), 0.23, 2.72),
                             ("vss", ly.layer(68, 5), 0.23, 0)):
        top.shapes(layer).insert(kdb.DText(t, px, py))
    return ly, top


TIE_INTO_INV = (".subckt blk y vdd vss\nxt vss vss vdd vdd one lo sky130_fd_sc_hd__conb_1\n"
                "x1 one vss vss vdd vdd y sky130_fd_sc_hd__inv_1\nxc vss vss vdd vdd sky130_fd_sc_hd__decap_3\n"
                "xtap vdd vss sky130_fd_sc_hd__tapvpwrvgnd_1\n.ends\n")


@needs_sky
@pytest.mark.skipif(not (tools.find("magic") and tools.find("netgen")), reason="Magic and Netgen are not installed")
def test_magic_netgen_lvs_of_standard_cells_with_a_tie_and_a_decap_matches_and_a_missing_wire_does_not():
    """tap, inv_1, conb_1, decap_3, diode_2, tap abutted in a row, the tie cell's HI wired to the inverter's input: Magic
    extracts it flat, Netgen compares it with the schematic's cells from the PDK's SPICE and matches (the decap, the
    diode and the taps on neither side). Without the met1 from HI to A the same schematic does not match."""
    cells = ["tapvpwrvgnd_1", "inv_1", "conb_1", "decap_3", "diode_2", "tapvpwrvgnd_1"]
    sch = TIE_INTO_INV.replace(".ends", "xd y vss vss vdd vdd sky130_fd_sc_hd__diode_2\n.ends")
    st, out = _netgen_lvs(_tie_into_inv(cells)[0], sch)
    assert st["state"] == "done" and st["summary"]["match"], (st.get("summary"), out)
    st, out = _netgen_lvs(_tie_into_inv(cells, bridge=False)[0], sch)
    assert st["state"] == "done" and st["summary"]["match"] is False, (st.get("summary"), out)


@needs_sky
@pytest.mark.skipif(not (tools.find("magic") and tools.find("netgen")), reason="Magic and Netgen are not installed")
def test_magic_netgen_lvs_of_a_hardened_macro_whose_schematic_has_no_decaps_matches():
    """A macro (tap, inv_1, conb_1, two decaps, tap; as a place-and-route run leaves it) placed in a top cell that
    labels its pins: the macro's gate-level schematic has no decaps and no taps, as gen_dig_gatesch writes it, and LVS
    matches; a schematic that puts the inverter on its own input instead of the tie cell's HI does not, nor does the
    macro when its decaps keep their devices (a profile without strip layers: they stay on both sides)."""
    ly, mac = _tie_into_inv(["tapvpwrvgnd_1", "inv_1", "conb_1", "decap_3", "decap_4", "tapvpwrvgnd_1"])
    mac.name = "mac"
    for li in ly.layer_indexes():                       # the macro's own labels stay (VPWR / VGND / y), renamed
        for sh in [x for x in mac.shapes(li).each() if x.is_text()]:
            sh.text_string = {"vdd": "VPWR", "vss": "VGND"}.get(sh.text_string, sh.text_string)
    y = next(s.dtext for s in mac.shapes(ly.layer(67, 5)).each() if s.is_text() and s.text_string == "y")
    top = ly.create_cell("blk")
    top.insert(kdb.DCellInstArray(mac.cell_index(), kdb.DTrans(0, 0)))
    for t, px, py in (("out", y.x, y.y), ("vdd", 0.23, 2.72), ("vss", 0.23, 0)):
        top.shapes(ly.layer(67 if t == "out" else 68, 5)).insert(kdb.DText(t, px, py))
    gate = (".subckt mac y VPWR VGND\nxt VGND VGND VPWR VPWR one lo sky130_fd_sc_hd__conb_1\n"
            "x1 one VGND VGND VPWR VPWR y sky130_fd_sc_hd__inv_1\n.ends\n")
    sch = gate + ".subckt blk out vdd vss\nxm out vdd vss mac\n.ends\n"
    st, out = _netgen_lvs(ly, sch)
    assert st["state"] == "done" and st["summary"]["match"], (st.get("summary"), out)
    st, out = _netgen_lvs(ly, sch.replace("x1 one VGND", "x1 a9 VGND"))
    assert st["state"] == "done" and st["summary"]["match"] is False, (st.get("summary"), out)
    st, out = _netgen_lvs(ly, sch, pdk=_sky_with(strip=()))
    assert st["state"] == "done" and st["summary"]["match"] is False, (st.get("summary"), out)


@needs_sky
def test_the_lvs_copy_keeps_each_standard_cells_implants_inside_it():
    """or4b_2 in a row, a decap_3 in the mirrored row above it: the decap's psdm reaches 0.19 um into the or4b_2's
    p-diffusion. The LVS copy trims every standard cell's psdm / nsdm to its outline (areaid.sc) and its own diff /
    tap; its wells, its implant over its own diffusion, a user cell and the layout itself stay as they are."""
    from undine.pdks.pdkprofile import StdcellLvs
    assert StdcellLvs(mos="x").clip == () and StdcellLvs(mos="x").outline == ""          # no PDK trims by default
    rules = SKY.profile.stdcell_lvs
    assert rules.outline == "areaid.sc" and rules.clip == ("psdm", "nsdm") and rules.keep == ("diff", "tap")
    ly, top, at = _std_layout([(0, False, ["or4b_2"]), (2.72, True, ["decap_3"])])
    mine = ly.create_cell("mine")                      # a user cell's psdm beyond its own shapes stays
    mine.shapes(ly.layer(94, 20)).insert(kdb.Box(-500, -500, 2000, 2000))
    mine.shapes(ly.layer(65, 20)).insert(kdb.Box(0, 0, 1000, 1000))
    top.insert(kdb.CellInstArray(mine.cell_index(), kdb.Trans(20000, 0)))
    out = stdcells.layout_for_lvs(ly, "blk", SKY)
    reg = lambda lay, c, ld: kdb.Region(lay.cell(c).shapes(lay.find_layer(*ld)))        # noqa: E731
    psdm, nsdm, nwell, diff, sc = (94, 20), (93, 44), (64, 20), (65, 20), (81, 4)
    over = reg(ly, "sky130_fd_sc_hd__decap_3", psdm) & reg(ly, "sky130_fd_sc_hd__or4b_2", diff).transformed(
        kdb.Trans(kdb.Trans.M0, 0, 5440))              # the decap's psdm over the or4b_2's diffusion, as drawn
    assert not over.is_empty()
    for c in ("sky130_fd_sc_hd__or4b_2", "sky130_fd_sc_hd__decap_3"):
        for imp in (psdm, nsdm):
            assert (reg(out, c, imp) - reg(out, c, sc)).is_empty(), (c, imp)
            assert not (reg(ly, c, imp) - reg(ly, c, sc)).is_empty() or imp == nsdm     # the layout is untouched
        assert (reg(out, c, nwell) ^ reg(ly, c, nwell)).is_empty()                     # wells as drawn
    for imp in (psdm, nsdm):
        c = "sky130_fd_sc_hd__or4b_2"
        assert ((reg(out, c, diff) & reg(out, c, imp)) ^ (reg(ly, c, diff) & reg(ly, c, imp))).is_empty()
    assert (reg(out, "mine", psdm) ^ reg(ly, "mine", psdm)).is_empty()
    # every hd cell with an outline keeps its implant over its own diffusion and tap
    gds = kdb.Layout()
    gds.read(str(SKY.root / "libs.ref/sky130_fd_sc_hd/gds/sky130_fd_sc_hd.gds"))
    lib = kdb.Layout()
    lib.dbu = gds.dbu
    t = lib.create_cell("lib")
    names = sorted(c.name for c in gds.each_cell() if c.name.startswith("sky130_fd_sc_hd__") and c.child_cells() == 0
                   and not kdb.Region(c.shapes(gds.find_layer(*sc))).is_empty())
    for i, name in enumerate(names):
        c = lib.create_cell(name)
        c.copy_tree(gds.cell(name))
        t.insert(kdb.CellInstArray(c.cell_index(), kdb.Trans(0, i * 10000)))
    trimmed = stdcells.layout_for_lvs(lib, "lib", SKY)
    lost = []
    for name in names:
        if re.search(rules.physical, name):
            continue                                   # their diffusion leaves the copy
        for imp in (psdm, nsdm):
            for act in (diff, (65, 44)):
                before = reg(lib, name, act) & reg(lib, name, imp)
                if not (before ^ (reg(trimmed, name, act) & reg(trimmed, name, imp))).is_empty():
                    lost.append((name, imp, act))
    assert len(names) > 300 and lost == [], lost[:10]


def _row_of(cells, above, pdk=None):
    """LVS of a row of `cells` (hd names; each logic cell's li1 pin labels copied to the top as <pin><k>, its
    supplies vdd / vss) under a mirrored row of the cells `above`, against the schematic of the logic cells."""
    ly, top, at = _std_layout([(0, False, cells), (2.72, True, above)])
    gds = kdb.Layout()
    gds.read(str(SKY.root / "libs.ref/sky130_fd_sc_hd/gds/sky130_fd_sc_hd.gds"))
    spice = stdcells.definitions(SKY.root / "libs.ref/sky130_fd_sc_hd/spice/sky130_fd_sc_hd.spice")
    sup = {"VPWR": "vdd", "VPB": "vdd", "VGND": "vss", "VNB": "vss"}
    li, m1 = ly.layer(67, 5), ly.layer(68, 5)
    lines, ports = [], []
    for k, name in enumerate(cells):
        full = f"sky130_fd_sc_hd__{name}"
        if re.search(SKY.profile.stdcell_lvs.physical, full):
            continue
        g = gds.cell(full)
        for sh in g.shapes(gds.find_layer(67, 5)).each():
            if sh.is_text():
                top.shapes(li).insert(kdb.DText(f"{sh.text_string.lower()}{k}", at[0, name] + sh.dtext.x, sh.dtext.y))
        pins = spice[full.lower()][0]
        nets = [sup.get(p, f"{p.lower()}{k}") for p in pins]
        ports += [n for n in nets if n not in sup.values()]
        lines.append(f"x{k} {' '.join(nets)} {full}")
    for t, py in (("vdd", 2.72), ("vss", 0)):
        top.shapes(m1).insert(kdb.DText(t, 0.23, py))
    sch = f".subckt blk {' '.join(ports)} vdd vss\n" + "\n".join(lines) + "\n.ends\n"
    return _std_lvs(ly, sch, pdk=pdk)


@needs_sky
@pytest.mark.skipif(not tools.find("klayout"), reason="KLayout is not installed")
def test_klayout_lvs_of_an_or4b_and_a_scan_flop_under_a_mirrored_row_matches():
    """or4b_2 and sdfrtp_1 in a row, decap_3s in the mirrored row above: each decap's psdm overlaps the p-diffusion at
    their top. Deep LVS builds their PFETs in the parent unless the copy trims the implants: then each cell matches
    as itself."""
    cells, above = ["tapvpwrvgnd_1", "or4b_2", "sdfrtp_1", "tapvpwrvgnd_1"], ["decap_3"] * 11
    status = lambda st: {c["layout"]: c["status"] for c in st["summary"]["circuits"]}     # noqa: E731
    st, log = _row_of(cells, above)
    assert st["state"] == "done" and st["summary"]["match"], (st.get("summary"), log)
    assert status(st)["sky130_fd_sc_hd__or4b_2"] == status(st)["sky130_fd_sc_hd__sdfrtp_1"] == "Match"
    st, log = _row_of(cells, above, pdk=_sky_with(clip=()))      # as drawn: the PFETs move to the parent
    assert st["state"] == "done" and st["summary"]["match"] is False, (st.get("summary"), log)
    assert status(st)["sky130_fd_sc_hd__or4b_2"] == status(st)["sky130_fd_sc_hd__sdfrtp_1"] == "NoMatch"


@needs_sky
@pytest.mark.skipif(not tools.find("verilator"), reason="Verilator is not installed")
def test_rtl_that_defines_a_standard_cell_itself_reads_no_models():
    root, srv, ctx = _logic()
    stub = ("module sky130_fd_sc_hd__inv_1 (input A, output Y);\n  assign Y = ~A;\nendmodule\n"
            "module top (input a, output y);\n  sky130_fd_sc_hd__inv_1 u (.A(a), .Y(y));\nendmodule\n")
    _call(ctx, "write_rtl", lib="l", cell="top", text=stub)
    out = _call(ctx, "lint_rtl", lib="l", cell="top")
    assert out["ok"] and "gate_level" not in out, out
    assert not [m for m in out["messages"] if m["code"] in ("MODDUP", "TIMESCALEMOD")], out["messages"]
    # with a schematic cell too, the models come in: their warnings of themselves (MODDUP) stay out of the lint
    stub2 = stub.replace("endmodule\n", "endmodule\n", 1).replace(
        "module top (input a, output y);\n", "module top (input a, input clk, output y, output q);\n  blk b (.a(a), .clk(clk), .q(q));\n")
    _call(ctx, "write_rtl", lib="l", cell="top", text=stub2)
    out = _call(ctx, "lint_rtl", lib="l", cell="top")
    assert out["gate_level"]["from_schematic"] == ["blk"], out
    assert not [m for m in out["messages"] if m["code"] in ("MODDUP", "TIMESCALEMOD")], out["messages"]
    shutil.rmtree(root)
