"""Tests for locally generated SG13CMOS5L functional models."""
import hashlib
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace

import pytest

from undine import tools
from undine.agents import agent_tools as T
from undine.design import functional_models as fm, gatelevel, rtl
from undine.pdks.pdk import Pdk
from undine.server.api import Server
from undine.simulation.sim import Jobs
from installed_pdks import installed_pdks

INV = "sg13cmos5l_inv_1"
DFF = "sg13cmos5l_dfrbpq_1"
OTHER = "sg13cmos5l_ebufn_2"
COMMIT = "e73adb4045731ddec21634146d536380057f6a26"
INV_RTL = f"module {INV}(A, Y); input A; output Y; assign Y = ~A; endmodule\n"


@pytest.fixture
def fake_yosys(tmp_path, fresh_store, monkeypatch):
    pdk = Pdk("ihp-sg13cmos5l", "ihp-sg13", COMMIT, tmp_path)
    liberty = tmp_path / "cells.lib"
    liberty.write_text("a fixture for the mocked Yosys")
    cfg = replace(pdk.profile.stdcell_functional, liberty=liberty.name,
                  sha256=hashlib.sha256(liberty.read_bytes()).hexdigest())
    tool = SimpleNamespace(version="Yosys 0.72+ (full build identifier)", builds=0, queries=0, output=INV_RTL,
                           fail=False)
    monkeypatch.setattr(fm.tools, "find", lambda name: "/tools/yosys" if name == "yosys" else None)

    def run(exe, args, timeout, *, cwd=None):
        assert exe == "/tools/yosys"
        if args == ["-V"]:
            tool.queries += 1
            return tool.version
        tool.builds += 1
        assert (cwd / "cells.lib").read_bytes() == liberty.read_bytes()
        assert args[-1].endswith(f"select {INV}; write_verilog -noattr -selected models.v")
        if tool.fail:
            (cwd / "models.v").write_text("module interrupted(")
            raise ValueError("Yosys -Q timed out")
        (cwd / "models.v").write_text(tool.output)
        return ""

    monkeypatch.setattr(fm, "_run", run)
    return pdk, cfg, tool, fresh_store / "build" / "rtl-models"


def test_cache_and_warning_after_yosys_changes_at_same_path(fake_yosys):
    pdk, cfg, tool, cache = fake_yosys
    first = fm.models(pdk, cfg, {INV})
    assert first == fm.models(pdk, cfg, {INV})
    assert tool.builds == 1 and tool.queries == 2 and first[2] == []
    tool.version = "Yosys 0.72+ (another build)"
    result = fm.models(pdk, cfg, {INV})
    assert not result[2] and tool.builds == 2
    tool.version = "Yosys 0.33 (" + "a" * 90 + ")"
    text, meta, warnings = fm.models(pdk, cfg, {INV})
    assert text == INV_RTL and meta["yosys"] == tool.version and tool.builds == 3
    assert len(warnings) == 1 and "continuing" in warnings[0]
    assert len(list(cache.glob("*.json"))) == 3
    # The cache is read again on the warning path too.
    assert fm.models(pdk, cfg, {INV}) == (text, meta, warnings)
    assert tool.builds == 3


def test_concurrent_generation_and_corrupt_cache(fake_yosys):
    pdk, cfg, tool, cache = fake_yosys
    barrier = threading.Barrier(2)

    def get():
        barrier.wait(timeout=5)
        return fm.models(pdk, cfg, {INV})

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(get) for _ in range(2)]
        assert futures[0].result(timeout=10) == futures[1].result(timeout=10)
    assert tool.builds == 1
    entry, = cache.glob("*.json")
    obj = json.loads(entry.read_text())
    entry.write_text(json.dumps({**obj, "verilog": "bad"}))
    assert fm.models(pdk, cfg, {INV})[0] == INV_RTL and tool.builds == 2


@pytest.mark.parametrize(("output", "error"), [
    ("", f"missing {INV}"),
    (f"module {INV}(A, Y); input A; output Y; endmodule", "no driver for output Y"),
    (INV_RTL.replace("output Y", "input Y"), "unexpected functional ports"),
    (INV_RTL.replace("assign Y", "wire temp; assign temp"), "no driver for output Y"),
    (INV_RTL.replace("(A, Y)", "(A, Z)"), "unexpected functional ports"),
    (INV_RTL + "module surprise(); endmodule", "unexpected surprise"),
])
def test_successful_yosys_with_invalid_output(fake_yosys, output, error):
    pdk, cfg, tool, cache = fake_yosys
    tool.output = output
    with pytest.raises(ValueError, match=error):
        fm.models(pdk, cfg, {INV})
    assert not list(cache.glob("*.json"))


def test_generation_failure_recovers_and_inputs_are_checked(fake_yosys, monkeypatch):
    pdk, cfg, tool, cache = fake_yosys
    with pytest.raises(ValueError, match=OTHER):
        fm.models(pdk, cfg, {OTHER})
    with pytest.raises(ValueError, match="require"):
        fm.models(replace(pdk, version=""), cfg, {INV})
    with pytest.raises(ValueError, match="Cannot read PDK Liberty"):
        fm.models(pdk, replace(cfg, liberty="missing.lib"), {INV})
    with pytest.raises(ValueError, match="hash mismatch"):
        fm.models(pdk, replace(cfg, sha256="0" * 64), {INV})
    tool.fail = True
    with pytest.raises(ValueError, match="timed out"):
        fm.models(pdk, cfg, {INV})
    assert not list(cache.glob("*.json"))
    tool.fail = False
    assert fm.models(pdk, cfg, {INV})[0] == INV_RTL
    monkeypatch.setattr(fm.tools, "find", lambda name: None)
    with pytest.raises(ValueError, match="install Yosys 0.72"):
        fm.models(pdk, cfg, {INV})


def _write(library, name, text, ext=".v"):
    cell = library / name
    cell.mkdir(parents=True, exist_ok=True)
    (cell / (name + ext)).write_text(text)


def test_scoped_resolution_and_project_dependency_precedence(tmp_path, monkeypatch):
    pdk = Pdk("ihp-sg13cmos5l", "ihp-sg13", COMMIT, tmp_path)
    own = SimpleNamespace(path=tmp_path / "own", origin="own")
    dep = SimpleNamespace(path=tmp_path / "dep", origin="dep")
    libs = {"l": own, "dep": dep}
    project = SimpleNamespace(library=libs.__getitem__, libraries=lambda: libs, pdk=pdk)
    _write(own.path, "tb", f"module tb; chain a(); endmodule\nmodule unused; {OTHER} x(); endmodule")
    _write(own.path, "chain", "", ".sch")
    monkeypatch.setattr(gatelevel, "of_cell",
                        lambda *args: {"text": f"module chain; {INV} c(); endmodule", "cells": {INV: 1}})
    called = []

    def generate(pdk_, cfg, used):
        called.append(used)
        return INV_RTL, {}, []

    monkeypatch.setattr(fm, "models", generate)
    assert gatelevel.rtl_inputs(project, "l", "tb")["functional_verilog"] == INV_RTL
    assert called == [{INV}]
    _write(dep.path, INV, INV_RTL)
    got = gatelevel.rtl_inputs(project, "l", "tb")
    assert "functional_verilog" not in got and got["dependencies"].paths() == [dep.path / INV / (INV + ".v")]
    _write(own.path, INV, INV_RTL)
    assert not gatelevel.rtl_inputs(project, "l", "tb")["dependencies"]
    _write(own.path, INV, "`ifdef NEVER\n" + INV_RTL + "`endif\n")
    with pytest.raises(rtl.SourceError, match=f"{INV}.*conditional"):
        gatelevel.rtl_inputs(project, "l", "tb")
    _write(own.path, INV, "// none")
    second = libs["dep2"] = SimpleNamespace(path=tmp_path / "dep2", origin="dep")
    _write(second.path, INV, INV_RTL)
    with pytest.raises(rtl.SourceError, match=f"{INV}.*more than once"):
        gatelevel.rtl_inputs(project, "l", "tb")
    del libs["dep2"]
    del libs["dep"]
    _write(own.path, "tb", "`define USE_POWER_PINS\nmodule tb; chain a(); endmodule")
    with pytest.raises(ValueError, match="no power ports"):
        gatelevel.rtl_inputs(project, "l", "tb")
    assert called == [{INV}]


@pytest.mark.parametrize("case", ["conditional", "local-helper", "unused-duplicate", "missing"])
@pytest.mark.parametrize("generated", [False, True], ids=["plain", "mixed"])
def test_ordinary_rtl_keeps_its_existing_resolution(tmp_path, monkeypatch, case, generated):
    if not tools.find("verilator"):
        pytest.skip("Verilator is not installed")
    pdk = Pdk("ihp-sg13cmos5l", "ihp-sg13", COMMIT, tmp_path)
    own = SimpleNamespace(path=tmp_path / "own", origin="own")
    dep = SimpleNamespace(path=tmp_path / "d1", origin="dep")
    spare = SimpleNamespace(path=tmp_path / "d2", origin="dep")
    libs = {"l": own, "d1": dep, "d2": spare}
    prj = SimpleNamespace(library=libs.__getitem__, libraries=lambda: libs, pdk=pdk)
    logic = "module sub(output wire y); assign y = 1'b1; endmodule\n"
    if case == "conditional":
        _write(own.path, "sub", "`ifdef FAST\n" + logic + "`else\n" + logic + "`endif\n")
    if case == "local-helper":
        _write(dep.path, "sub", logic.replace("assign y = 1'b1;", "helper u(y);"))
        _write(dep.path, "helper", logic.replace("module sub", "module helper"))
        _write(spare.path, "helper", logic.replace("module sub", "module helper").replace("1'b1", "1'b0"))
    if case == "unused-duplicate":
        _write(own.path, "sub", logic)
        _write(own.path, "unused", "module unused; endmodule\n" + logic)
    generated_call = f"{INV} inv(.A(1'b0), .Y(z));" if generated else "assign z = 1'b1;"
    _write(own.path, "tb", f"""module tb;
        wire y, z;
        sub u(y);
        {generated_call}
        initial begin
          #1;
          if ({{y,z}} !== 2'b11) $fatal(1, "wrong output");
          $display("ordinary RTL checked"); $finish;
        end
        endmodule
    """)
    called = []

    def generate(pdk_, config, used):
        called.append(used)
        return INV_RTL, {"test": True}, []

    monkeypatch.setattr(fm, "models", generate)
    extra = gatelevel.rtl_inputs(prj, "l", "tb")
    assert called == ([{INV}] if generated else [])
    lint = rtl.lint(own.path, "tb", extra)
    if case == "missing":
        assert not lint["ok"]
        assert any(msg["code"] == "DEPMISSING" and "looked in l, d1, d2" in msg["message"]
                   for msg in lint["messages"]), lint
        return
    assert lint["ok"], lint
    if case == "local-helper":
        assert set(extra["dependencies"].public()) == {"d1"}
    jobs = Jobs()
    try:
        job = rtl.submit_sim(jobs, tmp_path, own.path, "tb", "Ordinary RTL", extra=extra)
        deadline = time.monotonic() + 60
        while job.status()["state"] in ("queued", "running") and time.monotonic() < deadline:
            time.sleep(0.1)
        assert job.status()["state"] == "done" and "ordinary RTL checked" in job.log(), job.log()
    finally:
        jobs.close()


TB = """`timescale 1ns/1ps
module tb;
  reg a=0, clk=0, rst=1;
  wire q;
  chain dut(.clk(clk), .a(a), .rst(rst), .q(q));
  integer errors=0;
  task check(input bit want);
    #2;
    if (q !== want) errors++;
  endtask
  initial begin
    #1; rst=0; check(0); rst=1; check(0);
    clk=1; check(1); a=1; check(1); clk=0; check(1);
    clk=1; check(0); clk=0; a=0; check(0); clk=1; check(1); rst=0; check(0);
    $display("errors=%0d",errors);
    if(errors) $fatal(1,"DFF mismatch");
    $finish;
  end
endmodule
"""


def test_sg13cmos5l_generated_models_through_lint_and_simulation(tmp_path, fresh_store, monkeypatch):
    pdks = installed_pdks()
    pdk = next((p for p in pdks.values() if p.name == "ihp-sg13cmos5l" and p.commit == COMMIT), None)
    if not pdk or not tools.xschem_library():
        pytest.skip("needs SG13CMOS5L e73adb40 and Xschem's devices library")
    if not tools.find("yosys") or not tools.find("verilator"):
        pytest.skip("needs optional Yosys (0.72 recommended) and Verilator")
    srv = Server(tmp_path / "projects", pdks, [tmp_path])
    srv.store.create("p", pdk.id).create_library("l")
    ctx = T.ToolCtx(srv, "p", actor="agent:t")
    assert not T.call(ctx, "open_changeset", {"title": "functional models", "reason": "test"})[1]

    def call(tool, cell="chain", **args):
        res, err = T.call(ctx, tool, {"lib": "l", "cell": cell, "reason": "test", **args})
        assert not err, res
        return json.loads(res)

    call("create_cell", views=["schematic"])
    for name, model, x in (("x0", INV, 0), ("x1", DFF, 350)):
        call("add_instance", symbol=f"sg13cmos5l_stdcells/{model}.sym", x=x, y=0,
             params={"name": name, "VDD": "vdd", "VSS": "vss"})
    for i, (pin, kind) in enumerate((("a", "ipin"), ("clk", "ipin"), ("rst", "ipin"),
                                     ("q", "opin"), ("vdd", "iopin"), ("vss", "iopin"))):
        call("add_instance", symbol=f"devices/{kind}.sym", x=-300, y=i * 100, params={"lab": pin})
    call("connect_nets", nets={"a": ["x0:A"], "n": ["x0:Y", "x1:D"], "clk": ["x1:CLK"],
                               "rst": ["x1:RESET_B"], "q": ["x1:Q"]}, style="label")
    call("write_rtl", cell="unrelated", text=f"module unrelated; {OTHER} spare(); endmodule")
    call("write_rtl", cell="tb", text=TB)

    prj = srv.project(ctx.work)
    lint = call("lint_rtl", cell="tb")
    assert lint["ok"], lint
    provenance = lint["gate_level"]["functional_model"]
    assert provenance["cells"] == sorted([INV, DFF])
    first = call("run_rtl_sim", cell="tb")
    job = srv.jobs.get(prj.path, first["job"])
    assert job.status()["state"] == "done" and "errors=0" in job.log(), job.log()
    snapshot = job.path / job.status()["functional_model_file"]
    assert job.status()["functional_model"] == provenance
    assert hashlib.sha256(snapshot.read_bytes()).hexdigest() == provenance["model_sha256"]

    # Make the tool report an out-of-range version without changing its actual conversion.
    run = fm._run
    monkeypatch.setattr(fm, "_run", lambda exe, args, timeout, **kw:
                        "Yosys 99.1 (test version)" if args == ["-V"] else run(exe, args, timeout, **kw))
    call("write_rtl", cell="tb", text=TB.replace("clk=1; check(1)", "clk=1; check(0)", 1))
    lint = call("lint_rtl", cell="tb")
    assert lint["ok"] and any(m["code"] == "YOSYSVERSION" for m in lint["messages"]), lint
    bad = call("run_rtl_sim", cell="tb")
    bad_job = srv.jobs.get(prj.path, bad["job"])
    assert bad_job.status()["state"] == "failed" and "errors=1" in bad_job.log(), bad_job.log()
    assert bad["warnings"] and "continuing" in bad_job.log()
    assert hashlib.sha256(snapshot.read_bytes()).hexdigest() == provenance["model_sha256"]

    res, err = T.call(ctx, "run_rtl_sim", {"lib": "l", "cell": "unrelated"})
    assert err and OTHER in res, res
