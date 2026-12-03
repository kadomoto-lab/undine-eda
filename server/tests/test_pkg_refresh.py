"""Phase 5 of docs/design/packages.md, Cells across versions: a dependency update in a changeset refreshes the layout
copies of the old version (each copied cell whose content is still the old version's is replaced by the new
version's, its subcells with it) and lists the copies it does not replace (edited, held, renamed ...), with the DRC
and LVS of the cells placing them outdated and required in the changeset.

Every repository is local, under the test's directory (a --dep-root); the tools are fixed; nothing here uses the
network or ~/.undine."""
import contextlib
import json
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
kdb = pytest.importorskip("klayout.db")
from fastapi.testclient import TestClient  # noqa: E402
import test_pkg_review as pr  # noqa: E402
from undine.layouts import layoutstore, refresh  # noqa: E402
from undine.layouts.layout import tree_content  # noqa: E402
from undine.server.api import create_app  # noqa: E402
from undine.store import changeset as csmod, depreview, deps, oplog, provenance  # noqa: E402
from undine.store.changeset import PROJECT_LOG, ChangesetError  # noqa: E402

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="needs git")

_store = pr._store
_tools_here = pr._tools_here


def _ip_layout(width: int, amp_width: int = 200, cells=("unit", "comp", "amp")) -> kdb.Layout:
    """ip's layout cells: unit (a box `width` wide), comp (a box and unit), amp (a box and unit)."""
    ly = kdb.Layout()
    ly.dbu = 0.001
    li = ly.layer(68, 20)
    unit = ly.create_cell("unit")
    unit.shapes(li).insert(kdb.Box(0, 0, width, 100))
    if "comp" in cells:
        comp = ly.create_cell("comp")
        comp.shapes(li).insert(kdb.Box(0, 0, width * 3, 50))
        comp.insert(kdb.CellInstArray(unit.cell_index(), kdb.Trans(0, 200)))
    if "amp" in cells:
        amp = ly.create_cell("amp")
        amp.shapes(li).insert(kdb.Box(0, 0, amp_width, 40))
        amp.insert(kdb.CellInstArray(unit.cell_index(), kdb.Trans(0, 300)))
    return ly


def _release(d: Path, version: str, ly: kdb.Layout | None, files: dict | None = None) -> Path:
    """Version `version` of ip in repository `d`: its symbols, its layout cells written as cell files (the ones of
    the version before removed first), committed and tagged."""
    if d.is_dir():
        for f in layoutstore.cell_files(d):
            f.unlink()
    else:
        d.mkdir(parents=True)
        pr._git(d, "init", "-q")
    if ly is not None:
        layoutstore.write(d, ly, {})
    return pr._release(d, version, {"comp.sym": pr.SYM, "amp.sym": pr.SYM, **(files or {})})


def _two_versions(tmp_path: Path, **v11) -> Path:
    ip = _release(tmp_path / "ip", "1.0.0", _ip_layout(100))
    _release(ip, "1.1.0", v11.pop("layout", _ip_layout(150, 250)), v11.pop("files", None))
    return ip


def _open(srv, cs, ip, tmp_path):
    """A changeset of p with ip 1.0.0 added: (cid, P, client)."""
    meta = cs.create("p", "ip", "", "user")
    cid, P = meta["id"], meta["preview"]
    pr._add(cs, cid, ip, tmp_path)
    return cid, P, TestClient(create_app(srv, None))


def _place(cl, P: str, cell: str, x: int = 0) -> None:
    r = cl.post(f"/api/p/{P}/l/l/layout/top/place-from", json={"lib": "ip", "cell": cell, "x": x, "y": 0})
    assert r.status_code == 200, r.text


def _update(cs, cid, tmp_path, rev="v1.1.0"):
    return cs.dep_op("p", cid, "update", {"name": "ip", "rev": rev}, "user", "newer", local_roots=[tmp_path.resolve()])


def _tree(ly: kdb.Layout, name: str) -> str:
    return tree_content(ly, ly.cell(name))


def _by_cell(refresh_out: dict) -> dict:
    return {c["cell"]: c for c in refresh_out["copies"]}


# ------------------------------------------------------------------ the acceptance row


def test_place_records_the_package_origin(tmp_path):
    root, srv, cs = pr._setup(tmp_path)
    ip = _two_versions(tmp_path)
    cid, P, cl = _open(srv, cs, ip, tmp_path)
    _place(cl, P, "comp")
    entry = deps.read_lock(srv.project(P).path)["libraries"]["ip"]
    rec = next(r for r in reversed(srv.oplog(P, "l").read(limit=None)) if r.get("effects")
               and r["effects"][0].get("k") == "c")
    srcs = {e["cell"]: e["src"] for e in rec["effects"]}
    assert set(srcs) == {"comp", "unit"}
    want = {"lib": "ip", "tree": entry["tree"], "commit": entry["commit"]}
    if entry.get("package") and entry.get("version"):
        want["package"] = f"{entry['package']}@{entry['version']}"
    assert srcs["comp"] == want and srcs["unit"] == want
    assert deps.copy_origin(srv.project(P), "l") == {"lib": "l"}            # a project library: its name only


def test_update_refreshes_the_copy_and_outdates_lvs(tmp_path):
    """The phase 5 row, first half: after an update the copied cell is refreshed in the changeset, the layout of the
    cell placing it changed (its LVS outdated) and its DRC and LVS are required there. The copy itself (l/comp) has
    no schematic in l, so it has no LVS slot of its own: the cell placing it, l/top, has."""
    root, srv, cs = pr._setup(tmp_path)
    ip = _two_versions(tmp_path)
    cid, P, cl = _open(srv, cs, ip, tmp_path)
    _place(cl, P, "comp")
    db = srv.db(P, "l")
    status = {"kind": "lvs", "inputs": {"design": [provenance.layout_entry(db, "l", "top")]}}
    assert "layout of l/top changed" not in provenance.freshness(srv, P, status)["changed"]
    up = _update(cs, cid, tmp_path)
    new = _ip_layout(150, 250)
    db = srv.db(P, "l")
    assert _tree(db.layout, "comp") == _tree(new, "comp")
    assert _tree(db.layout, "unit") == _tree(new, "unit") and db.layout.cell("unit$1") is None   # in place
    rf = up["refresh"]
    got = _by_cell(rf)
    assert got["comp"]["do"] == "refreshed" and got["comp"]["placed_by"] == ["top"]
    assert got["unit"]["do"] == "refreshed" and got["unit"]["placed_by"] == ["comp", "top"]
    assert rf["failed"] == [] and rf["copies_more"] == 0
    assert rf["refreshed_count"] == 2 and rf["kept_count"] == 0
    # the update's used_by in a changeset only names the copies: the refresh after it says what became of them
    assert "l/comp (layout) is a copy of ip/comp" in up["result"]["used_by"]
    assert not any("not refreshed by this command" in u for u in up["result"]["used_by"])
    fr = provenance.freshness(srv, P, status)
    assert fr["fresh"] is False and "layout of l/top changed" in fr["changed"]
    g = cs.get("p", cid)
    slots = {(v["lib"], v["cell"], v["kind"]) for v in g["verify"]}
    assert ("l", "top", "lvs") in slots and not any(c == "comp" and k == "lvs" for _, c, k in slots)
    # the refresh is the update's operation: its records share the dependency record's opid, and op.end is its last
    lrecs = [r for r in srv.oplog(P, "l").read(limit=None) if r["op"] == "dep_update"]
    assert lrecs and {r["opid"] for r in lrecs} == {up["op"]["opid"]}
    assert all(r["args"]["refresh"] for r in lrecs)
    assert up["op"]["end"] > up["op"]["gseq"]
    assert max(r["gseq"] for _, r in cs._all_records(cs._load("p", cid))) == up["op"]["end"]
    # the review row says it too, and the agent's get_changeset
    [_, row] = g["deps"]
    assert row["refresh"] == rf
    from undine.agents import agent_tools as T
    ctx = T.ToolCtx(srv, "p", actor="agent:a", owner="mcp:s1:a", owner_kind="mcp")
    out = json.loads(T.call(ctx, "get_changeset", {"id": cid})[0])
    assert {c["cell"] for c in out["dependencies"][1]["layout_copies"]} == {"comp", "unit"}
    # the real project is untouched
    assert srv.db("p", "l").layout.cell("comp") is None


def test_a_copy_placed_before_the_changeset_requires_the_checks_above_it(tmp_path):
    """A copy placed in the project before the update's changeset opened: the changeset has no verify slot until the
    refresh, which changes the layout of the cell placing it (placed_by), so its DRC and LVS are required."""
    root, srv, cs = pr._setup(tmp_path)
    ip = _two_versions(tmp_path)
    deps.add(srv.project("p"), "ip", str(ip), "v1.0.0", local_roots=[tmp_path.resolve()])
    _place(TestClient(create_app(srv, None)), "p", "comp")
    srv.db("p", "l").save()
    cid = cs.create("p", "ip", "", "user")["id"]
    assert {(v["lib"], v["cell"], v["kind"]) for v in cs.get("p", cid)["verify"]} == set()
    up = _update(cs, cid, tmp_path)
    assert _by_cell(up["refresh"])["comp"]["placed_by"] == ["top"]
    slots = {(v["lib"], v["cell"], v["kind"]) for v in cs.get("p", cid)["verify"]}
    assert {("l", "top", "lvs"), ("l", "top", "drc")} <= slots


def test_a_layout_that_cannot_be_read_is_listed_without_machine_paths(tmp_path):
    """A version whose layout file is no layout: the refresh lists it as failed, and what it says (committed with the
    design in the project log, handed to agents) holds no path of this machine."""
    from undine.home import home, store_root
    root, srv, cs = pr._setup(tmp_path)
    ip = _two_versions(tmp_path, files={"comp.oas": "not a layout\n"})
    cid, P, cl = _open(srv, cs, ip, tmp_path)
    _place(cl, P, "comp")
    up = _update(cs, cid, tmp_path)
    [f] = up["refresh"]["failed"]
    assert f["dep"] == "ip" and f["error"].startswith("the versions' layouts could not be read")
    log = (srv.project(P).path / "history" / f"{PROJECT_LOG}.jsonl").read_text()
    [note] = [r for r in map(json.loads, log.splitlines()) if r.get("op") == "dep_refresh"]
    assert note["refresh"]["failed"] == [f]
    for path in {str(store_root()), str(home()), str(srv.project(P).path), str(tmp_path), str(Path.home())}:
        assert path not in json.dumps(note) and path not in f["error"]
    assert _tree(srv.db(P, "l").layout, "comp") == _tree(_ip_layout(100), "comp")


def test_a_cut_listing_counts_every_copy(tmp_path, monkeypatch):
    """The listing is cut at LISTED_COPIES, the counts are not: an update that refreshed every copy is adopted by the
    one-click Update though copies were left out of the list, and nothing counts them as kept."""
    monkeypatch.setattr(refresh, "LISTED_COPIES", 1)
    root, srv, cs = pr._setup(tmp_path)
    ip = _two_versions(tmp_path)
    deps.add(srv.project("p"), "ip", str(ip), "v1.0.0", local_roots=[tmp_path.resolve()])
    cl = TestClient(create_app(srv, None))
    _place(cl, "p", "comp")
    srv.db("p", "l").save()
    r = cl.post("/api/p/p/deps/changeset", json={"action": "update", "name": "ip", "rev": "v1.1.0"})
    assert r.status_code == 200, r.text
    out = r.json()
    rf = out["refresh"]
    assert len(rf["copies"]) == 1 and rf["copies_more"] == 1
    assert rf["refreshed_count"] == 2 and rf["kept_count"] == 0
    assert out["status"] == "applied" and "kept_open" not in out
    text = csmod._refresh_text(rf)
    assert "2 layout copies refreshed" in text and "kept" not in text
    assert not any("not refreshed by this command" in u for u in out["result"]["used_by"])


def test_edited_copy_is_listed_not_replaced(tmp_path):
    """The phase 5 row, second half: an edited copy is listed, not replaced; an unedited copy it places is held (so
    the edited one does not change under it), and the refreshed copy that places it too gets unit$1."""
    root, srv, cs = pr._setup(tmp_path)
    ip = _two_versions(tmp_path)
    cid, P, cl = _open(srv, cs, ip, tmp_path)
    _place(cl, P, "comp")
    _place(cl, P, "amp", 2000)
    db = srv.db(P, "l")
    li = db.layout.layer(68, 20)
    with db.recording("create", {}, "user", "mine", cid):
        db._commit("amp", [("ins", li, kdb.Box(0, 0, 10, 10))])
    db.save()
    amp_before = _tree(db.layout, "amp")
    up = _update(cs, cid, tmp_path)
    got = _by_cell(up["refresh"])
    assert got["amp"]["do"] == "kept" and got["amp"]["why"] == "edited"
    assert "l/amp was edited since it was copied from" in got["amp"]["text"]
    assert got["unit"]["do"] == "kept" and got["unit"]["why"] == "held"
    assert got["unit"]["text"].startswith("placed by l/amp")
    assert got["comp"]["do"] == "refreshed" and got["comp"]["added"] == ["unit$1"]
    assert [c["do"] for c in up["refresh"]["copies"]][:2] == ["kept", "kept"]          # kept ones first
    db = srv.db(P, "l")
    assert _tree(db.layout, "amp") == amp_before
    assert _tree(db.layout, "unit") == _tree(_ip_layout(100), "unit")
    assert [db.layout.cell(i.cell_index).name for i in db.cell("comp").each_inst()] == ["unit$1"]
    assert _tree(db.layout, "comp") == _tree(_ip_layout(150, 250), "comp")
    [_, row] = cs.get("p", cid)["deps"]
    assert row["refresh"] == up["refresh"]


def test_two_updates_follow_the_origin_and_reuse_dollar_copies(tmp_path):
    """The origin moves with each refresh: the second update knows the copies as the version they were refreshed to
    (an edit since is `edited`, not `other_version`), and unit$1, made by the first, is refreshed in place too."""
    root, srv, cs = pr._setup(tmp_path)
    ip = _two_versions(tmp_path)
    _release(ip, "1.2.0", _ip_layout(170, 270))
    cid, P, cl = _open(srv, cs, ip, tmp_path)
    _place(cl, P, "comp")
    _place(cl, P, "amp", 2000)
    db = srv.db(P, "l")
    li = db.layout.layer(68, 20)
    with db.recording("create", {}, "user", "mine", cid):
        db._commit("amp", [("ins", li, kdb.Box(0, 0, 10, 10))])
    db.save()
    _update(cs, cid, tmp_path)                                   # comp refreshed, unit held, unit$1 made
    db = srv.db(P, "l")
    with db.recording("create", {}, "user", "mine", cid):
        db._commit("comp", [("ins", li, kdb.Box(0, 0, 20, 20))])
    db.save()
    up = _update(cs, cid, tmp_path, "v1.2.0")
    got = _by_cell(up["refresh"])
    assert got["comp"]["why"] == "edited" and "copied from" in got["comp"]["text"]
    assert got["unit$1"]["do"] == "kept" and got["unit$1"]["why"] == "held"
    db = srv.db(P, "l")
    assert db.layout.cell("unit$2") is None


def test_dollar_copy_is_refreshed_in_place_on_the_next_update(tmp_path):
    root, srv, cs = pr._setup(tmp_path)
    ip = _two_versions(tmp_path)
    _release(ip, "1.2.0", _ip_layout(170, 270))
    cid, P, cl = _open(srv, cs, ip, tmp_path)
    _place(cl, P, "comp")
    _place(cl, P, "amp", 2000)
    db = srv.db(P, "l")
    li = db.layout.layer(68, 20)
    with db.recording("create", {}, "user", "mine", cid):
        db._commit("amp", [("ins", li, kdb.Box(0, 0, 10, 10))])
    db.save()
    _update(cs, cid, tmp_path)
    up = _update(cs, cid, tmp_path, "v1.2.0")
    got = _by_cell(up["refresh"])
    assert got["comp"]["do"] == "refreshed" and got["unit$1"]["do"] == "refreshed"
    assert "added" not in got["comp"]
    db = srv.db(P, "l")
    assert db.layout.cell("unit$2") is None
    assert _tree(db.layout, "comp") == _tree(_ip_layout(170, 270), "comp")
    assert [db.layout.cell(i.cell_index).name for i in db.cell("comp").each_inst()] == ["unit$1"]
    used = cs.get("p", cid)["deps"][-1]["used_by"]                   # found by the origin, not by the name
    assert "l/unit$1 (layout) is a copy of ip/unit" in used and "l/comp (layout) is a copy of ip/comp" in used
    origins = refresh.origins(oplog._net(srv.oplog(P, "l").history()))
    assert origins["unit$1"]["cell"] == "unit" and origins["comp"]["commit"] == \
        deps.read_lock(srv.project(P).path)["libraries"]["ip"]["commit"]


def test_copies_from_before_origins_are_matched_by_content(tmp_path):
    root, srv, cs = pr._setup(tmp_path)
    ip = _two_versions(tmp_path)
    cid, P, cl = _open(srv, cs, ip, tmp_path)
    db = srv.db(P, "l")
    src = srv.db(P, "ip").layout
    with db.recording("place_from", {}, "user", "old style", cid):
        db.copy_cell_from(src, "comp", "ip")                        # {"lib": "ip"}: no version recorded
        db.copy_cell_from(src, "amp", "ip")
    li = db.layout.layer(68, 20)
    with db.recording("create", {}, "user", "mine", cid):
        db._commit("amp", [("ins", li, kdb.Box(0, 0, 10, 10))])
    db.save()
    up = _update(cs, cid, tmp_path)
    got = _by_cell(up["refresh"])
    assert got["amp"]["why"] == "differs" and got["unit"]["why"] == "held"
    assert got["comp"]["do"] == "refreshed"


def test_a_cell_of_its_own_is_not_a_copy(tmp_path):
    root, srv, cs = pr._setup(tmp_path)
    ip = _two_versions(tmp_path)
    cid, P, cl = _open(srv, cs, ip, tmp_path)
    db = srv.db(P, "l")
    with db.recording("new_cell", {}, "user", "mine", cid):
        db.new_cell("amp")                                           # made here: {"own": true}
    db.save()
    up = _update(cs, cid, tmp_path)
    assert up.get("refresh") is None
    assert srv.db(P, "l").cell("amp").is_empty()


def test_restore_takes_the_refresh_back(tmp_path):
    root, srv, cs = pr._setup(tmp_path)
    ip = _two_versions(tmp_path)
    cid, P, cl = _open(srv, cs, ip, tmp_path)
    _place(cl, P, "comp")
    _place(cl, P, "amp", 2000)
    db = srv.db(P, "l")
    li = db.layout.layer(68, 20)
    with db.recording("create", {}, "user", "mine", cid):
        db._commit("amp", [("ins", li, kdb.Box(0, 0, 10, 10))])
    db.save()
    at = max(r["gseq"] for _, r in cs._all_records(cs._load("p", cid)))
    up = _update(cs, cid, tmp_path)
    assert srv.db(P, "l").layout.cell("unit$1") is not None
    with pytest.raises(ChangesetError):
        cs.restore("p", cid, up["op"]["gseq"])                       # inside the operation: no checkpoint
    cs.restore("p", cid, at)
    db = srv.db(P, "l")
    old = _ip_layout(100)
    assert _tree(db.layout, "comp") == _tree(old, "comp") and db.layout.cell("unit$1") is None
    assert deps.read_lock(srv.project(P).path)["libraries"]["ip"]["rev"] == "v1.0.0"
    assert [r["action"] for r in cs.get("p", cid)["deps"]] == ["add"]


def test_a_refresh_is_not_undone_on_its_own(tmp_path):
    """Undo never takes a refresh back (the lock moved with it): the editor's undo stack of the cell stops at it."""
    root, srv, cs = pr._setup(tmp_path)
    ip = _two_versions(tmp_path)
    cid, P, cl = _open(srv, cs, ip, tmp_path)
    _place(cl, P, "comp")
    _update(cs, cid, tmp_path)
    db = srv.db(P, "l")
    assert db.can_undo_redo("comp") == (0, 0)
    assert db.undo("comp") is None
    assert _tree(db.layout, "comp") == _tree(_ip_layout(150, 250), "comp")


def test_a_refresh_after_a_restore_changes_nothing(tmp_path):
    """The refresh runs after the update's guard let its locks go: a restore in between takes the update back, and
    the refresh then finds its record no longer in effect and changes nothing."""
    root, srv, cs = pr._setup(tmp_path)
    ip = _two_versions(tmp_path)
    cid, P, cl = _open(srv, cs, ip, tmp_path)
    _place(cl, P, "comp")
    at = max(r["gseq"] for _, r in cs._all_records(cs._load("p", cid)))
    real = cs._refresh_copies
    seen = {}

    def late(project, cid_, rec, actor, reason):
        cs.restore("p", cid_, at)                                     # in the gap
        seen["out"] = real(project, cid_, rec, actor, reason)
        return seen["out"]
    cs._refresh_copies = late
    up = _update(cs, cid, tmp_path)
    assert up["refresh"]["skipped"] and up["refresh"]["copies"] == []
    db = srv.db(P, "l")
    assert _tree(db.layout, "comp") == _tree(_ip_layout(100), "comp")
    assert not [r for r in srv.oplog(P, "l").read(limit=None) if r["op"] == "dep_update"]


def test_a_copy_the_new_version_no_longer_places_is_unused(tmp_path):
    root, srv, cs = pr._setup(tmp_path)
    ly = kdb.Layout()
    ly.dbu = 0.001
    ly.create_cell("comp").shapes(ly.layer(68, 20)).insert(kdb.Box(0, 0, 500, 50))
    ip = _release(tmp_path / "ip", "1.0.0", _ip_layout(100, cells=("unit", "comp")))
    _release(ip, "1.1.0", ly)
    cid, P, cl = _open(srv, cs, ip, tmp_path)
    _place(cl, P, "comp")
    up = _update(cs, cid, tmp_path)
    got = _by_cell(up["refresh"])
    assert got["comp"]["do"] == "refreshed" and got["unit"]["why"] == "removed"
    assert up["refresh"]["unused"] == [{"lib": "l", "cell": "unit"}]


def test_a_refresh_that_fails_is_listed_and_the_update_stands(tmp_path, monkeypatch):
    """A library whose refresh fails (here another writer, WriteLocked) is listed in `failed`; nothing is raised, so
    the update is recorded once (replay_pending retries only a WriteLocked that escapes dep_op)."""
    from undine.layouts import layout as lay
    from undine.server import live
    root, srv, cs = pr._setup(tmp_path)
    ip = _two_versions(tmp_path)
    cid, P, cl = _open(srv, cs, ip, tmp_path)
    _place(cl, P, "comp")

    def locked(self, *a, **k):
        raise live.WriteLocked("someone else writes")
    monkeypatch.setattr(lay.LayoutDB, "refresh_copies", locked)
    up = _update(cs, cid, tmp_path)
    [f] = up["refresh"]["failed"]
    assert f["lib"] == "l" and "someone else writes" in f["error"]
    assert [r["op"] for r in srv.oplog(P, PROJECT_LOG).read(limit=None) if r["op"].startswith("dep_")] == \
        ["dep_add", "dep_update", "dep_refresh"]
    assert _tree(srv.db(P, "l").layout, "comp") == _tree(_ip_layout(100), "comp")


def test_removed_and_renamed_cells_are_kept(tmp_path):
    root, srv, cs = pr._setup(tmp_path)
    ly = _ip_layout(150, cells=("unit", "comp"))
    amp = ly.create_cell("amplifier")
    amp.shapes(ly.layer(68, 20)).insert(kdb.Box(0, 0, 250, 40))
    ip = _release(tmp_path / "ip", "1.0.0", _ip_layout(100))
    _release(ip, "1.1.0", ly, {"amp.sym": None, "amplifier.sym": pr.SYM, "undine-package.toml":
                               pr.MANIFEST.format(v="1.1.0") + '\n[renames]\n"1.1.0" = { amp = "amplifier" }\n'})
    cid, P, cl = _open(srv, cs, ip, tmp_path)
    _place(cl, P, "amp")
    up = _update(cs, cid, tmp_path)
    got = _by_cell(up["refresh"])
    assert got["amp"]["why"] == "renamed" and "renamed amplifier" in got["amp"]["text"]
    assert got["unit"]["why"] == "held"


def test_old_tree_missing_lists_every_copy(tmp_path, monkeypatch):
    root, srv, cs = pr._setup(tmp_path)
    ip = _two_versions(tmp_path)
    cid, P, cl = _open(srv, cs, ip, tmp_path)
    _place(cl, P, "comp")
    old_tree = deps.read_lock(srv.project(P).path)["libraries"]["ip"]["tree"]
    real = depreview.tree_dir

    @contextlib.contextmanager
    def no_old(prj, name, e):
        if e.get("tree") == old_tree:
            yield None
            return
        with real(prj, name, e) as d:
            yield d
    monkeypatch.setattr(depreview, "tree_dir", no_old)
    up = _update(cs, cid, tmp_path)
    got = _by_cell(up["refresh"])
    assert {c["why"] for c in got.values()} == {"no_old_tree"}
    assert _tree(srv.db(P, "l").layout, "comp") == _tree(_ip_layout(100), "comp")


def test_direct_update_does_not_refresh(tmp_path):
    root, srv, cs = pr._setup(tmp_path)
    ip = _two_versions(tmp_path)
    prj = srv.project("p")
    deps.add(prj, "ip", str(ip), "v1.0.0", local_roots=[tmp_path.resolve()])
    db = srv.db("p", "l")
    db.copy_cell_from(srv.db("p", "ip").layout, "comp", "ip", origin=deps.copy_origin(prj, "ip"))
    out = deps.update(srv.project("p"), "ip", "v1.1.0", local_roots=[tmp_path.resolve()])
    assert any(u.startswith("l/comp (layout) is a copy of ip/comp: not refreshed by this command")
               for u in out["used_by"])
    srv.dbs.clear()
    assert _tree(srv.db("p", "l").layout, "comp") == _tree(_ip_layout(100), "comp")


def test_agent_update_refreshes_in_its_changeset(tmp_path):
    """An agent's propose_dependency update refreshes the copies in its changeset as a person's does, and says how
    many it refreshed and which it kept (data only)."""
    from undine.agents import agent_tools as T
    root, srv, cs = pr._setup(tmp_path)
    ip = _two_versions(tmp_path)
    prj = srv.project("p")
    deps.add(prj, "ip", str(ip), "v1.0.0", local_roots=[tmp_path.resolve()])
    cl = TestClient(create_app(srv, None))
    _place(cl, "p", "comp")
    _place(cl, "p", "amp", 2000)
    db = srv.db("p", "l")
    db._commit("amp", [("ins", db.layout.layer(68, 20), kdb.Box(0, 0, 10, 10))])
    db.save()
    me = T.ToolCtx(srv, "p", actor="agent:a", owner="mcp:s1:a", owner_kind="mcp")
    text, err = T.call(me, "open_changeset", {"title": "newer ip", "reason": "a wider unit"})
    assert not err, text
    cid = json.loads(text)["id"]
    text, err = T.call(me, "propose_dependency", {"action": "update", "name": "ip", "rev": "v1.1.0",
                                                  "reason": "a wider unit"})
    assert not err, text
    out = json.loads(text)
    assert out["state"] == "installed"
    lc = out["layout_copies"]
    assert lc["refreshed"] == 1 and lc["kept_count"] == 2 and lc["failed"] == 0
    assert {(k["cell"], k["why"]) for k in lc["kept"]} == {("amp", "edited"), ("unit", "held")}
    P = f"p~{cid}"
    assert _tree(srv.db(P, "l").layout, "comp") == _tree(_ip_layout(150, 250), "comp")
    # the dependency record and the refresh are the tool call's one operation
    opids = {r["opid"] for r in srv.oplog(P, "l").read(limit=None) if r["op"] == "dep_update"}
    [dep] = [r for r in srv.oplog(P, PROJECT_LOG).read(limit=None) if r["op"] == "dep_update"]
    assert opids == {dep["opid"]}
    rf = cs.get("p", cid)["deps"][-1]["refresh"]
    text = csmod._refresh_text(rf)
    assert "1 layout copies refreshed" in text and "2 layout copies kept" in text


def test_one_click_update_refreshes_and_adopts(tmp_path):
    root, srv, cs = pr._setup(tmp_path)
    ip = _two_versions(tmp_path)
    prj = srv.project("p")
    deps.add(prj, "ip", str(ip), "v1.0.0", local_roots=[tmp_path.resolve()])
    cl = TestClient(create_app(srv, None))
    _place(cl, "p", "comp")
    srv.db("p", "l").save()
    r = cl.post("/api/p/p/deps/changeset", json={"action": "update", "name": "ip", "rev": "v1.1.0"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["status"] == "applied" and _by_cell(out["refresh"])["comp"]["do"] == "refreshed"
    assert "refresh" not in out["result"]
    assert _tree(srv.db("p", "l").layout, "comp") == _tree(_ip_layout(150, 250), "comp")
    # the evidence keeps the refresh: the closed changeset's review row still says it
    assert cs.get("p", out["changeset"])["deps"][-1]["refresh"] == out["refresh"]
    assert srv.db("p", "l").can_undo_redo("comp")[0] == 0           # no undo of the refresh in the project either


def test_one_click_update_with_an_edited_copy_keeps_the_changeset_open(tmp_path):
    root, srv, cs = pr._setup(tmp_path)
    ip = _two_versions(tmp_path)
    prj = srv.project("p")
    deps.add(prj, "ip", str(ip), "v1.0.0", local_roots=[tmp_path.resolve()])
    cl = TestClient(create_app(srv, None))
    _place(cl, "p", "amp")
    db = srv.db("p", "l")
    db._commit("amp", [("ins", db.layout.layer(68, 20), kdb.Box(0, 0, 10, 10))])
    db.save()
    r = cl.post("/api/p/p/deps/changeset", json={"action": "update", "name": "ip", "rev": "v1.1.0"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["status"] == "open" and out["kept_open"] == "layout_copies"
    assert _by_cell(out["refresh"])["amp"]["why"] == "edited"
    assert deps.read_lock(srv.project("p").path)["libraries"]["ip"]["rev"] == "v1.0.0"      # not adopted


def test_one_click_update_with_an_unsaved_edit_of_the_copy(tmp_path):
    """The project's own edit of a copy since the update's changeset opened (here unsaved: the changeset starts
    from the cell files): the refresh and that edit both change the cell, so the adopt is a merge conflict (409), the
    changeset kept open, nothing written over the project's edit."""
    root, srv, cs = pr._setup(tmp_path)
    ip = _two_versions(tmp_path)
    prj = srv.project("p")
    deps.add(prj, "ip", str(ip), "v1.0.0", local_roots=[tmp_path.resolve()])
    cl = TestClient(create_app(srv, None))
    _place(cl, "p", "comp")
    db = srv.db("p", "l")
    db.save()
    db._commit("comp", [("ins", db.layout.layer(68, 20), kdb.Box(0, 0, 7, 7))])       # not saved
    r = cl.post("/api/p/p/deps/changeset", json={"action": "update", "name": "ip", "rev": "v1.1.0"})
    out = r.json()
    assert r.status_code == 409 and out["code"] == "merge_conflict", r.text
    cid = out["params"]["changeset"]
    assert cs.get("p", cid)["status"] == "open"                      # kept open for the person
    assert any(f["path"] == "libs/l/comp/comp.oas" for f in out["files"])
    boxes = [str(s.box) for s in srv.db("p", "l").cell("comp").shapes(db.layout.layer(68, 20)).each()]
    assert "(0,0;7,7)" in boxes and "(0,0;300,50)" in boxes            # the project's edit and copy as they were


# ------------------------------------------------------------------ the decisions alone


def _mem(cells: dict[str, list[str]], widths: dict[str, int]) -> kdb.Layout:
    ly = kdb.Layout()
    ly.dbu = 0.001
    li = ly.layer(68, 20)
    made = {}
    for n in cells:
        made[n] = ly.create_cell(n)
        made[n].shapes(li).insert(kdb.Box(0, 0, widths.get(n, 10), 10))
    for n, kids in cells.items():
        for k in kids:
            made[n].insert(kdb.CellInstArray(made[k].cell_index(), kdb.Trans(0, 100)))
    return ly


def test_plan_rules():
    recs = [{"op": "place_from", "view": "layout", "effects": [
                {"k": "c", "do": "add", "cell": "a", "src": {"lib": "ip", "package": "ip@1.0.0"}},
                {"k": "c", "do": "add", "cell": "b", "src": {"lib": "ip", "package": "ip@1.0.0"}}]},
            {"op": "new_cell", "view": "layout", "effects": [{"k": "c", "do": "add", "cell": "mine", "src": {}}]},
            {"op": "drop", "view": "layout", "effects": [{"k": "c", "do": "del", "cell": "b", "drop": True}]},
            {"op": "restore", "view": "layout", "effects": [{"k": "c", "do": "add", "cell": "b", "kept": True,
                                                             "src": {"lib": "ip", "package": "ip@1.0.0"}}]},
            {"op": "dep_update", "view": "layout", "args": {"refresh": True, "cell": "a",
                                                            "src": {"lib": "ip", "package": "ip@1.1.0"}}}]
    o = refresh.origins(recs)
    assert o["a"]["package"] == "ip@1.1.0" and o["b"]["package"] == "ip@1.0.0" and o["mine"] == {"own": True}
    assert refresh.recorded_as({"package": "ip@1.0.0"}, {"package": "ip@1.0.0", "tree": "x"}) is True
    assert refresh.recorded_as({"tree": "y"}, {"package": "ip@1.0.0", "tree": "x"}) is False
    assert refresh.recorded_as({"lib": "ip"}, {"package": "ip@1.0.0"}) is None
    assert refresh.label({"package": "ip", "version": "1.0.0"}, "ip") == "ip@1.0.0"
    assert refresh.label({"commit": "a" * 40}, "ip") == "ip@" + "a" * 12
    old = _mem({"u": [], "c": ["u"], "k": ["u"]}, {})
    new = _mem({"u": [], "c": ["u"], "k": ["u"]}, {"u": 20, "c": 20, "k": 20})
    here = _mem({"u": [], "c": ["u"], "k": ["u"], "top": ["c", "k"]}, {"k": 30})        # k edited
    vid = {"package": "ip@1.0.0"}
    src = {"lib": "ip", "package": "ip@1.0.0"}
    p = refresh.plan(here, "l", ["ip"], {"u": src, "c": src, "k": src}, old, new, vid, ("ip@1.0.0", "ip@1.1.0"), {})
    assert p.replace == [("c", "c")]
    assert {k["cell"]: k["why"] for k in p.kept} == {"k": "edited", "u": "held"}
    here = _mem({"u": [], "c": ["u"], "top": ["c"]}, {})
    p = refresh.plan(here, "l", ["ip"], {"u": src, "c": src}, old, new, vid, ("a", "b"), {})
    assert p.replace == [("u", "u"), ("c", "c")]                    # children first
    p = refresh.plan(here, "l", ["ip"], {"u": {"lib": "other"}, "c": {"pcell": "x"}}, old, new, vid, ("a", "b"), {})
    assert p.replace == [] and p.kept == []
