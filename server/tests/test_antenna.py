"""Magic's antenna check in the sign-off suite of the sky130 targets: what antennacheck prints is read into violations
(net, plane, ratio, limit, the gate), the suite and the sign-off status list it as a check of its own next to Magic
DRC, and with the real Magic on sky130A a long met1 wire into an inverter's gate fails while a short one or the same
wire with an antenna diode passes (skipped without the PDK or Magic)."""
import shutil
import sys
import tempfile
import time
from pathlib import Path

import klayout.db as kdb
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from undine import tools  # noqa: E402
from undine.checks import magicflow, tapeout, verify  # noqa: E402
from undine.pdks.pdk import Pdk, default_pdk_roots, discover  # noqa: E402
from undine.server.api import Server  # noqa: E402

PDKS = discover(default_pdk_roots())

LOG = """$ magic -dnull -noconsole -rcfile sky130A.magicrc antenna.tcl
Running antenna checks.
Cell: sky130_fd_sc_hd__inv_1_0
Antenna violation detected at plane metal1
Effective antenna ratio 2911.68 > limit 400
Gate rect (1120 47) to (1150 177)
Antenna rect (-200000 216) to (124 222)
Cell: sky130_fd_sc_hd__inv_1_1
Antenna violation detected at plane metal3
Effective antenna ratio 512.5 > limit 400
Gate rect (3120 47) to (3150 177)
Antenna rect (2000 1000) to (2400 1060)
antennacheck finished.
ANTENNA_DONE
"""
NETS = "unit\t0.005\n-200000 216 124 222\tmetal1\tui_in[0]\n2000 1000 2400 1060\tmetal3\t\n"


def test_antennacheck_output_becomes_violations_with_their_nets_and_a_browsable_result():
    d = Path(tempfile.mkdtemp())
    (d / "log.txt").write_text(LOG)
    (d / "nets.tsv").write_text(NETS)
    s = magicflow.antenna_summary(d)
    assert s["total"] == 2 and len(s["categories"]) == 2
    worst, other = s["violations"]
    assert worst == {"net": "ui_in[0]", "plane": "metal1", "ratio": 2911.68, "limit": 400.0,
                     "instance": "sky130_fd_sc_hd__inv_1_0", "gate": [5.6, 0.235, 5.75, 0.885],
                     "antenna": [-1000.0, 1.08, 0.62, 1.11]}
    assert other["net"] is None and other["plane"] == "metal3" and other["ratio"] == 512.5      # in a sub-cell only
    # the DRC result browser reads result.tsv: a marker on each violation's gate
    items = magicflow.drc_items(d / "result.tsv", None)["items"]
    assert [i["cat"] for i in items] == ["antenna.metal1", "antenna.metal3"] and items[0]["bbox"] == [5.6, 0.235, 5.75, 0.885]
    assert "ui_in[0] into sky130_fd_sc_hd__inv_1_0: antenna ratio 2911.68 > 400 on metal1" in \
        magicflow.drc_report(d / "result.tsv")[0]["description"]
    (d / "log.txt").write_text(LOG.replace("antennacheck finished.\nANTENNA_DONE\n", ""))   # Magic stopped half-way
    with pytest.raises(RuntimeError, match="did not finish"):
        magicflow.antenna_summary(d)
    (d / "log.txt").write_text("Running antenna checks.\nantennacheck finished.\nANTENNA_DONE\n")
    (d / "nets.tsv").write_text("unit\t0.005\n")
    assert magicflow.antenna_summary(d)["total"] == 0
    shutil.rmtree(d)


def test_the_sky130_targets_run_magic_antenna():
    sky = Pdk(name="sky130A", family="sky130", version="x", root=Path("/nonexistent/sky130A"))
    gf = Pdk(name="gf180mcuD", family="gf180mcu", version="x", root=Path("/nonexistent/gf180mcuD"))
    assert tapeout.magic_antenna("tt-sky130-analog", sky) and tapeout.magic_antenna("chipfoundry-caravel", sky)
    assert tapeout.magic_antenna("generic-layout", sky) and not tapeout.magic_antenna("generic-layout", gf)
    assert not tapeout.magic_antenna("wafer-space-gf180", gf)          # its KLayout deck has the antenna run
    assert not tapeout.magic_antenna(None, sky)


# ------------------------------------------------------------------------- with Magic and sky130A


def _need() -> Pdk:
    pdk = next((p for p in PDKS.values() if p.name == "sky130A"), None)
    if pdk is None or not verify.decks(pdk)["magic"] or not tools.find("klayout"):
        pytest.skip("sky130A, KLayout or Magic is not installed")
    return pdk


def _tile(pdk: Pdk, path: Path, name: str, length: float, diode: bool = False) -> None:
    """An inverter at x = 5 um whose input A is a met1 wire `length` um long to the left (mcon onto the li1 pin, the
    label `in` at its far end), and with `diode` an antenna diode cell on the wire."""
    lib = kdb.Layout()
    lib.read(str(pdk.root / "libs.ref" / "sky130_fd_sc_hd" / "gds" / "sky130_fd_sc_hd.gds"))
    ly = kdb.Layout()
    ly.dbu = 0.001
    top = ly.create_cell(name)
    for cell, x in [("sky130_fd_sc_hd__inv_1", 5.0)] + ([("sky130_fd_sc_hd__diode_2", 3.0)] if diode else []):
        c = ly.create_cell(cell)
        c.copy_tree(lib.cell(cell))
        top.insert(kdb.DCellInstArray(c.cell_index(), kdb.DTrans(x, 0)))
    top.shapes(ly.layer(67, 44)).insert(kdb.DBox(5.40, 1.11, 5.57, 1.28))           # mcon on A (li1 0.32-0.65 um)
    top.shapes(ly.layer(68, 20)).insert(kdb.DBox(5.62 - length, 1.08, 5.62, 1.31))
    if diode:
        top.shapes(ly.layer(67, 44)).insert(kdb.DBox(3.37, 1.11, 3.54, 1.28))       # mcon on DIODE
    top.shapes(ly.layer(68, 5)).insert(kdb.DText("in", kdb.DTrans(kdb.DVector(5.72 - length, 1.2))))
    ly.write(str(path))


def _wait(job, limit: float = 300) -> dict:
    t0 = time.time()
    while job.status()["state"] in ("queued", "running"):
        assert time.time() - t0 < limit, job.log(20)
        time.sleep(0.3)
    st = job.status()
    assert st["state"] == "done", (st, job.log(30))
    return st


def test_magic_antenna_fails_a_long_wire_into_a_gate_and_passes_a_short_one_or_a_diode():
    pdk = _need()
    root = Path(tempfile.mkdtemp())
    try:
        srv = Server(root / "projects", PDKS, [root])
        srv.store.create("p", pdk.id).create_library("l")
        for name, length, diode in (("long", 1000.0, False), ("short", 20.0, False), ("diode", 1000.0, True)):
            _tile(pdk, root / f"{name}.gds", name, length, diode)
            srv.db("p", "l").import_oas(root / f"{name}.gds")

        st = _wait(srv.start_magic_antenna("p", "l", "long"))
        assert st["deck"] == magicflow.ANTENNA_DECK and st["tool"] == "magic" and st["kind"] == "drc"
        s = st["summary"]
        assert s["total"] == 1, s
        v = s["violations"][0]
        # 1000 um of met1 (0.36 um thick) on 0.25 um^2 of gate: a sidewall ratio near 2900 against sky130's 400
        assert v["net"] == "in" and v["plane"] == "metal1" and v["limit"] == 400 and 2000 < v["ratio"] < 4000, v
        assert v["instance"].startswith("sky130_fd_sc_hd__inv_1") and 5.0 < v["gate"][0] < 6.4, v
        found = srv.jobs.get(srv.project("p").path, st["id"]).path / "result.tsv"      # what the DRC browser shows
        assert [i["cat"] for i in magicflow.drc_items(found, None)["items"]] == ["antenna.metal1"]
        for name in ("short", "diode"):
            assert _wait(srv.start_magic_antenna("p", "l", name))["summary"]["total"] == 0, name

        # in the Tiny Tapeout suite as a check of its own: Magic DRC is not the antenna job, nor the other way round
        runs = dict(srv.suite("p", "l", "long", "tt-sky130-analog"))
        assert "Magic antenna" in runs and "Magic DRC" in runs
        assert runs["Magic antenna"].inputs != runs["Magic DRC"].inputs
        sign = {c["name"]: c for c in srv.signoff("p", "l", "long", "tt-sky130-analog")}
        assert sign["Magic antenna"]["fresh"] and sign["Magic antenna"]["passed"] is False
        assert sign["Magic antenna"]["summary"]["violations"][0]["net"] == "in"
        assert "job" not in sign["Magic DRC"]                            # the antenna job is not its result
        assert srv.reusable("p", runs["Magic antenna"].inputs).id == st["id"]
        assert srv.reusable("p", runs["Magic DRC"].inputs) is None
        assert "Magic antenna" not in dict(srv.suite("p", "l", "long", "wafer-space-gf180"))
        sign = {c["name"]: c for c in srv.signoff("p", "l", "diode", "chipfoundry-caravel")}
        assert sign["Magic antenna"]["passed"] is True
    finally:
        shutil.rmtree(root)
