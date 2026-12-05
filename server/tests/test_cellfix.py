"""A standard-cell library's diode cells of impossible size (cellfix.py): SKY130's diode_2 gives its junction in um²
times 1e12 under `.option scale=1.0u`, so ngspice simulated 0.43 m² of junction and pinned the net it is on. A
simulation reads such a library from a corrected copy; a library whose values are physical is read as it is."""
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pytest  # noqa: E402

from undine import tools  # noqa: E402
from undine.pdks.pdk import default_pdk_roots, discover  # noqa: E402
from undine.simulation import cellfix, simresults  # noqa: E402

SKY = next((p for p in discover(default_pdk_roots()).values() if p.name == "sky130A" and
            (p.root / "libs.ref/sky130_fd_sc_hd/spice/sky130_fd_sc_hd.spice").is_file()), None)

LIB = """* a standard-cell library
.subckt lib__inv_1 A VGND VNB VPB VPWR Y
X0 VGND A Y VNB sky130_fd_pr__nfet_01v8 w=650000u l=150000u
.ends
.subckt lib__diode_2 DIODE VGND VNB VPB VPWR
XD0 VNB DIODE sky130_fd_pr__diode_pw2nd_05v5 perim=2.64e+06 area=4.347e+11
.ends
.subckt lib__diode_ok DIODE VGND VNB VPB VPWR
D0 VNB DIODE sky130_fd_pr__diode_pw2nd_05v5 pj=2.64 area=0.4347
.ends
"""


def test_only_diode_lines_of_impossible_size_are_divided_back():
    text, cells = cellfix.correct(LIB)
    assert cells == ["lib__diode_2"]
    assert "XD0 VNB DIODE sky130_fd_pr__diode_pw2nd_05v5 perim=2.64 area=0.4347" in text
    assert text.replace("perim=2.64 area=0.4347", "perim=2.64e+06 area=4.347e+11") == LIB      # nothing else changed
    assert cellfix.correct(text) == (text, [])                                                    # already physical


def test_the_copy_is_made_once_and_a_physical_file_is_read_as_it_is(tmp_path, monkeypatch):
    monkeypatch.setenv("UNDINE_CACHE", str(tmp_path / "cache"))
    f = tmp_path / "lib.spice"
    f.write_text(LIB)
    copy, cells = cellfix.corrected(f)
    assert cells == ["lib__diode_2"] and copy.parent == tmp_path / "cache" / "cells"
    assert "area=0.4347" in copy.read_text() and copy.read_text().startswith("* Undine:")
    assert cellfix.corrected(f) == (copy, cells)
    ok = tmp_path / "ok.spice"
    ok.write_text(cellfix.correct(LIB)[0])
    assert cellfix.corrected(ok) is None and cellfix.corrected(tmp_path / "none.spice") is None


def test_only_an_include_with_its_path_on_its_line_is_redirected(tmp_path, monkeypatch):
    """A testbench's .include of a PDK cell library: one word or a quoted path with spaces is pointed at the copy; a
    bare `.include` is not joined with the next line."""
    from types import SimpleNamespace
    from undine.server.api import _cell_fixes
    monkeypatch.setenv("UNDINE_CACHE", str(tmp_path / "cache"))
    root = tmp_path / "my pdk"
    f = root / "libs.ref" / "lib" / "spice" / "lib.spice"
    f.parent.mkdir(parents=True)
    f.write_text(LIB)
    pdk = SimpleNamespace(root=root, profile=SimpleNamespace(stdcell=lambda name: ("lib",) if name.startswith("lib__") else None))
    copy, _ = cellfix.corrected(f)
    text, notes = _cell_fixes(f'* tb\n.include "{f}"\n.INC \'{f}\'\n.include\n{f}\n', pdk)
    assert text == f'* tb\n.include {copy}\n.INC {copy}\n.include\n{f}\n' and len(notes) == 2
    assert _cell_fixes(f".include {f}\n", None) == (f".include {f}\n", [])


@pytest.mark.skipif(SKY is None or not tools.find("ngspice"), reason="sky130A with its standard cells, or ngspice, is not installed")
def test_a_net_with_sky130s_antenna_diode_on_it_is_not_pinned(monkeypatch, tmp_path):
    """0.5 V through 1 MΩ onto a diode_2 (reverse biased): with the library's own values the diode sank the current and
    held the net near 0 V; with the corrected copy it leaks pA and the net stays at 0.5 V."""
    from undine.server.api import Server
    monkeypatch.setenv("UNDINE_CACHE", str(tmp_path / "cache"))
    stdcells = SKY.root / "libs.ref/sky130_fd_sc_hd/spice/sky130_fd_sc_hd.spice"
    assert "area=4.347e+11" in stdcells.read_text()                  # the PDK version this was found on
    root = Path(tempfile.mkdtemp())
    try:
        srv = Server(root, {SKY.id: SKY}, [root])
        srv.store.create("p", SKY.id).create_library("l")
        net = (f"* antenna diode\n.lib {SKY.root / SKY.profile.model_lib} tt\n.include {stdcells}\n.temp 125\n"
               "V1 in 0 0.5\nR1 in n 1meg\nX1 n 0 0 0 0 sky130_fd_sc_hd__diode_2\n.op\n.end\n")
        job = srv.start_sim("p", "l", "tb", {"type": "op"}, netlist=net)
        t0 = time.time()
        while job.status()["state"] in ("queued", "running") and time.time() - t0 < 300:
            time.sleep(0.2)
        st = job.status()
        assert st["state"] == "done", st
        assert any("diode_2" in n and "physical size" in n for n in st.get("notes") or []), st.get("notes")
        ran = (job.path / "netlist.cir").read_text()
        assert str(stdcells) not in ran and str(tmp_path / "cache" / "cells") in ran
        v = simresults.summary(job, ["n"])["node_voltages"]["n"]
        assert v > 0.499, v                                          # 43 pA through 1 MΩ: 43 uV
    finally:
        shutil.rmtree(root)
