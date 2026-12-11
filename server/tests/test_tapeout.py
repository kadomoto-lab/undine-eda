"""Shuttle target checks (Tiny Tapeout SKY130 analog, wafer.space GF180MCU, ChipFoundry Caravel) and the submission bundle."""
import json
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import klayout.db as kdb  # noqa: E402
from undine.checks import tapeout  # noqa: E402
from undine.pdks.pdk import Pdk  # noqa: E402

PDK = Pdk(name="sky130A", family="sky130", version="x", root=Path("/nonexistent/sky130A"))
M4, M4L, M4P, M5, PRB, VIA3 = (71, 20), (71, 5), (71, 16), (72, 20), (235, 4), (70, 44)
UM = 1000
P = {"top_module": "tt_um_demo", "tiles": "1x2", "analog_pins": "1", "ua": "analog input"}


def tile(extra=None, vgnd_w=2.0, height=225.76, ua0=True, name="mycell"):
    """A conforming 1x2 tile: prBoundary, every template pin on met4, two power stripes, ua[0] wired to a pad ring."""
    tpl = tapeout.tt_template("1x2")
    ly = kdb.Layout()
    ly.dbu = 0.001
    top = ly.create_cell(name)
    m4, lab, pin = ly.layer(*M4), ly.layer(*M4L), ly.layer(*M4P)
    top.shapes(ly.layer(*PRB)).insert(kdb.Box(0, 0, tpl["die"][0], tpl["die"][1]))
    for p in tpl["pins"].values():
        top.shapes(m4).insert(kdb.Box(*p["rect"]))
        top.shapes(pin).insert(kdb.Box(*p["rect"]))

    def stripe(label, x, w):
        top.shapes(m4).insert(kdb.Box(int(x * UM), 5 * UM, int((x + w) * UM), int((height - 5) * UM)))
        top.shapes(pin).insert(kdb.Box(int(x * UM), 5 * UM, int((x + w) * UM), int((height - 5) * UM)))
        top.shapes(lab).insert(kdb.Text(label, kdb.Trans(int((x + w / 2) * UM), 100 * UM)))
    stripe("VGND", 100, vgnd_w)
    stripe("VDPWR", 110, 2.0)
    if ua0:                                           # ua[0] pad is 151.81..152.71 x 0..1: a met4 wire 0.2 um beside it
        top.shapes(m4).insert(kdb.Box(151400, 0, 151600, 20 * UM))
    if extra:
        extra(ly, top)
    return ly


def status(checks):
    return {c["id"]: c["status"] for c in checks}


def run(ly, **kw):
    return status(tapeout.run_checks(ly, "mycell", PDK, "tt-sky130-analog", {**P, **kw}))


def test_tt_checks_pass_and_fail():
    s = run(tile())
    assert all(s[k] == "pass" for k in ("tt_top", "tt_no_met5", "tt_boundary", "tt_cellnames", "tt_pins", "tt_power", "tt_overlap",
                                         "tt_analog", "tt_urpm", "dbu")), s
    assert s["tt_verilog"] == "manual"                                           # what cannot be verified is never "pass"
    assert run(tile(), top_module="demo")["tt_top"] == "fail"
    assert run(tile(extra=lambda l, t: t.shapes(l.layer(*M5)).insert(kdb.Box(0, 0, 1000, 1000))))["tt_no_met5"] == "fail"
    assert run(tile(vgnd_w=1.0))["tt_power"] == "fail"
    assert run(tile(height=225.76), tiles="1x2")["tt_boundary"] == "pass"
    assert run(tile(extra=lambda l, t: t.shapes(l.layer(*M4)).insert(kdb.Box(0, 0, 10 * UM, 300 * UM))))["tt_boundary"] == "fail"
    nob = tile()
    nob.cell("mycell").shapes(nob.layer(*PRB)).clear()
    assert run(nob)["tt_boundary"] == "fail"                                      # prBoundary 235/4 is required
    assert run(tile(ua0=False))["tt_analog"] == "fail"                            # declared but not wired
    assert run(tile(), analog_pins="0", ua="")["tt_analog"] == "fail"             # wired but not declared
    assert run(tile(), ua="")["tt_analog"] == "fail"                              # no description
    first = next(iter(tapeout.tt_template("1x2")["pins"].values()))["rect"]
    nopin = tile(extra=lambda l, t: None)
    reg = kdb.Region(nopin.cell("mycell").begin_shapes_rec(nopin.layer(*M4))) - kdb.Region(kdb.Box(*first))
    nopin.cell("mycell").shapes(nopin.layer(*M4)).clear()
    nopin.cell("mycell").shapes(nopin.layer(*M4)).insert(reg)
    assert run(nopin)["tt_pins"] == "fail"
    nop = tile()
    nop.cell("mycell").shapes(nop.layer(*M4P)).clear()                           # drawn on met4 but not on the pin purpose
    r = run(nop)
    assert r["tt_pins"] == "fail" and r["tt_power"] == "fail"
    try:
        tapeout.run_checks(tile(), "mycell", Pdk("gf180mcuD", "gf180mcu", "", Path("/x")), "tt-sky130-analog", {})
        raise AssertionError("wrong PDK accepted")
    except ValueError:
        pass


def _macro(ly, top):
    """A hardened macro placed in the tile: its own met4 straps (0.5 um, 20 um tall: no TT power stripe) labelled VGND
    and VPWR on met4.label and met4.pin, as LibreLane leaves them (labels not stripped), and a signal pin named like
    one of the tile's (clk)."""
    mac = ly.create_cell("dig_macro")
    for i, name in enumerate(("VGND", "VPWR", "VDPWR", "clk")):
        x = 20 * UM + i * 5 * UM
        for key in (M4, M4P):
            mac.shapes(ly.layer(*key)).insert(kdb.Box(x, 50 * UM, x + 500, 70 * UM))
        mac.shapes(ly.layer(*M4L)).insert(kdb.Text(name, kdb.Trans(x + 250, 60 * UM)))
    top.insert(kdb.CellInstArray(mac.cell_index(), kdb.Trans(0, 0)))


def test_tt_pins_are_the_top_cells_own_and_a_macros_labels_are_not():
    """TT's precheck reads the pins from the top cell's own polygons: a macro's VGND / VPWR straps are no power stripes
    of the tile (tt_power passes; the LEF has the tile's stripes only), and pin shapes drawn only inside a sub-cell are
    no pins."""
    ly = tile(extra=_macro)
    s = run(ly)
    assert s["tt_power"] == "pass" and s["tt_pins"] == "pass" and s["tt_overlap"] == "pass", s
    pins = tapeout.tt_pins(ly, ly.cell("mycell"), None)
    assert set(pins) == {"VGND", "VDPWR"} and len(pins["VGND"]) == 1 and pins["VGND"][0][0] == 100 * UM
    root = Path(tempfile.mkdtemp())
    try:
        r = tapeout.export_bundle(root, ly, "lib", "mycell", PDK, "tt-sky130-analog", P, "rev1")
        lef = (root / r["dir"] / "lef" / "tt_um_demo.lef").read_text()
        assert "PIN VPWR" not in lef and "RECT 20.000" not in lef and "RECT 30.000" not in lef
        assert lef.count("PIN clk\n") == 1 and "RECT 35.000" not in lef
        assert "RECT 100.000 5.000 102.000 220.760" in lef
    finally:
        shutil.rmtree(root)
    # the tile's pin purpose moved into a sub-cell: the precheck does not see it there
    moved = tile()
    top = moved.cell("mycell")
    sub = moved.create_cell("pins")
    sub.shapes(moved.layer(*M4P)).insert(top.shapes(moved.layer(*M4P)))
    top.shapes(moved.layer(*M4P)).clear()
    top.insert(kdb.CellInstArray(sub.cell_index(), kdb.Trans(0, 0)))
    r = run(moved)
    assert r["tt_pins"] == "fail" and r["tt_power"] == "fail"


def test_export_bundle_renames_top_and_writes_template_files():
    root = Path(tempfile.mkdtemp())
    ly = tile()
    r = tapeout.export_bundle(root, ly, "lib", "mycell", PDK, "tt-sky130-analog", P, "rev1")
    d = root / r["dir"]
    g = kdb.Layout()
    g.read(str(d / "gds" / "tt_um_demo.gds"))
    assert [c.name for c in g.top_cells()] == ["tt_um_demo"] and abs(g.dbu - 0.001) < 1e-12
    lef = (d / "lef" / "tt_um_demo.lef").read_text()
    assert "MACRO tt_um_demo" in lef and "SIZE 161.000 BY 225.760" in lef
    for pin in ("VGND", "VDPWR", "ua[0]", "ua[7]", "clk", "uio_oe[7]"):
        assert f"PIN {pin}\n" in lef, pin
    assert "USE GROUND" in lef and "USE POWER" in lef
    v = (d / "gds" / "tt_um_demo.v").read_text()
    assert "module tt_um_demo" in v and "VGND" in v and "VDPWR" in v and "ua" in v
    assert (d / "src" / "project.v").is_file() and (d / "docs" / "info.md").is_file()
    y = (d / "info.yaml").read_text()
    assert 'top_module:  "tt_um_demo"' in y and "analog_pins: 1" in y and 'ua[0]: "analog input"' in y and "yaml_version: 6" in y
    rep = json.loads((d / "report.json").read_text())
    assert rep["design_revision"] == "rev1" and rep["files"]["gds/tt_um_demo.gds"] and rep["checks"]
    assert "tt_um_demo.gds" in " ".join(zipfile.ZipFile(root / "tapeout" / "tt-sky130-analog" / r["zip"]).namelist())
    sub = (d / "SUBMIT.md").read_text()                     # what goes into the repository, what the template keeps
    assert "ttsky-analog-template" in sub and "`gds lef src docs info.yaml`" in sub and "`.github/`" in sub
    assert "precheck/precheck.py --gds <repository>/gds/tt_um_demo.gds" in sub and "yowasp-yosys" in sub and "1x2 tiles and\n   1 analog pin." in sub and rep["files"]["SUBMIT.md"]

    def vendor(d):
        (d / "vendor").mkdir()
        (d / "vendor" / "LICENSES.md").write_text("x")
        return {"entries": [], "pdk": None, "licenses": {"entries": []}}
    r = tapeout.export_bundle(root / "v", ly, "lib", "mycell", PDK, "tt-sky130-analog", P, "rev1", vendor=vendor)
    sub = (root / "v" / r["dir"] / "SUBMIT.md").read_text()
    assert "`gds lef src docs info.yaml vendor`" in sub and "licences and notices of the packages" in sub
    shutil.rmtree(root)


def _subcells(ly, top):
    """A package macro with a sub-cell of its own, a PDK standard cell and a generated PCell variant (meta information
    undine.pdks.pcell: KLayout writes context information for it unless told not to)."""
    m1 = ly.layer(68, 20)
    macro, own = ly.create_cell("ana_cdac8"), ly.create_cell("decap")
    own.shapes(m1).insert(kdb.Box(0, 0, 500, 500))
    own.shapes(ly.layer(68, 5)).insert(kdb.Text("TOP", kdb.Trans(100, 100)))
    macro.insert(kdb.CellInstArray(own.cell_index(), kdb.Trans(1000, 0)))
    std = ly.create_cell("sky130_fd_sc_hd__diode_2")
    std.shapes(m1).insert(kdb.Box(0, 0, 300, 300))
    pc = ly.create_cell("sky130_fd_pr__nfet_01v8_w1_l0p15_3f2a1c")
    pc.shapes(ly.layer(66, 20)).insert(kdb.Box(0, 0, 150, 1000))
    pc.add_meta_info(kdb.LayoutMetaInfo("undine.pdks.pcell", json.dumps({"pcell": "nfet_01v8", "params": {}}), None, True))
    macro.insert(kdb.CellInstArray(pc.cell_index(), kdb.Trans(3000, 0)))
    for c, x in ((macro, 20), (std, 60)):
        top.insert(kdb.CellInstArray(c.cell_index(), kdb.Trans(x * UM, 50 * UM)))


def test_export_writes_one_top_cell_and_prefixes_the_designs_own_sub_cells(monkeypatch):
    """The GDS has exactly one top cell as gdstk (TT's precheck) reads it: no KLayout $$$CONTEXT_INFO$$$, which a
    PCell variant's meta information brings and which made the precheck fail "GDS top level not unique" while the
    KLayout-read tt_top passed. The design's own sub-cells are <top>__<name> in the GDS only, geometry unchanged."""
    ly = tile(extra=_subcells)
    root = Path(tempfile.mkdtemp())
    try:
        plain = root / "plain.gds"                                  # what the export wrote before: KLayout's defaults
        sub, _, _ = tapeout.tt_submitted(ly, "mycell", "tt_um_demo", PDK)
        sub.write(str(plain))
        assert sorted(tapeout.gds_top_cells(plain)) == ["$$$CONTEXT_INFO$$$", "tt_um_demo"]
        r = tapeout.export_bundle(root, ly, "lib", "mycell", PDK, "tt-sky130-analog", P, "rev1")
        d = root / r["dir"]
        gds = d / "gds" / "tt_um_demo.gds"
        assert tapeout.gds_top_cells(gds) == ["tt_um_demo"] and b"CONTEXT_INFO" not in gds.read_bytes()
        g = kdb.Layout()
        g.read(str(gds))
        names = {c.name for c in g.each_cell()}
        assert {"tt_um_demo__ana_cdac8", "tt_um_demo__decap", "sky130_fd_sc_hd__diode_2",
                "sky130_fd_pr__nfet_01v8_w1_l0p15_3f2a1c"} <= names and not names & {"ana_cdac8", "decap"}
        rep = json.loads((d / "report.json").read_text())
        assert rep["renamed_cells"] == {"ana_cdac8": "tt_um_demo__ana_cdac8", "decap": "tt_um_demo__decap"}
        chk = {c["id"]: c for c in rep["checks"]}
        assert chk["gds_written"]["status"] == "pass" and "2 sub-cells renamed" in chk["gds_written"]["detail"], chk
        assert ly.cell("ana_cdac8") is not None and ly.cell("tt_um_demo__ana_cdac8") is None     # the library keeps its names
        assert run(ly)["tt_top"] == "pass"
        # a writer that keeps the context cell again: the export refuses instead of writing it
        monkeypatch.setattr(tapeout, "gds_options", lambda: kdb.SaveLayoutOptions())
        with pytest.raises(ValueError, match=r"top cells of the file: .*CONTEXT_INFO"):
            tapeout.export_bundle(root / "again", ly, "lib", "mycell", PDK, "tt-sky130-analog", P, "rev1")
        assert not any((root / "again" / "tapeout" / "tt-sky130-analog").iterdir())
        assert run(ly)["tt_top"] == "fail"                         # and the TT check sees the second top cell
    finally:
        shutil.rmtree(root)


def test_tt_checks_use_library_names_and_cellnames_the_submitted_ones():
    """The TT checks run on the library's cell names (their details name cells the user can find); `cellnames` looks
    at the names the GDS carries: the <top>__ prefix does not count towards its 32-character note, and an own cell
    that keeps its generic name because <top>__<name> is already a cell warns."""
    def extra(ly, top):
        _subcells(ly, top)
        c = ly.create_cell("a_macro_name_of_thirty_chars_x")                  # 30 characters, 42 with the prefix
        c.shapes(ly.layer(68, 20)).insert(kdb.Box(0, 0, 400, 400))
        top.insert(kdb.CellInstArray(c.cell_index(), kdb.Trans(90 * UM, 50 * UM)))
    ly = tile(extra=extra)
    c = {x["id"]: x for x in tapeout.run_checks(ly, "mycell", PDK, "tt-sky130-analog", P)}
    # the PCell variant's own name is 39 characters; the prefixed macro's is not counted
    assert c["cellnames"]["status"] == "warn" and c["cellnames"]["detail"].startswith("1 names longer than 32") \
        and "3 sub-cells are named tt_um_demo__<name>" in c["cellnames"]["detail"], c
    ly.create_cell("tt_um_demo__decap")                                      # taken: decap keeps its name in the GDS
    c = {x["id"]: x for x in tapeout.run_checks(ly, "mycell", PDK, "tt-sky130-analog", P)}
    assert c["cellnames"]["status"] == "warn" and c["cellnames"]["detail"].endswith("already a cell: decap"), c
    assert tapeout.tt_cell_names(ly, "mycell", "tt_um_demo", PDK) == {
        "ana_cdac8": "tt_um_demo__ana_cdac8", "a_macro_name_of_thirty_chars_x": "tt_um_demo__a_macro_name_of_thirty_chars_x"}


def test_gds_check_finds_changed_geometry():
    ly = tile(extra=_subcells)
    root = Path(tempfile.mkdtemp())
    try:
        new, nc, renamed = tapeout.tt_submitted(ly, "mycell", "tt_um_demo", PDK)
        f = root / "t.gds"
        new.write(str(f), tapeout.gds_options())
        assert tapeout.gds_check(f, "tt_um_demo", ly, "mycell", renamed).status == "pass"
        new.cell("tt_um_demo__decap").shapes(new.layer(68, 20)).insert(kdb.Box(0, 0, 900, 10))
        new.write(str(f), tapeout.gds_options())
        c = tapeout.gds_check(f, "tt_um_demo", ly, "mycell", renamed)
        assert c.status == "fail" and "68/20" in c.detail
    finally:
        shutil.rmtree(root)


def test_export_writes_digital_pins_clock_and_language():
    root = Path(tempfile.mkdtemp())
    params = {**P, "ui": "start, , mode", "uo": {"0": "dout[0]", "7": "dout[7] | msb"}, "uio[2]": "done",
              "clock_hz": "50000000", "language": "Verilog"}
    r = tapeout.export_bundle(root, tile(), "lib", "mycell", PDK, "tt-sky130-analog", params)
    d = root / r["dir"]
    y = (d / "info.yaml").read_text()
    assert 'language:     "Verilog"' in y and "clock_hz:     50000000" in y and "uses_vapwr: false" in y
    assert 'ui[0]: "start"' in y and 'ui[1]: ""' in y and 'ui[2]: "mode"' in y and 'ui[7]: ""' in y
    assert 'uo[0]: "dout[0]"' in y and 'uo[7]: "dout[7] | msb"' in y and 'uio[2]: "done"' in y and 'ua[0]: "analog input"' in y
    assert "ua[5]:" in y and "uio[7]:" in y
    md = (d / "docs" / "info.md").read_text()
    assert "| ui[0] | start |" in md and "| uo[7] | dout[7] \\| msb |" in md and "| uio[2] | done |" in md
    assert "| ua[0] | analog input |" in md and "ui[1]" not in md and "50 MHz" in md
    shutil.rmtree(root)
    root = Path(tempfile.mkdtemp())                                              # the defaults: an analog tile, no clock
    d = root / tapeout.export_bundle(root, tile(), "lib", "mycell", PDK, "tt-sky130-analog", P)["dir"]
    y = (d / "info.yaml").read_text()
    assert 'language:     "Analog"' in y and "clock_hz:     0" in y and 'uo[3]: ""' in y
    assert "does not use `clk`" in (d / "docs" / "info.md").read_text()
    shutil.rmtree(root)
    root = Path(tempfile.mkdtemp())                       # ua past analog_pins, a slow clock, text that YAML must read back
    params = {**P, "ua": "analog input, not wired", "uo": ["ends in \\|", "\u65e5\u672c\u8a9e"], "clock_hz": 32768}
    d = root / tapeout.export_bundle(root, tile(), "lib", "mycell", PDK, "tt-sky130-analog", params)["dir"]
    md = (d / "docs" / "info.md").read_text()
    assert "| ua[0] | analog input |" in md and "not wired" not in md and "ua[1]" not in md
    assert "32768 Hz (32.768 kHz)" in md and "MHz" not in md and "| uo[0] | ends in \\\\\\| |" in md
    yaml = pytest.importorskip("yaml")
    y = yaml.safe_load((d / "info.yaml").read_text())
    assert y["pinout"]["uo[0]"] == "ends in \\|" and y["pinout"]["uo[1]"] == "\u65e5\u672c\u8a9e"
    assert y["pinout"]["ua[1]"] == "" and y["project"]["clock_hz"] == 32768
    shutil.rmtree(root)
    md = tapeout._info_md(0, {**tapeout.tt_info({}), "clock_hz": 1}, "")
    assert "at 1 Hz." in md and "e-06" not in md


def test_tt_info_refuses_bad_pins_clock_and_language():
    info = tapeout.tt_info({"uo": ["a", None, "c"], "ui": {3: "x", "ui[4]": "y"}, "clock_hz": 1000.0, "language": " "})
    assert info["uo"][:3] == ["a", "", "c"] and info["ui"][3:5] == ["x", "y"] and info["clock_hz"] == 1000
    assert info["language"] == "Analog" and len(info["uio"]) == 8 and len(info["ua"]) == 6
    bad = [({"uo": ",".join("abcdefghi")}, "only 8 pins"), ({"ua": "a,b,c,d,e,f,g"}, "only 6 pins"),
           ({"uo": list("abcdefghi")}, "only 8 pins"), ({"uo": {"8": "x"}}, "uo[0] to uo[7]"),
           ({"uio": {"-1": "x"}}, "does not exist"), ({"ui": {"uo[1]": "x"}}, "does not exist"),
           ({"uo[9]": "x"}, "does not exist"), ({"uo": "a", "uo[1]": "b"}, "given twice"),
           ({"uo": {"3": "a", "uo[3]": "b"}}, "twice"),
           ({"uo": 5}, "must be text"), ({"uo": [1]}, "must be text"), ({"uo": "a\nb"}, "one line"),
           ({"ui": "x" * 201}, "200 at most"), ({"clock_hz": "50 MHz"}, "whole number"),
           ({"clock_hz": -1}, "from 0 to"), ({"clock_hz": True}, "whole number"), ({"clock_hz": 2.5}, "whole number"),
           ({"language": "x" * 65}, "64 at most"), ({"language": ["Verilog"]}, "must be text"),
           ({"uses_vapwr": "true"}, "1.8 V"), ({"language": "wokwi"}, "Wokwi"),
           ({"uo": "a\x86b"}, "one line"), ({"uo": ["a\x85b"]}, "one line"), ({"ui": {"0": "a\u2028b"}}, "one line"),
           ({"uio[1]": "a\u2029b"}, "one line"), ({"language": "Ver\x9bilog"}, "one line"),
           ({"uo": "a,b,c,d,e,f,g,h,i,"}, "only 8 pins")]
    ok = tapeout.tt_info({"uo": "a,b,c,d,e,f,g,h,", "ua": "x, y, z, p, q, r, ,", "ui": "\u00e9t\u00e9 \u65e5\u672c \u00a0x"})
    assert ok["uo"] == list("abcdefgh") and ok["ua"] == list("xyzpqr")               # a trailing comma names no pin
    assert ok["ui"][0] == "\u00e9t\u00e9 \u65e5\u672c \u00a0x"                    # printable non-ASCII text is kept
    for params, msg in bad:
        try:
            tapeout.tt_info(params)
            raise AssertionError(f"accepted {params}")
        except ValueError as e:
            assert msg in str(e), (params, str(e))
    try:                                                                         # the checks refuse them too, before an export
        run(tile(), uo="a,b,c,d,e,f,g,h,i")
        raise AssertionError("nine uo descriptions accepted")
    except ValueError as e:
        assert "uo" in str(e)


def test_analog_pins_must_be_a_number_and_blank_means_wired():
    assert run(tile(), analog_pins="")["tt_analog"] == "pass"                      # one ua pin is wired
    try:
        run(tile(), analog_pins="test input, tete output")
        raise AssertionError("text accepted as a pin count")
    except ValueError as e:
        assert "number" in str(e)


def test_flatten_spice_inlines_subcircuits_and_keeps_element_letters():
    from undine.schematics import schematic
    txt = (".subckt top a y vdd gnd\nx1 a y vdd gnd inv\n.ends\n"
           ".subckt inv A Y VDD VSS\nM1 Y A VDD VDD pfet L=0.15 W=2\nM2 Y A VSS VSS nfet L=0.15 W=1\nR1 Y n1 1k\n.ends\n.end\n")
    out = schematic.flatten_spice(txt, "top").splitlines()
    assert out[0] == ".subckt top a y vdd gnd" and "M1.x1 y a vdd vdd pfet L=0.15 W=2" in out and "M2.x1 y a gnd gnd nfet L=0.15 W=1" in out
    assert "R1.x1 y x1.n1 1k" in out                                              # internal nets are made unique per instance


def test_flatten_spice_renames_every_node_of_a_multi_terminal_element():
    # a 3-terminal poly resistor's bulk, a diode's and a capacitor's nodes are the tokens before the model / value;
    # a fixed count of 2 left the resistor's bulk as the subcircuit's own VSS instead of the parent's net
    from undine.schematics import schematic
    txt = (".subckt top a b gnd\nx1 a b gnd res\n.ends\n"
           ".subckt res P M VSS\nR1 P M VSS sky130_fd_pr__res_xhigh_po_1p41 L=10 W=1.41 m=1\n"
           "R2 P n1 2k\nR3 n1 M r=1k\nC1 P M VSS sky130_fd_pr__cap_mim_m3_1 W=5 L=5\nC2 n1 VSS 1p m=2\n"
           "D1 VSS P sky130_fd_pr__diode_pw2nd_05v5 area=0.4347 pj=2.64\nL1 P n1 1n\n"
           "Q1 VSS VSS P sky130_fd_pr__pnp_05v5_W0p68L0p68 m=1\nQ2 M P VSS VSS npn_sub area=1\n"
           # a value before the model, a positional area, an expression with spaces: what a fixed count got right
           "R4 P M 1k rpoly l=2 w=1\nC3 P M 1p cmod\nD2 P M dmod 2\nQ3 M P VSS qmod 2\nR5 P M { 2 * k }\n"
           "R6 P M '1k * 2'\n.ends\n.end\n")
    out = schematic.flatten_spice(txt, "top").splitlines()
    assert "R1.x1 a b gnd sky130_fd_pr__res_xhigh_po_1p41 L=10 W=1.41 m=1" in out
    assert "R2.x1 a x1.n1 2k" in out and "R3.x1 x1.n1 b r=1k" in out
    assert "C1.x1 a b gnd sky130_fd_pr__cap_mim_m3_1 W=5 L=5" in out and "C2.x1 x1.n1 gnd 1p m=2" in out
    assert "D1.x1 gnd a sky130_fd_pr__diode_pw2nd_05v5 area=0.4347 pj=2.64" in out and "L1.x1 a x1.n1 1n" in out
    assert "Q1.x1 gnd gnd a sky130_fd_pr__pnp_05v5_W0p68L0p68 m=1" in out and "Q2.x1 b a gnd gnd npn_sub area=1" in out
    assert "R4.x1 a b 1k rpoly l=2 w=1" in out and "C3.x1 a b 1p cmod" in out and "D2.x1 a b dmod 2" in out
    assert "Q3.x1 b a gnd qmod 2" in out and "R5.x1 a b { 2 * k }" in out and "R6.x1 a b '1k * 2'" in out


def test_generic_zero_area_and_dbu():
    ly = kdb.Layout()
    ly.dbu = 0.005
    c = ly.create_cell("t")
    c.shapes(ly.layer(68, 20)).insert(kdb.Box(0, 0, 100, 100))
    c.shapes(ly.layer(68, 20)).insert(kdb.Box(0, 0, 0, 50))
    s = status(tapeout.run_checks(ly, "t", PDK, "generic-layout", {}))
    assert s["dbu"] == "fail" and s["zero_area"] == "fail" and s["origin"] == "pass"



# ----------------------------------------------------------------------------------- wafer.space

GF = Pdk(name="gf180mcuD", family="gf180mcu", version="792ef67037d74c8c51811eab3ce23cf793491296", root=Path("/nonexistent/gf180mcuD"))


def die(slot="0p5x0p5", size=None, ring=True, fill=0.5, extra=None):
    """A die of the slot's size at the origin: seal ring marker, COMP / Poly2 / Metal1-5 covering `fill` of it (half
    of the metal as dummy fill, datatype 4)."""
    w, h = size or tapeout.ws_slot_size(slot)
    ly = kdb.Layout()
    ly.dbu = 0.001
    top = ly.create_cell("chip_top")
    W, H = int(w * UM), int(h * UM)
    if ring:
        top.shapes(ly.layer(167, 5)).insert(kdb.Box(0, 0, W, H))
    band = int(H * fill)
    for layer in (22, 30, 34, 36, 42, 46, 81):
        top.shapes(ly.layer(layer, 0)).insert(kdb.Box(0, 0, W // 2, band))
        top.shapes(ly.layer(layer, 4 if layer != 22 else 0)).insert(kdb.Box(W // 2, 0, W, band))
    if extra:
        extra(ly, top)
    return ly


def ws(ly, pdk=GF, **params):
    return status(tapeout.run_checks(ly, "chip_top", pdk, "wafer-space-gf180", {"slot": "0p5x0p5", "cob": "no", **params}))


def test_wafer_space_die_checks():
    assert tapeout.ws_slot_size("1x1") == (3932, 5122) and tapeout.ws_slot_size("0p5x1") == (1936, 5122)
    assert tapeout.ws_slot_size("1x0p5") == (3932, 2531)                         # the saw street between the halves
    s = ws(die())
    assert all(s[k] == "pass" for k in ("ws_pdk", "ws_origin", "ws_5lm", "ws_seal_ring", "ws_slot", "ws_density", "dbu")), s
    assert "origin" not in s and "ws_id_cells" not in s                         # the stricter origin; no CoB, no ID cells
    assert ws(die(), slot="1x1")["ws_slot"] == "fail"
    assert ws(die(size=(1936, 2530)))["ws_slot"] == "fail"
    assert ws(die(ring=False))["ws_seal_ring"] == "fail"
    assert ws(die(fill=0.2))["ws_density"] == "fail"                            # 20% metal
    assert ws(die(fill=0.8))["ws_density"] == "fail"                            # 80% COMP is too much
    assert ws(die(extra=lambda l, t: t.shapes(l.layer(53, 0)).insert(kdb.Box(0, 0, 1000, 1000))))["ws_5lm"] == "fail"
    assert ws(die(extra=lambda l, t: t.shapes(l.layer(22, 0)).insert(kdb.Box(-1000, 0, 0, 1000))))["ws_origin"] == "fail"
    old = Pdk(name="gf180mcuD", family="gf180mcu", version="78b7bc32", root=GF.root)
    assert ws(die(), pdk=old)["ws_pdk"] == "warn"
    assert ws(die(), pdk=Pdk(name="gf180mcuC", family="gf180mcu", version=GF.version, root=GF.root))["ws_pdk"] == "fail"


def test_wafer_space_chip_on_board_needs_the_id_cells_in_place():
    w, h = tapeout.ws_slot_size("0p5x0p5")
    boxes = tapeout.ws_id_boxes(w, h)

    def place(ly, top, skip=None, shift=0):
        for name, (x1, y1, x2, y2) in boxes.items():
            if name == skip:
                continue
            c = ly.create_cell(name)
            c.shapes(ly.layer(34, 0)).insert(kdb.Box(0, 0, int((x2 - x1) * UM), int((y2 - y1) * UM)))
            top.insert(kdb.CellInstArray(c.cell_index(), kdb.Trans(int(x1 * UM) + shift, int(y1 * UM))))
    s = ws(die(extra=place), cob="yes")
    assert s["ws_id_cells"] == "pass" and s["ws_pad_mask"] == "manual"
    assert ws(die(extra=lambda l, t: place(l, t, skip="gf180mcu_ws_ip__marker")), cob="yes")["ws_id_cells"] == "fail"
    assert ws(die(extra=lambda l, t: place(l, t, shift=1000)), cob="yes")["ws_id_cells"] == "fail"


def test_wafer_space_bundle_says_how_to_submit():
    root = Path(tempfile.mkdtemp())
    r = tapeout.export_bundle(root, die(), "lib", "chip_top", GF, "wafer-space-gf180", {"slot": "0p5x0p5", "cob": "no"})
    d = root / r["dir"]
    sub = (d / "SUBMIT.md").read_text()
    assert "precheck.py --input gds/chip_top.gds --top chip_top --slot 0p5x0p5" in sub and "--cob" not in sub
    assert sorted(r["files"]) == ["SUBMIT.md", "gds/chip_top.gds", "report.json"]
    assert json.loads((d / "report.json").read_text())["files"]["SUBMIT.md"]
    shutil.rmtree(root)


# ----------------------------------------------------------------------------------- ChipFoundry

def wrapper(content=True, edge=None, name="user_project_wrapper", dbu=0.001):
    """A stand-in for Caravel's empty wrapper: a met4 / met5 ring outside the user area, a met2 pin stub crossing the
    bottom edge and a met3 one on the left, the prBoundary; with `content` a met1 block inside."""
    ly = kdb.Layout()
    ly.dbu = dbu
    top = ly.create_cell(name)
    u = lambda *v: kdb.DBox(*v)
    top.shapes(ly.layer(71, 20)).insert(u(-10.03, -4.67, -6.93, 3524.67))                 # vertical ring sides on met4
    top.shapes(ly.layer(71, 20)).insert(u(2926.93, -4.67, 2930.03, 3524.67))
    top.shapes(ly.layer(72, 20)).insert(u(-10.03, -4.67, 2930.03, -1.57))                  # horizontal ones on met5
    top.shapes(ly.layer(72, 20)).insert(u(-10.03, 3521.57, 2930.03, 3524.67))
    top.shapes(ly.layer(69, 20)).insert(u(100, -4.8, 100.56, 2.4))                         # io pin stubs
    top.shapes(ly.layer(69, 16)).insert(u(100, -4.8, 100.56, 2.4))
    top.shapes(ly.layer(69, 5)).insert(kdb.DText("io_in[0]", 100.28, -1))
    top.shapes(ly.layer(70, 20)).insert(u(-4.8, 1000, 2.4, 1001.2))
    top.shapes(ly.layer(235, 4)).insert(u(0, 0, 2920, 3520))
    if content:
        top.shapes(ly.layer(68, 20)).insert(u(500, 500, 1500, 1500))
    if edge:
        edge(ly, top)
    return ly


def cf(ly, cell="user_project_wrapper", golden=None, **params):
    return status(tapeout.run_checks(ly, cell, PDK, "chipfoundry-caravel", {"wrapper": "digital", **params}, golden))


def test_chipfoundry_checks_and_the_edge_xor():
    root = Path(tempfile.mkdtemp())
    golden = root / "user_project_wrapper_empty.gds.gz"
    wrapper(content=False, dbu=0.0005).write(str(golden))                                  # another dbu, compressed
    s = cf(wrapper(name="mydesign"), "mydesign", golden)                                  # renamed to the wrapper name
    assert all(s[k] == "pass" for k in ("cf_cellnames", "cf_prboundary", "cf_extent", "cf_xor", "dbu")), s
    assert s["cf_gpio"] == s["cf_oeb"] == "manual" and "cf_pdk" not in s
    assert "origin" not in s                                                              # the rings sit below 0,0
    assert cf(wrapper())["cf_xor"] == "manual"                                            # without the golden file
    strap = lambda l, t: t.shapes(l.layer(72, 20)).insert(kdb.DBox(-30, 200, 2950, 203.1))  # met5 strap into the side rings
    assert cf(wrapper(edge=strap), golden=golden)["cf_xor"] == "pass"
    # Magic's `erase metal5` / `erase metal4` in erase_box.tcl also takes the contacts on that metal: the via4 where
    # a met5 strap meets a side ring, and via3 / via4 under a met4 strap at the top / bottom; a via3 at a side stays
    def vias(l, t, v3_side=False):
        t.shapes(l.layer(72, 20)).insert(kdb.DBox(-30, 200, 2950, 203.1))
        t.shapes(l.layer(71, 44)).insert(kdb.DBox(-9.5, 201, -8.7, 201.8))                   # strap to the met4 side ring
        t.shapes(l.layer(71, 20)).insert(kdb.DBox(300, -30, 303.1, 3550))                    # a met4 strap into both ends
        t.shapes(l.layer(71, 44)).insert(kdb.DBox(301, -4, 301.8, -3.2))                     # to the met5 bottom ring
        t.shapes(l.layer(70, 44)).insert(kdb.DBox(301, 3531, 301.2, 3531.2))                  # a via3 under it at the top
        if v3_side:
            t.shapes(l.layer(70, 44)).insert(kdb.DBox(-9.5, 1000.2, -9.3, 1000.4))           # met3 stub to the side ring
    assert cf(wrapper(edge=vias), golden=golden)["cf_xor"] == "pass"
    side = next(c for c in tapeout.run_checks(wrapper(edge=lambda l, t: vias(l, t, True)), "user_project_wrapper", PDK,
                                              "chipfoundry-caravel", {"wrapper": "digital"}, golden) if c["id"] == "cf_xor")
    assert side["status"] == "fail" and "70/44: 1" in side["detail"] and "71/44" not in side["detail"]
    moved = lambda l, t: t.shapes(l.layer(69, 20)).insert(kdb.DBox(200, -4.8, 200.56, 2.4))
    r = tapeout.run_checks(wrapper(edge=moved), "user_project_wrapper", PDK, "chipfoundry-caravel", {"wrapper": "digital"}, golden)
    x = next(c for c in r if c["id"] == "cf_xor")
    assert x["status"] == "fail" and "69/20: 1" in x["detail"]
    far = lambda l, t: t.shapes(l.layer(68, 20)).insert(kdb.DBox(-100, 0, -50, 10))
    assert cf(wrapper(edge=far))["cf_extent"] == "fail"
    assert cf(wrapper(edge=lambda l, t: l.clear_layer(l.find_layer(235, 4))))["cf_prboundary"] == "fail"
    child = lambda l, t: t.insert(kdb.CellInstArray(l.create_cell("a#b").cell_index(), kdb.Trans()))
    assert cf(wrapper(edge=child))["cf_cellnames"] == "fail"
    other = Pdk(name="sky130C", family="sky130", version="", root=PDK.root)                 # a sky130 cf-precheck does not take
    assert status(tapeout.run_checks(wrapper(), "user_project_wrapper", other, "chipfoundry-caravel", {}))["cf_pdk"] == "fail"
    b = tapeout.export_bundle(root, wrapper(name="mydesign"), "lib", "mydesign", PDK, "chipfoundry-caravel",
                              {"wrapper": "analog"}, golden=None)
    assert "gds/user_analog_project_wrapper.gds" in b["files"]
    assert "cf push" in (root / b["dir"] / "SUBMIT.md").read_text()
    shutil.rmtree(root)


def test_the_golden_wrapper_is_read_only_from_allowed_directories():
    from fastapi.testclient import TestClient
    from undine.server.api import Server, create_app
    root = Path(tempfile.mkdtemp())
    srv = Server(root / "projects", {}, [root / "refs"])
    srv.store.create("p").create_library("l")
    (root / "refs").mkdir()
    wrapper(content=False).write(str(root / "refs" / "empty.gds"))
    wrapper().write(str(root / "w.gds"))
    srv.db("p", "l").import_oas(root / "w.gds")
    c = TestClient(create_app(srv, None))
    url = "/api/p/p/l/l/tapeout/user_project_wrapper/check"
    body = lambda g: {"target": "generic-layout", "params": {"golden_gds": g}}
    assert c.post(url, json=body(str(root / "w.gds"))).status_code == 403              # outside --import-root
    assert c.post(url, json=body(str(root / "refs" / "none.gds"))).status_code == 404
    assert c.post(url, json=body(str(root / "refs" / "empty.gds"))).status_code == 200
    shutil.rmtree(root)


def test_export_api_takes_pin_lists_and_refuses_bad_params_with_400(monkeypatch):
    from fastapi.testclient import TestClient
    from undine.server.api import Server, create_app
    from undine.store.project import Project
    monkeypatch.setattr(Project, "pdk", property(lambda self: PDK))
    root = Path(tempfile.mkdtemp())
    srv = Server(root / "projects", {}, [])
    srv.store.create("p").create_library("l")
    tile().write(str(root / "t.gds"))
    srv.db("p", "l").import_oas(root / "t.gds")
    c = TestClient(create_app(srv, None))
    url = "/api/p/p/l/l/tapeout/mycell/"
    pins = {**P, "ui": ["start"], "uo": {"3": "lock"}, "clock_hz": 12000000, "allow_fail": True}
    bad = {**P, "uio": {"8": "x"}}
    r = c.post(url + "check", json={"target": "tt-sky130-analog", "params": bad})
    assert r.status_code == 400 and "uio[0] to uio[7]" in r.json()["detail"]
    assert c.post(url + "export", json={"target": "tt-sky130-analog", "params": {**P, "clock_hz": "fast"}}).status_code == 400
    r = c.post(url + "export", json={"target": "tt-sky130-analog", "params": pins})
    assert r.status_code == 200, r.text
    y = (srv.project("p").path / r.json()["dir"] / "info.yaml").read_text()
    assert 'ui[0]: "start"' in y and 'uo[3]: "lock"' in y and "clock_hz:     12000000" in y
    shutil.rmtree(root)


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f()
            print("ok", n)


def test_export_bundle_refuses_a_top_name_that_leaves_the_tapeout_directory():
    """top_module comes from the request, and allow_fail lets it past the tt_top check: it must not name a path."""
    root = Path(tempfile.mkdtemp())
    outside = root.parent / f"{root.name}-outside"
    for bad in (f"../../../{outside.name}/x", "a/b", ".hidden", "-x", " .. "):
        try:
            tapeout.export_bundle(root, tile(), "lib", "mycell", PDK, "tt-sky130-analog", {**P, "top_module": bad})
        except ValueError as e:
            assert "names the bundle's directory" in str(e), bad
        else:
            raise AssertionError(f"exported with top_module {bad!r}")
    assert not outside.exists() and not (root / "tapeout").exists()


DATASHEET = """## How it works

An inverter. ![layout](img/tile.png) ![logo](https://example.org/x.png) ![gone](missing.png)

## How to test

Drive ua[0], watch ua[1].

## External hardware

None.
"""


def _with_datasheet(root: Path, text: str = DATASHEET, name: str = "info.md") -> Path:
    """A project directory with libs/lib/<name> and the image it shows (each export in a project of its own: two
    bundles of one top in the same second would share a directory)."""
    lib = root / "libs" / "lib"
    (lib / "img").mkdir(parents=True)
    (lib / name).write_text(text)
    (lib / "img" / "tile.png").write_bytes(b"\x89PNG fake")
    return root


def test_export_takes_a_librarys_datasheet_as_docs_info_md(tmp_path):
    """docs=: a Markdown file of the project becomes docs/info.md (in place of the page to complete), with the images
    it shows below its folder; what it lacks or shows that is not there warns (tt_docs); SUBMIT.md names it."""
    proj = _with_datasheet(tmp_path / "a")
    r = tapeout.export_bundle(proj, tile(), "lib", "mycell", PDK, "tt-sky130-analog", {**P, "docs": "libs/lib/info.md"})
    d = proj / r["dir"]
    assert (d / "docs" / "info.md").read_text() == DATASHEET
    assert (d / "docs" / "img" / "tile.png").read_bytes() == b"\x89PNG fake" and "docs/img/tile.png" in r["files"]
    rep = json.loads((d / "report.json").read_text())
    assert rep["files"]["docs/img/tile.png"] and rep["params"]["docs"] == "libs/lib/info.md"
    c = next(x for x in r["checks"] if x["id"] == "tt_docs")
    assert c["status"] == "warn" and "from libs/lib/info.md; with 1 image" in c["detail"] and "missing.png" in c["detail"]
    sub = (d / "SUBMIT.md").read_text()
    assert "`docs/info.md` is `libs/lib/info.md` of the project" in sub and "Complete `docs/info.md`" not in sub
    # every section, every image there: pass (the path's spaces around it do not count)
    proj = _with_datasheet(tmp_path / "b", DATASHEET.replace(" ![gone](missing.png)", ""))
    r = tapeout.export_bundle(proj, tile(), "lib", "mycell", PDK, "tt-sky130-analog", {**P, "docs": " libs/lib/info.md "})
    assert next(x for x in r["checks"] if x["id"] == "tt_docs")["status"] == "pass"
    # a section missing warns by name
    proj = _with_datasheet(tmp_path / "c", "## How it works\n\nIt inverts.\n", "short.md")
    r = tapeout.export_bundle(proj, tile(), "lib", "mycell", PDK, "tt-sky130-analog", {**P, "docs": "libs/lib/short.md"})
    c = next(x for x in r["checks"] if x["id"] == "tt_docs")
    assert c["status"] == "warn" and "'How to test', 'External hardware'" in c["detail"]
    # blank: the page to complete, no tt_docs check, SUBMIT.md says to complete it
    proj = _with_datasheet(tmp_path / "d")
    r = tapeout.export_bundle(proj, tile(), "lib", "mycell", PDK, "tt-sky130-analog", {**P, "docs": ""})
    assert "Describe the circuit." in (proj / r["dir"] / "docs" / "info.md").read_text()
    assert not any(x["id"] == "tt_docs" for x in r["checks"])
    assert "Complete `docs/info.md`" in (proj / r["dir"] / "SUBMIT.md").read_text()


def test_export_refuses_docs_outside_the_project_or_not_markdown(tmp_path):
    proj = tmp_path / "p"
    (proj / "libs").mkdir(parents=True)
    (tmp_path / "outside.md").write_text("## How it works\n")
    (proj / "libs" / "notes.txt").write_text("x")
    (proj / "libs" / "big.md").write_text("x" * (tapeout.TT_DOCS_MAX + 1))
    (proj / "libs" / "bin.md").write_bytes(b"\xff\xfe\x00")
    for docs, why in (("../outside.md", "not a file of the project"), (str(tmp_path / "outside.md"), "not a file of the project"),
                      ("libs/none.md", "no such file"), ("libs/notes.txt", "not a Markdown file"),
                      ("libs/big.md", "larger than"), ("libs/bin.md", "not UTF-8"), (["x"], "not list")):
        with pytest.raises(ValueError, match=why):
            tapeout.export_bundle(proj, tile(), "lib", "mycell", PDK, "tt-sky130-analog", {**P, "docs": docs})
    assert not (proj / "tapeout").exists()                   # refused before any bundle is written
    # a link that climbs out of the datasheet's folder is not copied, and says so
    (proj / "libs" / "lib").mkdir()
    (proj / "libs" / "lib" / "info.md").write_text(DATASHEET.replace("img/tile.png", "../notes.txt"))
    r = tapeout.export_bundle(proj, tile(), "lib", "mycell", PDK, "tt-sky130-analog", {**P, "docs": "libs/lib/info.md"})
    c = next(x for x in r["checks"] if x["id"] == "tt_docs")
    assert "../notes.txt" in c["detail"] and not (proj / r["dir"] / "notes.txt").exists()


def test_docs_images_by_reference_and_html_go_along_too(tmp_path):
    """tt_docs takes the images a datasheet shows by reference (`![..][ref]`, `![ref][]`) and as HTML (`<img src>`),
    not only inline ones; one that is no file warns as an inline one does."""
    text = ("## How it works\n\n![Tile][tile]\n\n![wave][]\n\n<img src=\"img/b.png\" width=300>\n"
            "<IMG alt='x' SRC='img/gone.png'>\n\n## How to test\n\n## External hardware\n\nNone.\n\n"
            "[tile]: img/tile.png\n[Wave]: <img/w.png> \"the waveform\"\n[plain]: img/unused.png\n")
    proj = _with_datasheet(tmp_path / "p", text)
    for f in ("b.png", "w.png", "unused.png"):
        (proj / "libs" / "lib" / "img" / f).write_bytes(b"\x89PNG " + f.encode())
    assert tapeout._image_links(text) == ["img/tile.png", "img/w.png", "img/b.png", "img/gone.png"]
    r = tapeout.export_bundle(proj, tile(), "lib", "mycell", PDK, "tt-sky130-analog", {**P, "docs": "libs/lib/info.md"})
    docs = proj / r["dir"] / "docs" / "img"
    assert sorted(x.name for x in docs.iterdir()) == ["b.png", "tile.png", "w.png"]     # a link, not an image: no
    c = next(x for x in r["checks"] if x["id"] == "tt_docs")
    assert c["status"] == "warn" and "with 3 images" in c["detail"] and "img/gone.png" in c["detail"]


def test_the_tt_target_offers_the_docs_field():
    assert tapeout.TARGETS["tt-sky130-analog"]["params"]["docs"] == ""


def test_export_api_takes_docs_from_the_project_and_refuses_one_outside_with_400(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from undine.server.api import Server, create_app
    from undine.store.project import Project
    monkeypatch.setattr(Project, "pdk", property(lambda self: PDK))
    srv = Server(tmp_path / "projects", {}, [])
    srv.store.create("p").create_library("l")
    tile().write(str(tmp_path / "t.gds"))
    srv.db("p", "l").import_oas(tmp_path / "t.gds")
    (srv.project("p").path / "libs" / "l" / "info.md").write_text(DATASHEET)
    c = TestClient(create_app(srv, None))
    url = "/api/p/p/l/l/tapeout/mycell/export"
    r = c.post(url, json={"target": "tt-sky130-analog", "params": {**P, "docs": "../../t.gds", "allow_fail": True}})
    assert r.status_code == 400 and "not a file of the project" in r.json()["detail"]
    r = c.post(url, json={"target": "tt-sky130-analog", "params": {**P, "docs": "libs/l/info.md", "allow_fail": True}})
    assert r.status_code == 200, r.text
    assert (srv.project("p").path / r.json()["dir"] / "docs" / "info.md").read_text() == DATASHEET
    assert any(x["id"] == "tt_docs" for x in r.json()["checks"])
