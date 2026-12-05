"""The Caravel user_project_wrapper path: LVS of a cell hardened from RTL against its LibreLane run's powered netlists
(gatelevel.powered_spice, Server.run_netlist, the suite), the standard cells of a macro under LibreLane's stream-out
prefix (Profile.stdcell_base, stdcells.layout_for_netgen / layout_for_lvs), the import's standard-cell copies
(import_layout), and the caravel_user_project tree of the ChipFoundry export (checks/caravel.py)."""
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import klayout.db as kdb  # noqa: E402
import pytest  # noqa: E402

import test_gatelevel as G  # noqa: E402  (its helpers; as a module, so its tests are not collected again here)
from undine import tools  # noqa: E402
from undine.checks import stdcells  # noqa: E402
from undine.design import gatelevel  # noqa: E402

SKY = G.SKY
needs_sky = G.needs_sky
needs_magic = pytest.mark.skipif(not (tools.find("magic") and tools.find("netgen")), reason="Magic and Netgen are not installed")

# what LibreLane writes as final/pnl/<top>.pnl.v: the macro with its decaps, tap and the tie cell, and a top that
# places it, its output a bus of one bit driven through an assign
MAC_PNL = """// generated
module mac (VGND, VPWR, y);
 input VGND;
 input VPWR;
 output y;
 wire one;
 wire lo;
 sky130_fd_sc_hd__conb_1 xt (.HI(one), .LO(lo), .VGND(VGND), .VNB(VGND), .VPB(VPWR), .VPWR(VPWR));
 sky130_fd_sc_hd__inv_1 x1 (.A(one), .Y(y), .VGND(VGND), .VNB(VGND), .VPB(VPWR), .VPWR(VPWR));
 sky130_fd_sc_hd__decap_3 FILLER_0 (.VGND(VGND), .VNB(VGND), .VPB(VPWR), .VPWR(VPWR));
 sky130_fd_sc_hd__decap_4 FILLER_1 (.VGND(VGND), .VNB(VGND), .VPB(VPWR), .VPWR(VPWR));
 sky130_fd_sc_hd__tapvpwrvgnd_1 TAP_0 (.VGND(VGND), .VPWR(VPWR));
 sky130_fd_sc_hd__tapvpwrvgnd_1 TAP_1 (.VGND(VGND), .VPWR(VPWR));
endmodule
"""
BLK_PNL = """module blk (vdd, vss, out);
 input vdd;
 input vss;
 output [0:0] out;
 wire w;
 assign out[0] = w;
 mac m (.VGND(vss), .VPWR(vdd), .y(w));
endmodule
"""


def _pins(c):
    return stdcells.pins(SKY, c)


@needs_sky
def test_a_powered_netlist_as_spice_with_its_cells_pins_in_order():
    """Each module a subckt (children first), ports bit-blasted, cells' nets in their SPICE pin order, the assign's
    net the port's; the Netgen reference then defines the logic cells and leaves out the physical ones."""
    text, info = gatelevel.powered_spice([MAC_PNL, BLK_PNL], "blk", _pins)
    assert info == {"modules": ["mac", "blk"], "instances": 7}
    lines = text.splitlines()
    assert lines[0] == ".subckt mac VGND VPWR y" and ".subckt blk vdd vss out[0]" in lines
    assert "Xx1 one VGND VGND VPWR VPWR y sky130_fd_sc_hd__inv_1" in lines          # A VGND VNB VPB VPWR Y
    assert "Xm vss vdd out[0] mac" in lines
    ref, rinfo = stdcells.netgen_reference(text, SKY)
    assert rinfo["cells"] == ["sky130_fd_sc_hd__conb_1", "sky130_fd_sc_hd__inv_1"]
    assert sorted(rinfo["physical"]) == ["XFILLER_0", "XFILLER_1", "XTAP_0", "XTAP_1"]
    assert "decap" not in ref and ".subckt sky130_fd_sc_hd__inv_1 A VGND VNB VPB VPWR Y" in ref
    with pytest.raises(ValueError, match="neither a module of the netlists nor a standard cell"):
        gatelevel.powered_spice([BLK_PNL], "blk", _pins)
    with pytest.raises(ValueError, match="a constant"):
        gatelevel.powered_spice([MAC_PNL, BLK_PNL.replace(".y(w)", ".y(1'b0)")], "blk", _pins)
    with pytest.raises(ValueError, match="no module top"):
        gatelevel.powered_spice([MAC_PNL], "top", _pins)


def _prefixed_wrapper(prefix="AB_"):
    """A macro `mac` (tap, inv_1, conb_1, decap_3, decap_4, tap; the tie cell's HI into the inverter) whose standard
    cells carry LibreLane's stream-out prefix, placed in `blk`, which labels out[0], vdd, vss. Returns the layout."""
    ly, mac = G._tie_into_inv(["tapvpwrvgnd_1", "inv_1", "conb_1", "decap_3", "decap_4", "tapvpwrvgnd_1"])
    mac.name = "mac"
    for li in ly.layer_indexes():
        for sh in [x for x in mac.shapes(li).each() if x.is_text()]:
            sh.text_string = {"vdd": "VPWR", "vss": "VGND"}.get(sh.text_string, sh.text_string)
    y = next(s.dtext for s in mac.shapes(ly.layer(67, 5)).each() if s.is_text() and s.text_string == "y")
    for c in list(ly.each_cell()):
        if c.name.startswith("sky130_fd_sc_hd__"):
            c.name = prefix + c.name
    top = ly.create_cell("blk")
    top.insert(kdb.DCellInstArray(mac.cell_index(), kdb.DTrans(0, 0)))
    for t, px, py in (("out[0]", y.x, y.y), ("vdd", 0.23, 2.72), ("vss", 0.23, 0)):
        top.shapes(ly.layer(67 if t.startswith("out") else 68, 5)).insert(kdb.DText(t, px, py))
    return ly


@needs_sky
def test_a_macros_prefixed_standard_cells_are_the_pdks_in_the_lvs_copies():
    """SB_sky130_fd_sc_hd__decap_3 is sky130_fd_sc_hd__decap_3 (stdcell_base); the Magic copy strips the prefixed
    physical cells' devices, KLayout's copy treats prefixed cells as the PDK's; a user cell with such a name stays."""
    prof = SKY.profile
    assert prof.stdcell_base("SB_sky130_fd_sc_hd__decap_3") == "sky130_fd_sc_hd__decap_3"
    assert prof.stdcell_base("sky130_fd_sc_hd__inv_1") == "sky130_fd_sc_hd__inv_1"
    for name in ("SB_mycell", "sb_sky130_fd_sc_hd__inv_1", "ABC_sky130_fd_sc_hd__inv_1"):
        assert prof.stdcell_base(name) is None, name
    ly = _prefixed_wrapper()
    out = stdcells.layout_for_netgen(ly, "blk", SKY)
    assert out is not None
    diff = out.find_layer(65, 20)
    for name in ("decap_3", "decap_4"):
        assert out.cell(f"AB_sky130_fd_sc_hd__{name}").shapes(diff).is_empty()
    assert not out.cell("AB_sky130_fd_sc_hd__inv_1").shapes(diff).is_empty()
    k = stdcells.layout_for_lvs(ly, "blk", SKY)
    assert k is not None and k.cell("AB_sky130_fd_sc_hd__decap_3").shapes(k.find_layer(65, 20)).is_empty()


@needs_sky
@needs_magic
def test_magic_netgen_lvs_of_a_wrapper_with_a_prefixed_macro_against_its_powered_netlists(monkeypatch):
    """The wrapper-like layout against the SPICE of its powered netlists, physical cells left out: matches. With the
    prefixed cells read as unknown cells (origin/main before stdcell_base), the macro's decaps keep their devices and
    it does not match: the gap the Caravel wrapper of sky130_soc met (253k extra MOS)."""
    text, _ = gatelevel.powered_spice([MAC_PNL, BLK_PNL], "blk", _pins)
    ly = _prefixed_wrapper()
    st, out = G._netgen_lvs(ly, text)
    assert st["state"] == "done" and st["summary"]["match"], (st.get("summary"), out)
    st, out = G._netgen_lvs(ly, text.replace("Xx1 one ", "Xx1 lo "))
    assert st["state"] == "done" and st["summary"]["match"] is False, (st.get("summary"), out)
    from undine.pdks import pdkprofile
    monkeypatch.setattr(pdkprofile.Profile, "stdcell_base", lambda self, n: n if self.stdcell(n) else None)
    st, out = G._netgen_lvs(ly, text)
    assert st["state"] == "done" and st["summary"]["match"] is False, (st.get("summary"), out)


def _fake_run(prj_path: Path, job: str, lib: str, cell: str, files: dict[str, str]) -> Path:
    """A finished LibreLane run directory with `files` (relative path: text)."""
    run = prj_path / "runs" / job
    run.mkdir(parents=True)
    for rel, text in files.items():
        (run / rel).parent.mkdir(parents=True, exist_ok=True)
        (run / rel).write_text(text)
    (run / "status.json").write_text(json.dumps({"id": job, "kind": "librelane", "state": "done", "lib": lib,
                                                 "cell": cell, "flow": "wrapper"}))
    return run


@needs_sky
@needs_magic
def test_the_suite_compares_a_cell_without_schematic_with_its_runs_powered_netlists():
    """A layout cell hardened from RTL (no schematic): the suite's Magic + Netgen LVS takes the newest finished
    LibreLane run of that top (its final/pnl and the macros' pnl it copied), records the run as the reference, and
    matches; signoff then has it fresh. Without a run the suite still says LVS needs a reference."""
    from undine.server.api import Server
    root = Path(tempfile.mkdtemp())
    try:
        srv = Server(root / "projects", {SKY.id: SKY}, [root])
        srv.store.create("p", SKY.id).create_library("l")
        names = [n for n, _ in srv.suite("p", "l", "blk")]
        assert "LVS" in names and "Magic + Netgen LVS" not in names
        _prefixed_wrapper().write(str(root / "blk.gds"))
        srv.db("p", "l").import_oas(root / "blk.gds")
        prj = srv.project("p")
        _fake_run(prj.path, "20261205-161422-0007", "l", "blk",
                  {"macros/mac/mac.pnl.v": MAC_PNL, "runs/undine/final/pnl/blk.pnl.v": BLK_PNL})
        runs = dict(srv.suite("p", "l", "blk"))
        assert "LVS" not in runs
        run = runs["Magic + Netgen LVS"]
        ref = run.inputs["design"][1]
        assert ref["view"] == "librelane-netlist" and ref["job"] == "20261205-161422-0007"
        job = run.launch()
        t0 = time.time()
        while job.status()["state"] in ("queued", "running") and time.time() - t0 < 300:
            time.sleep(0.5)
        st = job.status()
        assert st["state"] == "done" and st["summary"]["match"], (st.get("summary"), job.log(40))
        row = next(r for r in srv.signoff("p", "l", "blk") if r["name"] == "Magic + Netgen LVS")
        assert row["fresh"] and row["passed"], row
        with pytest.raises(KeyError, match="no finished LibreLane run"):
            srv.start_netgen_lvs("p", "l", "blk", librelane_run="20261205-000000-0000")
    finally:
        shutil.rmtree(root)


@needs_sky
def test_an_import_lists_the_standard_cell_copies_and_prunes_those_no_cell_places(tmp_path):
    """A LibreLane GDS brings the macro's prefixed standard-cell copies: the import says which; a later run's GDS (new
    prefix, the macro replaced) leaves the old set unplaced, listed; prune deletes it, except a copy whose folder holds
    another file, and the cells placed stay."""
    from undine.store.project import ProjectStore, import_layout
    store = ProjectStore(tmp_path / "projects", {SKY.id: SKY})
    lib = store.create("p", SKY.id).create_library("w")
    _prefixed_wrapper("AB_").write(str(tmp_path / "a.gds"))
    rep: dict = {}
    added = import_layout(lib, tmp_path / "a.gds", (), SKY, False, rep)
    ab = sorted(n for n in added if n.startswith("AB_"))
    assert {"blk", "mac"} <= set(added) and len(ab) == 5 and rep["stdcell_copies"] == ab
    assert rep["unplaced"] == [] and rep["pruned"] == []
    _prefixed_wrapper("CD_").write(str(tmp_path / "b.gds"))
    rep = {}
    added = import_layout(lib, tmp_path / "b.gds", ["mac"], SKY, False, rep)
    assert sorted(added) == sorted(n.replace("AB_", "CD_") for n in ab) and rep["unplaced"] == ab
    keep = ab[0]
    (lib.path / keep / "notes.txt").write_text("mine")
    rep = {}
    assert import_layout(lib, tmp_path / "b.gds", (), SKY, True, rep) == []
    assert rep["pruned"] == ab[1:] and rep["unplaced"] == [keep]
    assert not (lib.path / ab[1]).exists() and (lib.path / keep / f"{keep}.oas").is_file()
    assert all((lib.path / n / f"{n}.oas").is_file() for n in ("blk", "mac", *[a.replace("AB_", "CD_") for a in ab]))


def _template(root: Path) -> Path:
    """A stand-in caravel_user_project checkout: the files the export reads, keeps or leaves out."""
    t = root / "caravel_user_project"
    files = {
        "Makefile": "export OPEN_PDKS_COMMIT_LVS?=6d4d11780c40b20ee63cc98e645307a9bf2b2ab8\n"
                    "export OPEN_PDKS_COMMIT?=3e0e31dcce8519a7dbb82590346db16d91b7244f\nMPW_TAG ?= CC2509\n",
        "openlane/user_project_wrapper/config.json": "{}", "openlane/user_project_wrapper/signoff.sdc": "# sdc\n",
        "openlane/user_project_wrapper/fixed_dont_change/user_project_wrapper.def": "DESIGN user_project_wrapper ;\n",
        "openlane/user_proj_example/config.json": "{}",
        "verilog/rtl/defines.v": "`define MPRJ_IO_PADS 38\n", "verilog/rtl/user_defines.v": "// template's\n",
        "verilog/rtl/user_project_wrapper.v": "// example\n", "verilog/rtl/user_proj_example.v": "// example\n",
        "verilog/rtl/uprj_netlists.v": "// example\n", "verilog/gl/user_proj_example.v": "// example\n",
        "verilog/dv/Makefile": "PATTERNS = io_ports la_test1 wb_port\nall: ${PATTERNS}\n",
        "verilog/dv/wb_port/wb_port_tb.v": "// example test\n", "verilog/dv/README.md": "tests\n",
        "verilog/dv/cocotb/cocotb_tests.py": "from hello_world.hello_world import hello_world\n"
                                            "from user_proj_tests.counter_wb.counter_wb import counter_wb\n",
        "verilog/dv/cocotb/design_info.yaml": "PDK: sky130A\nclk: 25\n",
        "verilog/dv/cocotb/user_proj_tests/counter_wb/counter_wb.py": "# example\n",
        ".github/workflows/user_project_ci.yml": "on: push\n", "gds/user_proj_example.gds": "x",
        "lvs/user_project_wrapper/lvs_config.json": json.dumps({"TOP_SOURCE": "user_project_wrapper",
                                                               "LVS_VERILOG_FILES": ["$UPRJ_ROOT/verilog/gl/user_proj_example.v"]}),
    }
    for rel, text in files.items():
        (t / rel).parent.mkdir(parents=True, exist_ok=True)
        (t / rel).write_text(text)
    return t


def _wrapper_run(prj_path: Path, tpl: Path, gds: Path) -> Path:
    """A finished wrapper run placing macro `mac` (flow mac, whose own run has the same powered netlist), and that
    macro run."""
    mrun = _fake_run(prj_path, "20261205-143416-0003", "l", "mac",
                     {"runs/undine/final/pnl/mac.pnl.v": MAC_PNL, "src/mac.sv": "module mac; endmodule\n",
                      "src/deps/dep.sv": "module dep; endmodule\n"})
    st = json.loads((mrun / "status.json").read_text())
    (mrun / "status.json").write_text(json.dumps({**st, "flow": "mac"}))
    m = "macros/mac/"
    run = _fake_run(prj_path, "20261205-161422-0007", "l", "user_project_wrapper", {
        m + "mac.pnl.v": MAC_PNL, m + "mac.gds": "g", m + "mac.lef": "l", m + "spef_nom_mac.nom.spef": "s",
        m + "lib_nom_tt_025C_1v80_mac__nom_tt_025C_1v80.lib": "lib", m + "lib_max_ss_100C_1v60_mac__max_ss_100C_1v60.lib": "lib",
        "src/user_project_wrapper.v": "module user_project_wrapper; mac mprj (); endmodule\n",
        "runs/undine/final/pnl/user_project_wrapper.pnl.v": BLK_PNL, "runs/undine/final/lef/user_project_wrapper.lef": "l",
        "runs/undine/final/def/user_project_wrapper.def": "d", "runs/undine/final/sdc/user_project_wrapper.sdc": "s",
        "runs/undine/final/spef/nom/user_project_wrapper.nom.spef": "s",
        "runs/undine/final/lib/nom_tt_025C_1v80/user_project_wrapper__nom_tt_025C_1v80.lib": "lib",
        "runs/undine/final/metrics.csv": "m", "runs/undine/resolved.json": "{}",
        "runs/undine/56-netgen-lvs/lvs.rpt": "Circuits match uniquely.\n",
        "runs/undine/58-openroad-stapostpnr/summary.rpt": "sta\n",
        "runs/undine/58-openroad-stapostpnr/nom_tt_025C_1v80/max.rpt": "a big report\n",
        "runs/undine/final/sdf/nom_tt_025C_1v80/user_project_wrapper.sdf": "a big sdf\n",
        "config.json": json.dumps({
            "DESIGN_NAME": "user_project_wrapper", "CLOCK_PERIOD": 40,
            "VERILOG_FILES": [str(tpl / "verilog/rtl/defines.v"), "dir::src/user_project_wrapper.v"],
            "FP_DEF_TEMPLATE": str(tpl / "openlane/user_project_wrapper/fixed_dont_change/user_project_wrapper.def"),
            "SIGNOFF_SDC_FILE": str(tpl / "openlane/user_project_wrapper/signoff.sdc"),
            "MACROS": {"mac": {"gds": ["dir::macros/mac/mac.gds"], "lef": ["dir::macros/mac/mac.lef"],
                               "nl": ["dir::macros/mac/mac.nl.v"], "pnl": ["dir::macros/mac/mac.pnl.v"],
                               "spef": {"nom_*": ["dir::macros/mac/spef_nom_mac.nom.spef"]},
                               "lib": {"*": "dir::macros/mac/lib_nom_tt_025C_1v80_mac__nom_tt_025C_1v80.lib"},
                               "instances": {"mprj": {"location": [60, 15], "orientation": "N"}}}}})})
    (run / "runs/undine/final/gds").mkdir(parents=True)
    shutil.copyfile(gds, run / "runs/undine/final/gds/user_project_wrapper.gds")
    return run


def test_the_chipfoundry_export_writes_the_caravel_user_project_tree(monkeypatch, tmp_path):
    """With template (a caravel_user_project checkout), the ChipFoundry export writes the repository: the template
    without its example design, tests and CI; the run's views, netlists and RTL (the macro's from its own run);
    config.json on the tree's paths; lvs_config.json with the design's netlists; the user's user_defines.v and tests;
    the template's PDK pins in report.json and SUBMIT.md. Paths outside --import-root are refused; without a run the
    export says what to do."""
    import test_tapeout as TT
    from fastapi.testclient import TestClient
    from undine.server.api import Server, create_app
    from undine.store.project import Project
    monkeypatch.setattr(Project, "pdk", property(lambda self: TT.PDK))
    srv = Server(tmp_path / "projects", {}, [tmp_path / "refs"])
    srv.store.create("p").create_library("l")
    TT.wrapper().write(str(tmp_path / "w.gds"))
    srv.db("p", "l").import_oas(tmp_path / "w.gds")
    refs = tmp_path / "refs"
    tpl = _template(refs)
    (refs / "user_defines.v").write_text("// my GPIO modes\n")
    (refs / "my_test").mkdir()
    (refs / "my_test" / "my_test_tb.v").write_text("// my test\n")
    c = TestClient(create_app(srv, None))
    url = "/api/p/p/l/l/tapeout/user_project_wrapper/export"
    params = {"wrapper": "digital", "allow_fail": True, "template": str(tpl)}
    r = c.post(url, json={"target": "chipfoundry-caravel", "params": params})
    assert r.status_code == 400 and "no finished run" in r.json()["detail"], r.text
    _wrapper_run(srv.project("p").path, tpl, tmp_path / "w.gds")
    assert c.post(url, json={"target": "chipfoundry-caravel", "params": {**params, "template": str(tmp_path)}}).status_code == 403
    r = c.post(url, json={"target": "chipfoundry-caravel", "params": {
        **params, "user_defines": str(refs / "user_defines.v"), "dv": str(refs / "my_test")}})
    assert r.status_code == 200, r.text
    d = srv.project("p").path / r.json()["dir"]
    t = d / "caravel_user_project"
    for gone in ("verilog/rtl/user_proj_example.v", "openlane/user_proj_example/config.json", "verilog/dv/wb_port",
                 "verilog/dv/cocotb/user_proj_tests", ".github/workflows/user_project_ci.yml", "gds/user_proj_example.gds",
                 "verilog/gl/user_proj_example.v", "signoff/user_project_wrapper/sdf"):
        assert not (t / gone).exists(), gone
    for kept in ("Makefile", "verilog/rtl/defines.v", "verilog/dv/README.md",
                 "openlane/user_project_wrapper/fixed_dont_change/user_project_wrapper.def",
                 "gds/user_project_wrapper.gds", "gds/mac.gds", "lef/user_project_wrapper.lef", "def/user_project_wrapper.def",
                 "verilog/gl/user_project_wrapper.v", "verilog/gl/mac.v", "spef/multicorner/mac.nom.spef", "spef/mac.spef",
                 "lib/mac.lib", "lib/multicorner/mac__max_ss_100C_1v60.lib", "lib/user_project_wrapper.lib",
                 "verilog/rtl/user_project_wrapper.v", "verilog/rtl/mac/mac.sv", "verilog/rtl/mac/deps/dep.sv",
                 "signoff/user_project_wrapper/lvs.rpt", "signoff/user_project_wrapper/sta_summary.rpt",
                 "verilog/dv/my_test/my_test_tb.v"):
        assert (t / kept).is_file(), kept
    assert (t / "gds/user_project_wrapper.gds").read_bytes() == (d / "gds/user_project_wrapper.gds").read_bytes()
    assert (t / "verilog/rtl/user_defines.v").read_text() == "// my GPIO modes\n"
    assert (t / "verilog/dv/Makefile").read_text().startswith("PATTERNS = my_test\n")
    assert "user_proj_tests" not in (t / "verilog/dv/cocotb/cocotb_tests.py").read_text()
    assert "clk: 40\n" in (t / "verilog/dv/cocotb/design_info.yaml").read_text()
    rtl_inc = (t / "verilog/includes/includes.rtl.caravel_user_project").read_text()
    assert "rtl/mac/deps/dep.sv" in rtl_inc and "rtl/user_project_wrapper.v" in rtl_inc and "example" not in rtl_inc
    assert '`include "gl/mac.v"' in (t / "verilog/rtl/uprj_netlists.v").read_text()
    lvs = json.loads((t / "lvs/user_project_wrapper/lvs_config.json").read_text())
    assert lvs["LVS_VERILOG_FILES"] == ["$UPRJ_ROOT/verilog/gl/mac.v", "$UPRJ_ROOT/verilog/gl/$TOP_SOURCE.v"]
    cfg = json.loads((t / "openlane/user_project_wrapper/config.json").read_text())
    assert cfg["VERILOG_FILES"] == ["dir::../../verilog/rtl/defines.v", "dir::../../verilog/rtl/user_project_wrapper.v"]
    assert cfg["FP_DEF_TEMPLATE"] == "dir::fixed_dont_change/user_project_wrapper.def"
    assert cfg["SIGNOFF_SDC_FILE"] == "dir::signoff.sdc"
    mac = cfg["MACROS"]["mac"]
    assert mac["gds"] == ["dir::../../gds/mac.gds"] and mac["nl"] == ["dir::../../verilog/gl/mac.v"] and "pnl" not in mac
    assert mac["lib"]["max_ss_100C_1v60"] == "dir::../../lib/multicorner/mac__max_ss_100C_1v60.lib"
    assert "dir::macros" not in json.dumps(cfg) and str(tmp_path) not in json.dumps(cfg)
    rep = json.loads((d / "report.json").read_text())
    tree = rep["caravel_user_project"]
    assert tree["run"] == "20261205-161422-0007" and tree["macros"] == {"mac": "mac"} and tree["warnings"] == []
    assert tree["template"]["OPEN_PDKS_COMMIT_LVS"].startswith("6d4d1178")
    checks = {x["id"]: x["status"] for x in rep["checks"]}
    assert checks["cf_tree_run"] == "pass"
    sub = (d / "SUBMIT.md").read_text()
    assert "--magic-drc" in sub and "3e0e31dcce" in sub and "6d4d11780c" in sub and "cf push" in sub
