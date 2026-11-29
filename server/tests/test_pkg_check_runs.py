"""`pkg check` with the real tools (checks/pkgcheck.py, docs/design/packages.md, Publishing): on sky130A, a package with
an exported MIM capacitor (schematic, symbol, layout made of the PDK's PCell), an RC testbench with a spec on its delay
and a layout-only cell whose met1 is too narrow, waived by the KLayout and the Magic rule name. The report passes with
the job ids of its runs, a second check reuses them, --timeout stops what runs, and an LVS mismatch, an extra deck and a
missing Magic are problems. Every repository is local; skipped without KLayout, Magic, ngspice or the PDK's PCells."""
import argparse
import json
import sys
from pathlib import Path

import klayout.db as kdb
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_pkg_publish import _git, _release  # noqa: E402
from undine import pkgcli, tools  # noqa: E402
from undine.checks import pkgcheck, verify  # noqa: E402
from undine.pdks import pcell  # noqa: E402
from undine.pdks.pdk import default_pdk_roots, discover  # noqa: E402
from undine.schematics import xschem  # noqa: E402
from undine.schematics.xschem import XComp, XFile  # noqa: E402
from undine.server.api import Server  # noqa: E402
from undine.store import checkreport  # noqa: E402
from undine.store import manifest as mf  # noqa: E402
from undine.store.project import ProjectStore  # noqa: E402

PDKS = discover(default_pdk_roots())
INTENT = """version: 1
items:
- id: s1
  kind: spec
  text: the RC delay is under 1 ns
  spec:
    measure: t50
    max: 1.0e-9
    testbench: analog_ip/tb_cap
    analysis: {type: tran, step: 1p, stop: 3n}
    meas: .meas tran t50 TRIG v(in) VAL=0.9 RISE=1 TARG v(top) VAL=0.9 RISE=1
"""
TB = ("V1 in 0 pulse(0 1.8 0.1n 10p 10p 10n 20n)\nR1 in top 10k\n"
      "XC1 top 0 sky130_fd_pr__cap_mim_m3_1 W=2 L=3 MF=2\n")


@pytest.fixture(autouse=True)
def _store(fresh_store):
    return fresh_store


def _need():
    pdk = next((p for p in PDKS.values() if p.name == "sky130A" and pcell.available(p)), None)
    if pdk is None or not verify.decks(pdk)["magic"] or not verify.decks(pdk)["lvs"] or not tools.find("klayout") \
            or not tools.find("ngspice"):
        pytest.skip("sky130A with its PCells, KLayout, Magic or ngspice is not installed")
    if tools.xschem_library() is None:
        pytest.skip("Xschem's devices library is not installed")
    if not pdk.commit:
        pytest.skip("the installed sky130A has no commit")
    return pdk


def C(sym, x, y, **p):
    return XComp(sym, x, y, 0, 0, p)


def _mim_sch(w: str = "2", l: str = "3") -> str:
    sch = XFile(version="xschem version=3.4.5 file_version=1.2\n")
    sch.comps = [C("sky130_fd_pr/cap_mim_m3_1.sym", 0, 0, name="C1", model="cap_mim_m3_1", W=w, L=l, MF="2",
                   spiceprefix="X"),
                 C("devices/iopin.sym", 0, -30, name="p1", lab="c0"), C("devices/iopin.sym", 0, 30, name="p2", lab="c1")]
    return xschem.dump(sch)


def _manifest(pdk, version: str = "1.0.0", checks: str = "") -> str:
    return (f'[package]\nname = "analog_ip"\nversion = "{version}"\nlicense = "Apache-2.0"\n'
            f'repository = "REPO"\n[pdk]\nfamily = "sky130"\nvariants = ["{pdk.variant}"]\ncommits = ["{pdk.commit}"]\n'
            f'built_with = "{pdk.commit}"\n[exports]\ncells = ["mim2"]\n'
            '[files]\ninclude = ["*.sch", "*.sym", "*.oas", "*.intent.yaml"]\n'
            '[checks]\nwaive = [{ cell = "bad", rules = ["m1.1", "met1.1"], reason = "abutment cell: met1 joins its '
            f'neighbour\'s" }}]\n{checks}')


def _publisher(tmp_path: Path, pdk):
    """Project p on the installed sky130A with library analog_ip: mim2 (two MIM units of the PCell, joined, with its
    schematic, symbol and spec), tb_cap (the spec's testbench) and bad (a met1 wire 0.1 um wide); a git repository,
    tagged v1.0.0. Returns (store, project, library directory)."""
    store = ProjectStore(tmp_path / "projects", PDKS)
    prj = store.create("p", pdk.id)
    d = prj.create_library("analog_ip").path
    (d / "mim2.sch").write_text(_mim_sch())
    (d / "mim2.sym").write_text(xschem.dump(xschem.make_symbol([("c0", "iopin"), ("c1", "iopin")])))
    (d / "mim2.intent.yaml").write_text(INTENT)
    (d / "tb_cap.sch").write_text(xschem.dump(XFile(version="xschem version=3.4.5 file_version=1.2\n", comps=[
        C("devices/code_shown.sym", 0, 0, name="s1", only_toplevel="false", value=TB)])))
    srv = Server(store.root, PDKS, [tmp_path])
    try:
        db = srv.db("p", "analog_ip")
        path, unit, _ = pcell.generate(pdk, "mim_cap", {"type": "sky130_fd_pr__model__cap_mim", "w": 2.0, "l": 3.0})
        db.import_oas(path)                                          # a generated variant: its PCell's meta info
        ly = kdb.Layout()
        ly.dbu = 0.001
        ly.read(str(path))
        top = ly.create_cell("mim2")
        for y in (0, 6):
            top.insert(kdb.DCellInstArray(ly.cell(unit).cell_index(), kdb.DTrans(kdb.DVector(0, y))))
        top.shapes(ly.layer(70, 20)).insert(kdb.DBox(-0.2, 3.0, 0.3, 6.0))
        top.shapes(ly.layer(71, 20)).insert(kdb.DBox(0.3, 2.5, 1.0, 6.5))
        top.shapes(ly.layer(71, 5)).insert(kdb.DText("c0", 0.6, 4.5))
        top.shapes(ly.layer(70, 5)).insert(kdb.DText("c1", 0.0, 4.5))
        bad = ly.create_cell("bad")
        bad.shapes(ly.layer(68, 20)).insert(kdb.DBox(0, 0, 0.1, 2))
        for name in ("mim2", "bad"):
            opt = kdb.SaveLayoutOptions()
            opt.select_cell(ly.cell(name).cell_index())
            ly.write(str(tmp_path / f"{name}.gds"), opt)
            db.import_oas(tmp_path / f"{name}.gds")
    finally:
        srv.jobs.shutdown(stop_jobs=True)
    _git(prj.path, "init", "-q")
    (prj.path / ".gitignore").write_text(".undine/\n")
    (d / mf.MANIFEST).write_text(_manifest(pdk).replace("REPO", str(prj.path)))
    _release(prj, tag="v1.0.0")
    return store, prj, d, unit


def _cli(store, *argv) -> int:
    parser = argparse.ArgumentParser()
    pkgcli.add_parser(parser.add_subparsers(dest="cmd"))
    return pkgcli.run(parser.parse_args(["pkg", *argv]), ProjectStore(store.root, PDKS))


def _report(prj, version: str = "1.0.0") -> dict:
    return json.loads((prj.path / ".undine" / "check" / f"analog_ip-{version}" / checkreport.FILE).read_text())


def _jobs(rep: dict) -> list[str]:
    out = []
    for e in rep["cells"].values():
        for k in e["drc"].get("checkers") or []:
            out.append(k["job"])
        out += [e["lvs"].get("job"), e["symbol"].get("job")]
        out += [j for s in e["specs"].get("results") or [] for j in s.get("runs") or []]
    return sorted(j for j in out if j)


def _tool_processes(under: Path) -> list[str]:
    """The processes whose command line names a path under `under` (a run's KLayout, Magic or ngspice)."""
    out = []
    for p in Path("/proc").iterdir():
        if p.name.isdigit():
            try:
                cmd = (p / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
            except OSError:
                continue
            if str(under) in cmd:
                out.append(cmd)
    return out


def test_a_clean_package_passes_with_its_jobs_and_a_waived_rule_and_a_second_check_reuses_them(tmp_path, capsys):
    pdk = _need()
    store, prj, d, unit = _publisher(tmp_path, pdk)
    assert _cli(store, "check", str(d), "--jobs", "4") == 0, capsys.readouterr().out
    out = capsys.readouterr().out
    rep = _report(prj)
    assert rep["passed"] is True and rep["problems"] == [] and rep["runs"]["state"] == "done", rep["problems"]
    mim = rep["cells"]["mim2"]
    assert [k["checker"] for k in mim["drc"]["checkers"]] == ["klayout", "magic"]
    assert all(k["state"] == "done" and k["counted"] == 0 for k in mim["drc"]["checkers"]), mim["drc"]
    assert mim["lvs"]["match"] is True and mim["symbol"]["passed"] is True and mim["netlist"]["passed"] is True
    s1 = mim["specs"]["results"][0]
    assert (s1["id"], s1["status"]) == ("s1", "met") and 0 < s1["value"] < 1e-9 and s1["runs"], s1
    bad = rep["cells"]["bad"]
    assert bad["drc"]["passed"] is True and bad["drc"]["counted"] == 0 and bad["drc"]["total"] >= 2
    waived = {w["rule"]: w for w in bad["drc"]["waived"]}
    assert waived["m1.1"]["counts"].get("klayout", 0) > 0 and waived["met1.1"]["counts"].get("magic", 0) > 0
    assert waived["m1.1"]["reason"].startswith("abutment cell")
    assert "drc ok (klayout 0, magic 0; 2 waived)" in out and "lvs match  specs 1/1 met" in out
    assert rep["cells"][unit]["generated"] is True and rep["cells"][unit]["drc"]["applies"] is False
    assert rep["cells"]["tb_cap"]["testbench"] is True and rep["cells"]["tb_cap"]["symbol"]["applies"] is False
    runs = prj.path / ".undine" / "check" / "analog_ip-1.0.0" / "work" / "runs"
    assert rep["runs"]["jobs_dir"] == ".undine/check/analog_ip-1.0.0/work/runs"
    jobs = _jobs(rep)
    assert jobs and all((runs / j / "status.json").is_file() for j in jobs), jobs
    assert rep["tools"]["klayout"]["version"] == tools.tool_record("klayout")["version"]
    assert rep["runs"]["new"] >= len(set(jobs)) and rep["runs"]["reused"] == 0
    data = (prj.path / ".undine" / "check" / "analog_ip-1.0.0" / checkreport.FILE).read_bytes()
    assert str(tmp_path).encode() not in data and str(pdk.root).encode() not in data
    # again: every run reused, the same jobs
    assert _cli(store, "check", str(d)) == 0
    again = _report(prj)
    assert _jobs(again) == jobs and again["runs"]["new"] == 0 and again["runs"]["reused"] > 0
    assert again["cells"]["mim2"]["drc"]["checkers"][0]["reused"] is True
    # --fresh with a 1 s limit: new runs, stopped, incomplete, no tool left running
    capsys.readouterr()
    assert _cli(store, "check", str(d), "--fresh", "--timeout", "1") == 1
    cut = _report(prj)
    assert cut["runs"]["state"] == "incomplete" and any(p["check"] == "runs" for p in cut["problems"])
    assert not _tool_processes(runs)                 # at once: pkg check returns once the cancels have stopped them
    cancelled = [p.parent.name for p in runs.glob("*/status.json")
                 if json.loads(p.read_text()).get("state") == "cancelled"]
    assert cancelled, [json.loads(p.read_text()).get("state") for p in runs.glob("*/status.json")]


def test_an_lvs_mismatch_an_extra_deck_and_no_magic_are_problems(tmp_path, monkeypatch, capsys):
    pdk = _need()
    extra = verify.decks(pdk)["extra"]
    if not extra:
        pytest.skip("the PDK has no extra DRC deck")
    store, prj, d, _ = _publisher(tmp_path, pdk)
    (d / "mim2.sch").write_text(_mim_sch(l="2"))                              # another capacitor than the layout's
    (d / mf.MANIFEST).write_text(_manifest(pdk, "1.0.1", f'drc = {{ deck = "{extra[0]}" }}\n')
                                 .replace("REPO", str(prj.path)))
    _release(prj, tag="v1.0.1")
    real = tools.find
    monkeypatch.setattr(tools, "find", lambda name: None if name == "magic" else real(name))
    assert _cli(store, "check", str(d)) == 1
    rep = _report(prj, "1.0.1")
    mim = rep["cells"]["mim2"]
    assert mim["lvs"]["match"] is False and (mim["lvs"]["errors"] or mim["lvs"]["circuits_bad"]), mim["lvs"]
    got = [(p["check"], p.get("cell"), p["message"]) for p in rep["problems"]]
    assert any(c == "lvs" and cell == "mim2" for c, cell, _ in got), got
    klayout = [m for c, cell, m in got if c == "drc" and cell == "mim2" and m.startswith("klayout")]
    assert klayout and f"checks.drc.deck: {extra[0]} is not a main DRC deck" in klayout[0] and \
        "a package's DRC is a main deck" in klayout[0]
    assert any(m.startswith("magic (magic drc(full)): Magic is not installed (sign-off needs Magic DRC on this PDK")
               for c, cell, m in got if c == "drc" and cell == "bad"), got
    assert mim["specs"]["results"][0]["status"] == "met"


def _macro_package(tmp_path: Path, pdk, cover: bool = True):
    """Project p on the installed sky130A with library analog_ip, held as a hardened macro's is (one .oas per cell):
    sc_half, a layout-only cell with a met1 wire 0.1 um wide (alone, under met1's minimum width), and mac, the
    exported top, placing it under a met1 box 0.5 um wide that covers the wire (clean as a whole); not `cover`: the
    box away from the wire (mac fails met1 width through its child). Tagged v1.0.0."""
    from undine.layouts import layoutstore
    store = ProjectStore(tmp_path / "projects", PDKS)
    prj = store.create("p", pdk.id)
    d = prj.create_library("analog_ip").path
    ly = kdb.Layout()
    ly.dbu = 0.001
    half = ly.create_cell("sc_half")
    half.shapes(ly.layer(68, 20)).insert(kdb.DBox(0.2, 0, 0.3, 2))
    mac = ly.create_cell("mac")
    mac.insert(kdb.DCellInstArray(half.cell_index(), kdb.DTrans(kdb.DVector(1, 1))))
    mac.shapes(ly.layer(68, 20)).insert(kdb.DBox(1, 1, 1.5, 3) if cover else kdb.DBox(3, 1, 3.5, 3))
    layoutstore.write(d, ly, {})
    _git(prj.path, "init", "-q")
    (prj.path / ".gitignore").write_text(".undine/\n")
    (d / mf.MANIFEST).write_text(_macro_manifest(pdk, "1.0.0", ["mac"]).replace("REPO", str(prj.path)))
    _release(prj, tag="v1.0.0")
    return store, prj, d


def _macro_manifest(pdk, version: str, exports: list[str]) -> str:
    return (f'[package]\nname = "analog_ip"\nversion = "{version}"\nlicense = "Apache-2.0"\n'
            f'repository = "REPO"\n[pdk]\nfamily = "sky130"\nvariants = ["{pdk.variant}"]\ncommits = ["{pdk.commit}"]\n'
            f'built_with = "{pdk.commit}"\n[exports]\ncells = {json.dumps(exports)}\n'
            '[files]\ninclude = ["*.oas"]\n')


def test_a_layout_only_cell_a_macro_places_is_checked_inside_it_not_alone(tmp_path, capsys):
    """The standard cells a hardened macro places (layout-only, one .oas each) fail rules alone that the macro meets
    (pkg check on a SKY130 digital IP: Magic's LU.2 / nwell.4 on every standard cell): checked inside the macro, the
    report passes; exported, the same cell is checked alone and its DRC fails."""
    pdk = _need()
    store, prj, d = _macro_package(tmp_path, pdk)
    assert _cli(store, "check", str(d)) == 0, capsys.readouterr().out
    out = capsys.readouterr().out
    rep = _report(prj)
    assert rep["passed"] is True and rep["problems"] == [], rep["problems"]
    half, mac = rep["cells"]["sc_half"], rep["cells"]["mac"]
    assert (half["placed"], half["generated"], half["exported"]) == (True, False, False)
    assert half["drc"]["applies"] is False and half["drc"]["why"] == checkreport.PLACED_WHY
    assert not half["drc"].get("checkers") and half["drc"].get("job") is None
    assert all(half[k]["applies"] is False for k in checkreport.CHECKS)
    assert [k["checker"] for k in mac["drc"]["checkers"]] == ["klayout", "magic"]
    assert all(k["state"] == "done" and k["counted"] == 0 for k in mac["drc"]["checkers"]), mac["drc"]
    assert "a layout cell another cell places: checked where it is placed" in out
    # exported, the cell is checked alone: met1 too narrow on both checkers
    (d / mf.MANIFEST).write_text(_macro_manifest(pdk, "1.1.0", ["mac", "sc_half"]).replace("REPO", str(prj.path)))
    _release(prj, tag="v1.1.0")
    assert _cli(store, "check", str(d)) == 1
    alone = _report(prj, "1.1.0")
    half = alone["cells"]["sc_half"]
    assert half["placed"] is False and half["drc"]["applies"] is True and half["drc"]["counted"], half["drc"]
    assert {(p["check"], p.get("cell")) for p in alone["problems"]} == {("drc", "sc_half")}, alone["problems"]


def test_a_placed_cell_is_checked_inside_its_macro_so_its_violation_fails_the_macro(tmp_path, capsys):
    """Checked inside, the placed cell's shapes are in its macro's DRC run: a violation of the child no shape of the
    macro covers is a problem of the macro, on both checkers, and not one of the child."""
    pdk = _need()
    store, prj, d = _macro_package(tmp_path, pdk, cover=False)
    assert _cli(store, "check", str(d)) == 1
    rep = _report(prj)
    assert {(p["check"], p.get("cell")) for p in rep["problems"]} == {("drc", "mac")}, rep["problems"]
    assert rep["cells"]["sc_half"]["placed"] is True and rep["cells"]["sc_half"]["drc"]["applies"] is False
    drc = rep["cells"]["mac"]["drc"]
    assert {k["checker"]: k["state"] for k in drc["checkers"]} == {"klayout": "done", "magic": "done"}
    got = {(v["checker"], v["rule"]) for v in drc["violations"]}
    assert ("klayout", "m1.1") in got and ("magic", "met1.1") in got, drc["violations"]
