"""Integration constraints and stand-in declarations of placed cells (design/integration.py): a cell's intent says what
whoever places it must respect (a constraint with rule {type: integration, ports?}) and which behavioural model of the
same pins may stand in for it (a context item with rule {type: stand_in, cell, accuracy?}). The rules are validated
(a stand-in must exist and have the cell's pins in their order); the intent and design context of a cell that places
such cells, from its own library and from a dependency's, lists the constraints per instance with the nets at the
ports named, directly and inside other cells, and the stand-ins; a slow run, or one that asks, names the stand-ins it
did not use."""
import json
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import cellfiles  # noqa: E402
from undine.agents import agent_tools as T  # noqa: E402
from undine.design import integration, intent  # noqa: E402
from undine.store import cas, deps  # noqa: E402
from test_simresults import _need  # noqa: E402
from test_substitute import _op, _sch, _setup, _sym  # noqa: E402

COMMIT = "229914698b1f" + "0" * 28
PINS = ["in", "out", "vss"]
DIV_INTENT = {"items": [
    {"id": "c1", "kind": "constraint", "strength": "must", "text": "drive in from a low impedance",
     "reason": "R1 loads it", "rule": {"type": "integration", "ports": ["in", "out"]}},
    {"id": "c2", "kind": "constraint", "strength": "should", "text": "keep the load on out small"},     # not for the integrator
    {"id": "x1", "kind": "context", "text": "ideal model", "rule": {"type": "stand_in", "cell": "l/div_alt",
                                                                    "accuracy": "other ratio (3/4): wiring only"}}]}
PFD_INTENT = {"items": [
    {"id": "c1", "kind": "constraint", "strength": "must", "text": "flush with one edge on each input first",
     "rule": {"type": "integration", "ports": ["in"]}},
    {"id": "x1", "kind": "context", "text": "behavioural", "rule": {"type": "stand_in", "cell": "ip/pfd_beh",
                                                                    "accuracy": "ideal edges"}}]}


def _write_intent(lib: Path, cell: str, model: dict) -> None:
    intent.path_of(lib, cell).write_text(yaml.safe_dump(model, sort_keys=False))


def _install_dep(srv) -> Path:
    """A dependency ip as lib sync installs it: pfd (and its stand-in pfd_beh, same pins) with an intent of its own."""
    prj = srv.project("p")
    with prj.editing():
        prj.meta["libraries"]["ip"] = {"git": "https://example.invalid/ip.git", "rev": "v1"}
        prj.save()
    d = prj.path / deps.DEPS / "ip"
    d.mkdir(parents=True)
    (d / cas.MARKER).write_text(json.dumps({"git": "https://example.invalid/ip.git", "rev": "v1", "commit": COMMIT,
                                            "name": "ip"}))
    for cell in ("pfd", "pfd_beh"):
        cellfiles.at(d, f"{cell}.sym").write_text(_sym(PINS))
    _write_intent(d, "pfd", PFD_INTENT)
    return d


def _world():
    root, srv, lib, ctx = _setup()
    _write_intent(lib, "div", DIV_INTENT)
    _install_dep(srv)
    # top places the dependency's pfd and the own library's stage (a div inside)
    cellfiles.at(lib, "top.sch").write_text(_sch([
        ("ip/pfd/pfd.sym", {"name": "xp"}, {"in": "ref", "out": "up", "vss": "vss"}),
        ("l/stage/stage.sym", {"name": "xs"}, {"in": "up", "out": "o", "vss": "vss"})], ("ref", "o", "vss")))
    return root, srv, lib, ctx


def test_the_rules_are_validated():
    def msgs(items, design=None, views=None):
        model = {"items": items, **({"views": views} if views else {})}
        return [(p["level"], p["message"]) for p in intent.validate(model, design)]
    assert "integration" in intent.RULES and "stand_in" in intent.RULES
    assert msgs(DIV_INTENT["items"], {"instances": [], "nets": PINS, "ports": PINS, "cells": []}) == []
    # ports the cell does not have, ports that are not a list of names
    assert ("warning", "the cell has no port up") in msgs(
        [{"id": "c1", "kind": "constraint", "text": "t", "rule": {"type": "integration", "ports": ["up"]}}],
        {"instances": [], "nets": PINS, "ports": PINS, "cells": []})
    assert ("error", "an integration rule's ports is a list of the cell's port names") in msgs(
        [{"id": "c1", "kind": "constraint", "text": "t", "rule": {"type": "integration", "ports": "in"}}])
    # each rule is an item of its kind
    assert ("error", "an integration rule is an item of kind constraint") in msgs(
        [{"id": "x1", "kind": "context", "text": "t", "rule": {"type": "integration"}}])
    assert ("error", "a stand_in rule is an item of kind context") in msgs(
        [{"id": "c1", "kind": "constraint", "text": "t", "rule": {"type": "stand_in", "cell": "l/a"}}])
    # a stand-in names a lib/cell; without accuracy only a hint
    assert ("error", "a stand_in rule names its cell (lib/cell)") in msgs(
        [{"id": "x1", "kind": "context", "text": "t", "rule": {"type": "stand_in"}}])
    assert ("error", "a stand_in rule's cell is lib/cell, not 'div_alt'") in msgs(
        [{"id": "x1", "kind": "context", "text": "t", "rule": {"type": "stand_in", "cell": "div_alt"}}])
    assert [lv for lv, _ in msgs([{"id": "x1", "kind": "context", "text": "t",
                                   "rule": {"type": "stand_in", "cell": "l/a"}}])] == ["info"]
    # for the integrator: the cell intent, not a view's
    got = msgs([{"id": "g1", "kind": "goal", "text": "g"}], views={"schematic": {"items": [
        {"id": "c1", "kind": "constraint", "text": "t", "serves": ["g1"], "rule": {"type": "integration"}}]}})
    assert any("counts in the cell intent" in m for _, m in got)


def test_a_standin_must_exist_and_have_the_cells_pins():
    root, srv, lib, ctx = _world()
    for new, bad in (("l/div_alt", None), ("l/div_bad", "pins are not those of l/div in their order"),
                     ("l/nosuch", "no cell l/nosuch"), ("l/div", "does not stand in for itself"),
                     ("nolib/x", "no library nolib")):
        _write_intent(lib, "div", {"items": [{"id": "x1", "kind": "context", "text": "m",
                                              "rule": {"type": "stand_in", "cell": new, "accuracy": "a"}}]})
        probs = [p for p in srv.intent_view("p", "l", "div")["problems"] if p["level"] == "error"]
        assert (bad is None and not probs) or (len(probs) == 1 and bad in probs[0]["message"]), (new, probs)
    # a cell without a schematic (only its symbol) is checked too
    _write_intent(lib, "div_two", {"items": [{"id": "x1", "kind": "context", "text": "m",
                                              "rule": {"type": "stand_in", "cell": "l/div", "accuracy": "a"}}]})
    assert [p["message"] for p in srv.intent_view("p", "l", "div_two")["problems"] if p["level"] == "error"] == [
        "the stand-in cannot replace l/div_two in a run: substitute l/div_two -> l/div: the stand-in's pins are not those "
        "of l/div_two in their order (with vss). l/div_two: in out; l/div: in out vss"]
    # a dependency's stand-in of its own cell: checked the same way, read-only
    probs = srv.intent_view("p", "ip", "pfd")["problems"]
    assert not [p for p in probs if p["level"] == "error"], probs


def test_the_constraints_of_placed_cells_per_instance_own_library_and_dependency():
    root, srv, lib, ctx = _world()
    found = srv.instantiated("p", "l", "top")
    rows = {(r["instance"], r["cell"], r["id"]): r for r in found["integration"]}
    assert set(rows) == {("xp", "ip/pfd", "c1"), ("xs.x1", "l/div", "c1")}       # c2 is not for the integrator
    assert rows[("xp", "ip/pfd", "c1")] == {"instance": "xp", "cell": "ip/pfd", "id": "c1", "strength": "must",
                                           "text": "flush with one edge on each input first", "ports": {"in": "ref"},
                                           "depth": 1, "origin": "dep"}
    inside = rows[("xs.x1", "l/div", "c1")]          # inside stage, on stage's ports: top's nets at xs
    assert inside["depth"] == 2 and inside["ports"] == {"in": "up", "out": "o"} and inside["why"] == "R1 loads it"
    assert {(s["cell"], s["stand_in"], tuple(s["instances"])) for s in found["stand_ins"]} == \
        {("ip/pfd", "ip/pfd_beh", ("xp",)), ("l/div", "l/div_alt", ("xs.x1",))}
    # the testbench: div directly (x2) and inside the stage (x1.x1); one stand-in for both instances
    tb = srv.instantiated("p", "l", "tb")
    assert sorted((r["instance"], r["depth"], json.dumps(r["ports"])) for r in tb["integration"]) == \
        [("x1.x1", 2, '{"in": "in", "out": "o1"}'), ("x2", 1, '{"in": "in", "out": "o2"}')]
    assert [s["instances"] for s in tb["stand_ins"]] == [["x1.x1", "x2"]]
    # a cell that places nothing with such rules, and one without a schematic
    assert srv.intent_view("p", "l", "div")["instantiated"] is None
    assert srv.instantiated("p", "l", "div_alt") is not None and srv.instantiated("p", "ip", "pfd") is None


def test_get_intent_and_the_design_context_name_them():
    root, srv, lib, ctx = _world()
    res, err = T.call(ctx, "get_intent", {"lib": "l", "cell": "top"})
    assert not err, res
    got = json.loads(res)["instantiated"]
    assert got["counts"] == {"integration": 2, "direct": 1, "inside": 1}
    assert got["integration"][0]["instance"] == "xp" and "substitute" in got["note"]
    assert {s["stand_in"] for s in got["stand_ins"]} == {"ip/pfd_beh", "l/div_alt"}
    # filtered by ids: only with instantiated asked; all: every entry, uncut
    assert "instantiated" not in json.loads(T.call(ctx, "get_intent", {"lib": "l", "cell": "top", "ids": ["s1"]})[0])
    every = json.loads(T.call(ctx, "get_intent", {"lib": "l", "cell": "top", "instantiated": "all"})[0])["instantiated"]
    assert len(every["integration"]) == 2 and every["cells"] == 3
    res, err = T.call(ctx, "get_design_context", {"lib": "l", "cell": "top", "overview": False})
    assert not err, res
    assert "## Constraints of the cells top places (for you as their integrator: 1 on instances placed here, 1 inside" in res
    assert "xp (ip/pfd) c1 [must]: flush with one edge on each input first | ports in=ref" in res
    assert "xs.x1 (l/div, inside) c1 [must]: drive in from a low impedance | ports in=up, out=o | why: R1 loads it" in res
    assert "stand-in for ip/pfd (1 instance): ip/pfd_beh, ideal edges (substitute {'ip/pfd': 'ip/pfd_beh'})" in res
    # a long list is cut, with the way to get all
    many = {"integration": [{"instance": f"x{i}", "cell": "l/div", "id": "c1", "strength": "must", "text": "t",
                             "depth": 1, "origin": "project"} for i in range(30)], "stand_ins": []}
    assert integration.lines(many)[-1] == "… 18 more (get_intent with instantiated: all lists them all)"
    assert integration.summary(many)["not_shown"].startswith("10 more constraints")


def test_a_slow_or_asking_run_names_the_standins_it_did_not_use():
    root, srv, lib, ctx = _world()
    probes = [{"id": "s1", "lib": "l", "testbench": "tb", "substitute": {}}]
    quick = {"rows": [], "pending": [], "failures": []}
    assert T._spec_stand_ins(ctx, {}, probes, quick) == {}
    got = T._spec_stand_ins(ctx, {}, probes, {**quick, "pending": [{"testbench": "tb"}]})["stand_ins"]
    assert got["why"] == "some runs are still going" and got["available"] == [
        {"cell": "l/div", "stand_in": "l/div_alt", "accuracy": "other ratio (3/4): wiring only", "testbench": "l/tb",
         "instances": ["x1.x1", "x2"]}]
    assert T._spec_stand_ins(ctx, {"stand_ins": True}, probes, quick)["stand_ins"]["why"] == "asked"
    # one the spec already runs with is not named again
    assert T._spec_stand_ins(ctx, {"stand_ins": True}, [{**probes[0], "substitute": {"l/div": "l/div_alt"}}], quick) == {}


def test_run_simulation_names_the_standins_when_asked():
    _need()
    root, srv, lib, ctx = _world()
    r = _op(ctx, stand_ins=True)
    assert r["stand_ins"]["available"][0]["stand_in"] == "l/div_alt" and r["stand_ins"]["why"] == "asked"
    assert "stand_ins" not in _op(ctx)                                      # quick, not asked: nothing
    assert "stand_ins" not in _op(ctx, stand_ins=True, substitute={"l/div": "l/div_alt"})    # already used


def test_a_wide_hierarchy_reads_each_cell_once_and_is_bounded():
    """h1 places 8 div, h2 8 h1, ... h5 8 h4: 32768 div instances. Each cell's contents are read once and reused per
    instance; the rows kept are bounded (cut says so); nets inside a placed cell that do not reach its pins are named
    by their path."""
    import time
    root, srv, lib, ctx = _world()
    prev = "div"
    for k in range(1, 6):
        cellfiles.at(lib, f"h{k}.sch").write_text(_sch([(f"l/{prev}/{prev}.sym", {"name": f"x{i}"},
                                                         {"in": "in", "out": f"o{i}", "vss": "vss"}) for i in range(8)],
                                                       ("in", "out", "vss")))
        cellfiles.at(lib, f"h{k}.sym").write_text(_sym(PINS))
        prev = f"h{k}"
    rows = {r["instance"]: r for r in srv.instantiated("p", "l", "h2")["integration"]}
    assert len(rows) == 64 and rows["x0.x1"]["ports"] == {"in": "in", "out": "x0.o1"} and rows["x0.x1"]["depth"] == 2
    t = time.time()
    found = srv.instantiated("p", "l", "h5")
    view = srv.intent_view("p", "l", "h5")["instantiated"]
    assert time.time() - t < 10
    assert len(found["integration"]) == integration.MAX_ROWS and "more than" in found["cut"]
    assert found["stand_ins"][0]["count"] == 8 ** 5 and len(found["stand_ins"][0]["instances"]) == integration.MAX_PATHS
    assert view["cut"] == found["cut"] and view["stand_ins"][0]["instances_not_shown"] == 8 ** 5 - 8
    assert integration.lines(found)[-1].startswith("(not complete: ")


def test_a_standin_that_a_run_would_refuse_is_marked_and_not_offered():
    root, srv, lib, ctx = _world()
    _write_intent(lib, "div", {"items": [{"id": "x1", "kind": "context", "text": "m",
                                          "rule": {"type": "stand_in", "cell": "l/div_bad", "accuracy": "a"}}]})
    st = srv.instantiated("p", "l", "tb")["stand_ins"]
    assert len(st) == 1 and "pins are not those of l/div" in st[0]["invalid"]
    assert "declared but not usable" in integration.lines({"integration": [], "stand_ins": st})[0]
    probes = [{"id": "s1", "lib": "l", "testbench": "tb", "substitute": {}}]
    assert T._spec_stand_ins(ctx, {"stand_ins": True}, probes, {"rows": [], "pending": [], "failures": []}) == {}


def test_slow_runs_name_the_standins(monkeypatch):
    _need()
    root, srv, lib, ctx = _world()
    r = _op(ctx)
    st = T._job_status(ctx, r["job"])                    # the job status the spec hint reads
    assert st["state"] == "done" and "seconds" in st
    monkeypatch.setattr(T, "SLOW_S", 0.0)
    assert _op(ctx)["stand_ins"]["why"].startswith("the run took ")
    probes = [{"id": "s1", "lib": "l", "testbench": "tb", "substitute": {}}]
    got = T._spec_stand_ins(ctx, {}, probes, {"rows": [{"runs": [{"job": r["job"]}]}], "pending": [], "failures": []})
    assert got["stand_ins"]["why"].startswith("a run took ")
    monkeypatch.setattr(T, "SLOW_S", 1e9)
    srv.jobs.get(srv.project("p").path, r["job"]).set(timed_out=True)
    got = T._spec_stand_ins(ctx, {}, probes, {"rows": [], "pending": [], "failures": [{"job": r["job"]}]})
    assert got["stand_ins"]["why"] == "a run reached its time limit"
    # started with a short wait to collect later: not slow, no hint unless asked
    monkeypatch.setattr(T, "WAIT_S", 150)
    monkeypatch.setattr(srv.jobs, "status", lambda job: {"state": "running"})
    pending = _op(ctx, wait_s=0)
    assert pending.get("state") in ("running", "queued", None) and "stand_ins" not in pending
    assert _op(ctx, wait_s=0, stand_ins=True)["stand_ins"]["why"] == "asked"
