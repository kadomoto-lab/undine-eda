"""Magic's antenna check in the sign-off suite of the sky130 targets: what antennacheck prints is read into violations
(net, plane, ratio, limit, the gate), the suite and the sign-off status list it as a check of its own next to Magic
DRC, and with the real Magic on sky130A a long met1 or met3 wire into an inverter's gate fails while a short one or the
same wire with an antenna diode passes, and a much longer wire fails with the diode too (skipped without the PDK or
Magic)."""
import shutil
import sys
import tempfile
import time
from pathlib import Path

import klayout.db as kdb
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from undine import tools  # noqa: E402
from undine.agents import llm_context  # noqa: E402
from undine.checks import magicflow, tapeout, verify  # noqa: E402
from undine.pdks.pdk import Pdk, default_pdk_roots, discover  # noqa: E402
from undine.server.api import Server  # noqa: E402

PDKS = discover(default_pdk_roots())

LOG = """$ magic -dnull -noconsole -rcfile sky130A.magicrc antenna.tcl
Running antenna checks.
Cell: sky130_fd_sc_hd__diode_2_0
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
NETS = ("unit\t0.005\n1120 47 1150 177\tgate\tsky130_fd_sc_hd__inv_1_0\n-200000 216 124 222\tmetal1\tui_in[0]\n"
        "3120 47 3150 177\tgate\t\n2000 1000 2400 1060\tmetal3\t\n")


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
    # the instance is the one nets.tcl found under the gate, not Magic's "Cell:" line (there the antenna diode)
    assert other["net"] is None and other["plane"] == "metal3" and other["ratio"] == 512.5      # in a sub-cell only
    assert other["instance"] is None                                     # a gate of the top cell itself
    # the DRC result browser reads result.tsv: a marker on each violation's gate
    items = magicflow.drc_items(d / "result.tsv", None)["items"]
    assert [i["cat"] for i in items] == ["antenna.metal1", "antenna.metal3"] and items[0]["bbox"] == [5.6, 0.235, 5.75, 0.885]
    report = magicflow.drc_report(d / "result.tsv")
    assert "ui_in[0] into sky130_fd_sc_hd__inv_1_0: antenna ratio 2911.68 > 400 on metal1" in report[0]["description"]
    assert "unnamed net into a gate: antenna ratio 512.5 > 400 on metal3" in report[1]["description"]
    (d / "log.txt").write_text(LOG.replace("antennacheck finished.\nANTENNA_DONE\n", ""))   # Magic stopped half-way
    with pytest.raises(RuntimeError, match="did not finish"):
        magicflow.antenna_summary(d)
    (d / "log.txt").write_text("Running antenna checks.\nantennacheck finished.\nANTENNA_DONE\n")
    (d / "nets.tsv").write_text("unit\t0.005\n")
    assert magicflow.antenna_summary(d)["total"] == 0
    shutil.rmtree(d)


def _jumper_layout(d: Path) -> None:
    """Two gates (poly, licon, li1 in a sub-cell, placed twice) wired up to a met3 stub. Gate 1's long met3 joins it only
    through a met4 hop (a router's jumper: not on the gate while met3 is etched); gate 2's long met3 is the stub's own."""
    from undine.pdks.pdkprofile import SKY130
    ly = kdb.Layout()
    ly.dbu = 0.001
    top, g = ly.create_cell("top"), ly.create_cell("gate")
    L = {n: ly.layer(*SKY130.layers[n]) for n in ("poly", "licon1", "li1", "mcon", "met1", "via", "met2", "via2", "met3",
                                                   "via3", "met4")}
    for n in ("poly", "li1"):
        g.shapes(L[n]).insert(kdb.DBox(0, 0, 1, 1))
    g.shapes(L["licon1"]).insert(kdb.DBox(0.4, 0.4, 0.6, 0.6))
    for y in (0, 10):
        top.insert(kdb.DCellInstArray(g.cell_index(), kdb.DTrans(kdb.DVector(0, y))))
        for n in ("met1", "met2", "met3"):
            top.shapes(L[n]).insert(kdb.DBox(0, y, 1, y + 1))
        for n in ("mcon", "via", "via2"):
            top.shapes(L[n]).insert(kdb.DBox(0.4, y + 0.4, 0.6, y + 0.6))
    top.shapes(L["via3"]).insert(kdb.DBox(0.4, 0.4, 0.6, 0.6))
    top.shapes(L["met4"]).insert(kdb.DBox(0, 0, 20, 1))
    top.shapes(L["via3"]).insert(kdb.DBox(19.4, 0.4, 19.6, 0.6))
    top.shapes(L["met3"]).insert(kdb.DBox(19, 0, 200, 1))                                   # behind the hop
    top.shapes(L["met3"]).insert(kdb.DBox(1, 10, 200, 11))                                  # the stub's own
    ly.write(str(d / "input.gds"))
    u = lambda *v: " ".join(str(round(x / 0.005)) for x in v)                              # noqa: E731
    (d / "log.txt").write_text(
        "Antenna violation detected at plane metal3\nEffective antenna ratio 2157.59 > limit 400\n"
        f"Gate rect ({u(0.4, 0.4)}) to ({u(0.6, 0.6)})\nAntenna rect ({u(100, 0)}) to ({u(101, 1)})\n"
        "Antenna violation detected at plane metal3\nEffective antenna ratio 2100 > limit 400\n"
        f"Gate rect ({u(0.4, 10.4)}) to ({u(0.6, 10.6)})\nAntenna rect ({u(100, 10)}) to ({u(101, 11)})\n"
        "antennacheck finished.\nANTENNA_DONE\n")
    (d / "nets.tsv").write_text("unit\t0.005\n")


def test_metal_reaching_the_gate_only_through_a_higher_layer_is_named_and_still_counts(tmp_path, monkeypatch):
    from undine.pdks.pdkprofile import SKY130
    _jumper_layout(tmp_path)
    s = magicflow.antenna_summary(tmp_path, SKY130)
    assert s["total"] == 2                                                   # nothing is taken out
    hop, own = s["violations"]
    assert hop["process_order"] == {"antenna_rect": "not_connected", "on_gate_um": 4.0, "on_net_um": 368.0}
    assert own["process_order"] == {"antenna_rect": "connected", "on_gate_um": 402.0, "on_net_um": 402.0}
    assert s["process_order"]["not_connected"] == 1 and s["process_order"]["checked"] == 2
    report = magicflow.drc_report(tmp_path / "result.tsv")
    assert sorted("only through a higher layer" in r["description"] for r in report) == [False, True]
    assert "process_order" not in magicflow.antenna_summary(tmp_path)["violations"][0]          # without the profile
    monkeypatch.setattr(magicflow, "PROCESS_ORDER_MAX_BYTES", 0)                               # a GDS too large
    big = magicflow.antenna_summary(tmp_path, SKY130)
    assert big["total"] == 2 and "process_order_skipped" in big and "process_order" not in big["violations"][0]


def test_a_net_joined_to_another_only_inside_a_sub_cell_is_not_called_not_connected():
    # lifting a net through only its first pin would compare one of two outer nets that a sub-cell joins: unequal
    # although connected, so such a net is marked and the finding becomes "unknown", not "not_connected"
    from types import SimpleNamespace as NS
    outer = lambda c: NS(circuit=lambda: NS(name="top"), cluster_id=c)                     # noqa: E731
    inner = NS(each_pin=lambda: [NS(pin_id=lambda: 0), NS(pin_id=lambda: 1)])
    sub = NS(net_for_pin=lambda i: outer(10 + i), id=lambda: 1)
    stage = magicflow._Stage.__new__(magicflow._Stage)
    stage.reg = {"met3": None}
    stage.l2n = NS(probe_net=lambda _l, _p, path: (path.append(sub), inner)[1])
    path, net, joined = stage.net("met3", [0, 0, 1, 1])
    assert path == () and net.cluster_id == 10 and joined
    inner.each_pin = lambda: [NS(pin_id=lambda: 0)]
    assert stage.net("met3", [0, 0, 1, 1])[2] is False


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


def _tile(pdk: Pdk, path: Path, name: str, length: float, diode: bool = False, layer: str = "met1") -> None:
    """An inverter at x = 5 um whose input A is a wire `length` um long to the left, the label `in` at its far end, and
    with `diode` an antenna diode cell at x = 3 um on the wire. The wire is met1 (an mcon onto the li1 pin) or met3 (a
    via stack mcon / met1 / via / met2 / via2 up from the pin)."""
    lib = kdb.Layout()
    lib.read(str(pdk.root / "libs.ref" / "sky130_fd_sc_hd" / "gds" / "sky130_fd_sc_hd.gds"))
    ly = kdb.Layout()
    ly.dbu = 0.001
    top = ly.create_cell(name)
    for cell, x in [("sky130_fd_sc_hd__inv_1", 5.0)] + ([("sky130_fd_sc_hd__diode_2", 3.0)] if diode else []):
        c = ly.create_cell(cell)
        c.copy_tree(lib.cell(cell))
        top.insert(kdb.DCellInstArray(c.cell_index(), kdb.DTrans(x, 0)))

    def box(gds: tuple[int, int], *b: float) -> None:
        top.shapes(ly.layer(*gds)).insert(kdb.DBox(*b))

    box((67, 44), 5.40, 1.11, 5.57, 1.28)                              # mcon on A (li1 0.32-0.65 um)
    if layer == "met1":
        box((68, 20), 5.62 - length, 1.08, 5.62, 1.31)
    else:
        box((68, 20), 5.30, 1.02, 5.67, 1.37)
        box((68, 44), 5.41, 1.12, 5.56, 1.27)
        box((69, 20), 5.30, 1.02, 5.67, 1.37)
        box((69, 44), 5.385, 1.095, 5.585, 1.295)
        box((70, 20), 5.67 - length, 1.02, 5.67, 1.37)
    if diode:
        box((67, 44), 3.37, 1.11, 3.54, 1.28)                          # mcon on DIODE
    gds = {"met1": (68, 5), "met3": (70, 5)}[layer]
    top.shapes(ly.layer(*gds)).insert(kdb.DText("in", kdb.DTrans(kdb.DVector(5.72 - length, 1.2))))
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
        for name, length, diode, layer in (("long", 1000.0, False, "met1"), ("short", 20.0, False, "met1"),
                                           ("diode", 1000.0, True, "met1"), ("diode_long", 10000.0, True, "met1"),
                                           ("met3", 1000.0, False, "met3"), ("met3_short", 20.0, False, "met3")):
            _tile(pdk, root / f"{name}.gds", name, length, diode, layer)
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
        for name in ("short", "diode", "met3_short"):
            assert _wait(srv.start_magic_antenna("p", "l", name))["summary"]["total"] == 0, name

        # a diode raises the limit by the tech file's diode terms but does not exempt the net: 10 mm still fails, and
        # the gate is the inverter's, although Magic prints the diode's cell before the violation
        s = _wait(srv.start_magic_antenna("p", "l", "diode_long"))["summary"]
        assert s["total"] == 1, s
        v = s["violations"][0]
        assert v["net"] == "in" and v["plane"] == "metal1" and v["limit"] > 400 and v["ratio"] > v["limit"], v
        assert v["instance"].startswith("sky130_fd_sc_hd__inv_1") and 5.0 < v["gate"][0] < 6.4, v
        # 1000 um of met3 up a via stack into the gate: the violation is on metal3
        s = _wait(srv.start_magic_antenna("p", "l", "met3"))["summary"]
        assert s["total"] == 1, s
        v = s["violations"][0]
        assert v["net"] == "in" and v["plane"] == "metal3" and v["limit"] == 400 and v["ratio"] > 400, v
        assert v["instance"].startswith("sky130_fd_sc_hd__inv_1"), v

        # the agent's context: a row of its own with the net, and no Magic DRC row made from the antenna job
        rows = llm_context._checks(srv, srv.project("p"), "l", "long", "p").splitlines()
        ant = [r for r in rows if r.startswith("- Antenna (Magic antennacheck)")]
        assert len(ant) == 1 and "1 violations: in into sky130_fd_sc_hd__inv_1" in ant[0] and "on metal1" in ant[0], rows
        assert not any(r.startswith("- DRC (Magic") for r in rows), rows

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
