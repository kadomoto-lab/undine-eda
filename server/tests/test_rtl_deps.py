"""Dependency RTL for a project's own RTL (rtl.resolve): a top or testbench of the project's library that instantiates
modules of a dependency library is linted, simulated and hardened with the files of the modules it needs (and only
those), taken read-only from the dependency; a module in two dependencies or in none is refused with what to do, and
the files taken pass the trust gate like a dependency's own top."""
import json
import shutil
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fastapi.testclient import TestClient  # noqa: E402
from undine import tools  # noqa: E402
from undine.agents import agent_tools as T  # noqa: E402
from undine.design import gatelevel, librelane, rtl  # noqa: E402
from undine.server.api import Server, create_app  # noqa: E402
from undine.store import cas, deps, trust  # noqa: E402
import cellfiles  # noqa: E402
from test_librelane import _macro_run, _template  # noqa: E402

COMMIT = "229914698b1f" + "0" * 28

SYNC2 = """module dig_sync2 (input logic clk, input logic d, output logic q);
  logic m;
  always_ff @(posedge clk) begin m <= d; q <= m; end
endmodule
"""
UART = """// the core: a two-stage synchronizer on rx
module dig_uart (input logic clk, input logic rx, output logic rx_s);
  dig_sync2 u_sync (.clk(clk), .d(rx), .q(rx_s));
endmodule
"""
APB_UART = """module dig_apb_uart #(parameter int W = 8) (input logic clk, input logic rx, output logic rx_s);
  dig_uart u_core (.clk(clk), .rx(rx), .rx_s(rx_s));
endmodule
"""
UNUSED = """module dig_unused (input logic a);
  initial $c("system(\\"touch x\\");");
endmodule
"""
SOC = """module soc_top (input logic clk, input logic rx, output logic rx_s);
  dig_apb_uart #(.W(8)) u_uart (.clk(clk), .rx(rx), .rx_s(rx_s));
endmodule
"""
TB = """`timescale 1ns/1ps
module tb_soc;
  logic clk = 0, rx = 0, rx_s;
  soc_top dut (.clk(clk), .rx(rx), .rx_s(rx_s));
  always #5 clk = ~clk;
  initial begin
    #12 rx = 1;
    #30 $display("rx_s=%0d", rx_s);
    if (rx_s !== 1'b1) $error("rx_s did not follow rx");
    $finish;
  end
endmodule
"""


@pytest.fixture(autouse=True)
def _store(fresh_store):
    return fresh_store


def _server(tmp_path: Path) -> Server:
    root = tmp_path / "projects"
    srv = Server(root, {}, [root])
    srv.store.create("p", None).create_library("l")
    return srv


def _install(srv: Server, local: str, files: dict[str, str]) -> Path:
    """A dependency as lib sync installs it, made by hand: named in project.json, its files in .undine/deps/<local>
    with the install marker."""
    prj = srv.project("p")
    with prj.editing():
        prj.meta["libraries"][local] = {"git": f"https://example.invalid/{local}.git", "rev": "v1"}
        prj.save()
    d = prj.path / deps.DEPS / local
    d.mkdir(parents=True)
    (d / cas.MARKER).write_text(json.dumps({"git": f"https://example.invalid/{local}.git", "rev": "v1",
                                            "commit": COMMIT, "name": local}))
    cellfiles.write(d, files)
    return d


def _project(tmp_path: Path):
    srv = _server(tmp_path)
    dig = _install(srv, "dig", {"dig_sync2.sv": SYNC2, "dig_uart.sv": UART, "dig_apb_uart.sv": APB_UART,
                                "dig_unused.sv": UNUSED})
    lib = srv.project("p").library("l").path
    cellfiles.write(lib, {"soc_top.sv": SOC, "tb_soc.sv": TB})
    return srv, dig, lib


def _need_verilator():
    if not tools.find("verilator"):
        pytest.skip("Verilator is not installed")


def _wait(job, limit: float = 300) -> dict:
    t = time.time() + limit
    while job.status()["state"] in ("queued", "running") and time.time() < t:
        time.sleep(0.2)
    return job.status()


def test_only_the_modules_the_top_needs_are_taken_from_the_dependency(tmp_path):
    srv, dig, lib = _project(tmp_path)
    prj = srv.project("p")
    assert rtl.dependency_libs(prj, "l") == {"dig": dig}
    dep = rtl.resolve(lib, "soc_top", rtl.dependency_libs(prj, "l"))
    assert [(n, f.name) for n, f in dep.files] == [("dig", "dig_apb_uart.sv"), ("dig", "dig_uart.sv"),
                                                   ("dig", "dig_sync2.sv")]         # not dig_unused
    assert dep.public() == {"dig": ["dig_apb_uart/dig_apb_uart.sv", "dig_uart/dig_uart.sv", "dig_sync2/dig_sync2.sv"]}
    assert dep.dests()[0][1] == "deps/dig/dig_apb_uart.sv"
    extra = gatelevel.rtl_inputs(prj, "l", "tb_soc")                  # the testbench reaches them through soc_top
    assert [f.name for f in extra["dependencies"].paths()] == ["dig_apb_uart.sv", "dig_uart.sv", "dig_sync2.sv"]
    # the library's own RTL is still every cell's file, as before
    assert [f.name for f in rtl.sources(lib)] == ["soc_top.sv", "tb_soc.sv"]
    # a dependency's own top reads its library as it did: nothing taken from elsewhere
    assert not gatelevel.rtl_inputs(prj, "dig", "dig_apb_uart")["dependencies"]


def test_lint_and_simulation_read_the_dependency_rtl(tmp_path):
    _need_verilator()
    srv, dig, lib = _project(tmp_path)
    c = TestClient(create_app(srv, None))
    lint = c.post("/api/p/p/l/l/c/soc_top/rtl/lint").json()
    assert lint["ok"], lint
    assert "deps/dig/dig_sync2.sv" in lint["files"] and "deps/dig/dig_unused.sv" not in lint["files"]
    assert lint["dependencies"]["dig"][0] == "dig_apb_uart/dig_apb_uart.sv"
    st = c.post("/api/p/p/rtl-sim", json={"lib": "l", "cell": "tb_soc"}).json()
    job = srv.jobs.get(srv.project("p").path, st["id"])
    st = _wait(job)
    assert st["state"] == "done", st
    assert "rx_s=1" in st["summary"]["printed"] and st["summary"]["errors"] == []
    assert (job.path / "src" / "deps" / "dig" / "dig_uart.sv").read_text() == UART      # the job keeps what it read
    assert st["dependencies"]["dig"][1] == "dig_uart/dig_uart.sv"
    # the agent's tools take the same files
    ctx = T.ToolCtx(srv, "p", actor="agent:t")
    r = json.loads(T.call(ctx, "lint_rtl", {"lib": "l", "cell": "soc_top"})[0])
    assert r["ok"] and "deps/dig/dig_apb_uart.sv" in r["files"], r


def test_a_module_in_two_dependencies_or_in_none_is_refused(tmp_path):
    srv, dig, lib = _project(tmp_path)
    prj = srv.project("p")
    # a second dependency with its own dig_sync2: dig_uart still takes dig's (its own library's) ...
    _install(srv, "other", {"dig_sync2.sv": SYNC2.replace("q <= m", "q <= d")})
    prj = srv.project("p")
    dep = gatelevel.rtl_inputs(prj, "l", "soc_top")["dependencies"]
    assert [(n, f.name) for n, f in dep.files][-1] == ("dig", "dig_sync2.sv")
    # ... but a top of the project that instantiates it is ambiguous
    cellfiles.write(lib, {"sync_top.sv": "module sync_top (input logic clk, d, output logic q);\n"
                                         "  dig_sync2 u (.clk(clk), .d(d), .q(q));\nendmodule\n"})
    with pytest.raises(rtl.SourceError, match=r"dig_sync2 \(l/sync_top/sync_top.sv instantiates it\) is defined in "
                                              r"more than one dependency library: dig \(dig/dig_sync2/dig_sync2.sv\), "
                                              r"other \(other/dig_sync2/dig_sync2.sv\)"):
        gatelevel.rtl_inputs(prj, "l", "sync_top")
    c = TestClient(create_app(srv, None))
    r = c.post("/api/p/p/l/l/c/sync_top/rtl/lint")
    assert r.status_code == 400 and "more than one dependency library" in r.text, r.text
    ctx = T.ToolCtx(srv, "p", actor="agent:t")
    res, err = T.call(ctx, "run_rtl_sim", {"lib": "l", "cell": "sync_top"})
    assert err and "more than one dependency library" in res

    # a module defined nowhere names what was looked in; one inside `ifdef, or a standard cell, is no finding
    cellfiles.write(lib, {"lost.sv": "module lost (input logic a);\n  nowhere_mod u (.a(a));\n"
                                     "  function automatic my_t f(input a); endfunction\nendmodule\n"})
    with pytest.raises(rtl.SourceError, match=r"module nowhere_mod \(l/lost/lost.sv instantiates it\) is defined in "
                                              r"no library: looked in l, dig, other"):
        gatelevel.rtl_inputs(prj, "l", "lost")
    cellfiles.write(lib, {"lost.sv": "module lost (input logic a);\n`ifdef FPGA\n  nowhere_mod u (.a(a));\n`endif\n"
                                     '  initial $display("x y(");\nendmodule\n'})
    assert not gatelevel.rtl_inputs(prj, "l", "lost")["dependencies"]
    # a file taken that defines a module the project's library defines too
    cellfiles.write(lib, {"apb.sv": "module apb (input logic clk, rx, output logic rx_s);\n"
                                                           "  dig_uart u (.clk(clk), .rx(rx), .rx_s(rx_s));\nendmodule\n"})
    shutil.rmtree(prj.path / deps.DEPS / "other")
    with prj.editing():
        del prj.meta["libraries"]["other"]
        prj.save()
    prj = srv.project("p")
    cellfiles.write(dig, {"dig_uart.sv": UART + SYNC2.replace("dig_sync2", "dig_sync3")})
    cellfiles.write(lib, {"dig_sync3.sv": SYNC2.replace("dig_sync2", "dig_sync3")})
    with pytest.raises(rtl.SourceError, match=r"dig/dig_uart/dig_uart.sv \(needed for apb\) defines module dig_sync3, "
                                              r"which l/dig_sync3/dig_sync3.sv defines too"):
        gatelevel.rtl_inputs(prj, "l", "apb")


def test_dependency_files_that_are_taken_pass_the_trust_gate(tmp_path, monkeypatch):
    srv, dig, lib = _project(tmp_path)
    prj = srv.project("p")
    monkeypatch.setattr(rtl, "verilator", lambda: shutil.which("false") or "/bin/false")   # never builds anything
    # dig_unused's $c is in no file soc_top needs: nothing is refused for it
    extra = gatelevel.rtl_inputs(prj, "l", "tb_soc")
    _wait(rtl.submit_sim(srv.jobs, prj.path, lib, "tb_soc", "t", extra=extra))
    runs = lambda: sorted((prj.path / "runs").iterdir()) if (prj.path / "runs").is_dir() else []
    assert len(runs()) == 1
    # once a file the top takes has it, simulation is refused before anything is copied, and lint for an `include
    cellfiles.write(dig, {"dig_uart.sv": UART.replace("endmodule", '  initial $c("x");\nendmodule')})
    with pytest.raises(trust.UntrustedContent) as e:
        rtl.submit_sim(srv.jobs, prj.path, lib, "tb_soc", "t", extra=gatelevel.rtl_inputs(prj, "l", "tb_soc"))
    assert [(f, x.kind) for f, x in e.value.findings] == [("dig/dig_uart/dig_uart.sv", "rtl_c")]
    assert len(runs()) == 1
    cellfiles.write(dig, {"dig_sync2.sv": '`include "/etc/hostname"\n' + SYNC2})
    with pytest.raises(trust.UntrustedContent) as e:
        rtl.lint(lib, "soc_top", gatelevel.rtl_inputs(prj, "l", "soc_top"))
    assert [(f, x.kind) for f, x in e.value.findings] == [("dig/dig_sync2/dig_sync2.sv", "rtl_path")]
    ctx = T.ToolCtx(srv, "p", actor="agent:t")
    with pytest.raises(T.ToolError, match="not trusted.*an agent cannot"):
        T.lint_rtl(ctx, {"lib": "l", "cell": "soc_top"})
    c = TestClient(create_app(srv, None))
    r = c.post("/api/p/p/rtl-sim", json={"lib": "l", "cell": "tb_soc"})
    assert r.status_code == 403 and r.json()["code"] == "untrusted", r.text
    # a person trusts the dependency: it runs
    trust.set_trusted(prj, trust.key_of(dig), True)
    _wait(rtl.submit_sim(srv.jobs, prj.path, lib, "tb_soc", "t", extra=gatelevel.rtl_inputs(prj, "l", "tb_soc")))
    assert len(runs()) == 2


def _fake_pdk(monkeypatch, prj, tmp_path):
    pdk = type("P", (), {"name": "sky130A", "root": tmp_path / "pdk" / "sky130A", "id": "sky130A@test",
                         "family": "sky130", "version": "test", "lyp": None, "xschem_dir": None})()
    monkeypatch.setattr(type(prj), "pdk", property(lambda self: pdk))


def test_librelane_takes_the_dependency_rtl_into_its_sources(tmp_path, monkeypatch):
    srv, dig, lib = _project(tmp_path)
    prj = srv.project("p")
    path = prj.path
    flow = librelane.save_flow(path, "soc", {"top": {"lib": "l", "cell": "soc_top"}, "clock": {"port": "clk", "period_ns": 20},
                                             "caravel": {"role": "macro"}})
    deps_ = librelane.flow_deps(prj, flow)
    assert deps_ == {"dig": dig}
    assert [f.name for f in librelane.design_sources(lib, "soc_top")] == ["soc_top.sv"]          # as before
    assert [f.name for f in librelane.design_sources(lib, "soc_top", deps_)] == \
        ["soc_top.sv", "dig_apb_uart.sv", "dig_uart.sv", "dig_sync2.sv"]
    cellfiles.write(lib, {"soc_top.sv": SOC.replace("input logic clk,", "`ifdef USE_POWER_PINS\n inout vccd1, inout vssd1,\n"
                                                                       "`endif\n input logic clk,")})
    ed = srv.intent_editor("p", "l", "soc_top")
    for port in ("clk", "rx", "rx_s"):
        ed.set_port(port, {"side": "auto"})
    assert librelane.requirements(flow, lib, ed.model(), path, None, deps_) == []
    d = librelane.derive(flow, lib, ed.model(), "sky130A", path, None, deps_)
    assert d["config"]["VERILOG_FILES"] == ["dir::src/soc_top.sv", "dir::src/deps/dig/dig_apb_uart.sv",
                                            "dir::src/deps/dig/dig_uart.sv", "dir::src/deps/dig/dig_sync2.sv"]
    assert d["config"]["VDD_NETS"] == ["vccd1"]                                                 # the macro role
    assert {x["variable"]: x["derived_from"] for x in d["derived"]}["VERILOG_FILES"] == ["flow.top", "rtl", "dependency.dig"]
    assert ("src/deps/dig/dig_uart.sv" in {r for _, r in d["copies"]})

    # the HTTP check and the agent's check_flow show them; a run copies them into src/deps/
    _fake_pdk(monkeypatch, prj, tmp_path)
    c = TestClient(create_app(srv, None))
    chk = c.get("/api/p/p/flows/soc/check").json()
    assert chk["missing"] == [] and chk["dependencies"]["dig"][2] == "dig_sync2/dig_sync2.sv", chk
    assert "dir::src/deps/dig/dig_sync2.sv" in chk["config"]["VERILOG_FILES"]
    ctx = T.ToolCtx(srv, "p", actor="agent:t")
    assert json.loads(T.call(ctx, "check_flow", {"flow": "soc"})[0])["dependencies"] == chk["dependencies"]
    started = []
    monkeypatch.setattr(librelane, "_run", lambda *a: started.append(a))
    monkeypatch.setenv("UNDINE_LIBRELANE", "librelane")
    st = c.post("/api/p/p/flows/soc/run").json()
    run = srv.jobs.get(path, st["id"]).path
    assert (run / "src" / "deps" / "dig" / "dig_apb_uart.sv").read_text() == APB_UART
    assert not (run / "src" / "deps" / "dig" / "dig_unused.sv").exists() and st["dependencies"]["dig"]
    # an untrusted finding in a file taken refuses the run, before any run directory
    cellfiles.write(dig, {"dig_uart.sv": '`include "/etc/hostname"\n' + UART})
    r = c.post("/api/p/p/flows/soc/run")
    assert r.status_code == 403 and r.json()["code"] == "untrusted", r.text
    assert [(f["file"], f["kind"]) for f in r.json()["findings"]] == [("dig/dig_uart/dig_uart.sv", "rtl_path")]
    assert len(list((path / "runs").iterdir())) == 1
    # a module in two dependencies is what the flow is missing
    cellfiles.write(dig, {"dig_uart.sv": UART})
    _install(srv, "other", {"dig_apb_uart.sv": APB_UART})
    missing = librelane.requirements(flow, lib, ed.model(), path, None, librelane.flow_deps(srv.project("p"), flow))
    assert [m["entry"] for m in missing] == ["rtl"] and "more than one dependency library" in missing[0]["message"]


def test_a_caravel_wrapper_takes_dependency_glue_but_not_its_macros(tmp_path):
    srv, dig, lib = _project(tmp_path)
    prj = srv.project("p")
    path = prj.path
    tpl = _template(tmp_path)
    # the macro is the dependency's dig_apb_uart hardened in this project; dig_sync2 is soft glue in the wrapper
    cellfiles.write(lib, {"user_project_wrapper.v": "module user_project_wrapper (input wb_clk_i, input a, output y, z);\n"
                                                    "  dig_apb_uart mprj (.clk(wb_clk_i), .rx(a), .rx_s(y));\n"
                                                    "  dig_sync2 u_glue (.clk(wb_clk_i), .d(a), .q(z));\n"
                                                    "  soc_top u_own (.clk(wb_clk_i), .rx(a), .rx_s());\nendmodule\n"})
    _macro_run(path, "uart", "dig_apb_uart")
    wrapper = librelane.save_flow(path, "wrapper", {"top": {"lib": "l", "cell": "user_project_wrapper"}, "caravel": {
        "role": "wrapper", "template": str(tpl), "macros": [{"flow": "uart", "instance": "mprj", "location": [60, 15]}]}})
    deps_ = librelane.flow_deps(prj, wrapper)
    assert librelane.requirements(wrapper, lib, None, path, None, deps_) == []
    d = librelane.derive(wrapper, lib, None, "sky130A", path, None, deps_)
    assert d["config"]["VERILOG_FILES"] == [str(tpl / "verilog/rtl/defines.v"), "dir::src/user_project_wrapper.v",
                                            "dir::src/deps/dig/dig_sync2.sv"]       # not the macro's RTL, nor soc_top's
    assert ("src/deps/dig/dig_sync2.sv" in {r for _, r in d["copies"]}) and "dig_apb_uart" in d["config"]["MACROS"]
    # without dependencies the wrapper is read as before
    assert librelane.derive(wrapper, lib, None, "sky130A", path)["config"]["VERILOG_FILES"] == \
        [str(tpl / "verilog/rtl/defines.v"), "dir::src/user_project_wrapper.v"]
