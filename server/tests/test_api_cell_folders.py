"""The server's routes on cell folders (project format 4, store/cellpath.py): a cell's views are created in
libs/<lib>/<cell>/, the symbol palette places a project cell as <lib>/<cell>/<cell>.sym, a library still holding cell
files at its top is refused loudly (409 flat_layout) instead of read as one without cells, a library's own file
(README.md) is no cell name, the netlist cache follows edits inside the folders, and an open that migrates a project
drops what the server held on the old flat paths."""
import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from undine.schematics import xschem  # noqa: E402
from undine.server.api import Server, create_app  # noqa: E402

EMPTY = "xschem version=3.4.5 file_version=1.2\n"


@pytest.fixture
def api(tmp_path):
    (tmp_path / "projects").mkdir()
    srv = Server(tmp_path / "projects", {}, [tmp_path], llm_policy="none")
    prj = srv.store.create("p")
    lib = prj.create_library("l")
    return srv, TestClient(create_app(srv, None)), prj, lib


def _files(d: Path) -> list[str]:
    return sorted(p.relative_to(d).as_posix() for p in d.rglob("*") if p.is_file())


def test_a_new_cells_views_are_made_in_its_folder_and_the_palette_places_it_by_it(api):
    srv, cl, prj, lib = api
    r = cl.post("/api/p/p/l/l/cells", json={"name": "inv", "views": ["schematic", "symbol"]})
    assert r.status_code == 200, r.text
    assert {"inv/inv.sch", "inv/inv.sym"} <= set(_files(lib.path))
    assert not (lib.path / "inv.sch").exists() and not (lib.path / "inv.sym").exists()
    assert {c["name"]: c["views"] for c in cl.get("/api/p/p/l/l/cells").json()}["inv"] == ["schematic", "symbol"]
    refs = {s["ref"] for s in cl.get("/api/p/p/symbols").json() if s["lib"] == "l"}
    assert refs == {"l/inv/inv.sym"}
    assert cl.get("/api/p/p/symbol", params={"ref": "l/inv/inv.sym"}).status_code == 200
    r = cl.post("/api/p/p/l/l/schematics", json={"name": "tb_inv"})            # the older create route too
    assert r.status_code == 200, r.text
    assert (lib.path / "tb_inv" / "tb_inv.sch").is_file() and not (lib.path / "tb_inv.sch").exists()
    r = cl.post("/api/p/p/l/l/cells", json={"name": "inv", "views": ["schematic"]})
    assert r.status_code == 400 and "already has a schematic" in r.json()["detail"]


def test_a_library_with_cell_files_at_its_top_is_refused_loudly(api):
    srv, cl, prj, lib = api
    (lib.path / "old.sch").write_text(xschem.dump(xschem.XFile(version=EMPTY)))
    (lib.path / "old.sym").write_text("v {}\nK {type=subcircuit}\n")
    before = _files(prj.path)
    for r in (cl.get("/api/p/p/l/l/cells"), cl.get("/api/p/p/symbols"),
              cl.post("/api/p/p/l/l/cells", json={"name": "new", "views": ["schematic"]}),
              cl.post("/api/p/p/l/l/schematics", json={"name": "new"})):
        assert r.status_code == 409, r.text
        body = r.json()
        assert body["code"] == "flat_layout" and "old.sym" in body["flat_files"], body
        assert "migrate" in body["detail"]
    assert _files(prj.path) == before                                          # nothing was created


def test_a_librarys_own_file_is_no_cell_name(api):
    srv, cl, prj, lib = api
    (lib.path / "README.md").write_text("# l\n")
    r = cl.post("/api/p/p/l/l/cells", json={"name": "README.md", "views": ["schematic"]})
    assert r.status_code == 400 and "README.md" in r.json()["detail"], r.text
    assert (lib.path / "README.md").read_text() == "# l\n" and _files(lib.path) == ["README.md"]


def test_the_netlist_hash_follows_an_edit_inside_a_cell_folder(api, monkeypatch):
    srv, cl, prj, lib = api
    (lib.path / "top").mkdir()
    sch = lib.path / "top" / "top.sch"
    sch.write_text(xschem.dump(xschem.XFile(version=EMPTY)))
    runs = []
    real = srv.reference_netlist
    monkeypatch.setattr(srv, "reference_netlist", lambda *a, **k: runs.append(1) or real(*a, **k))
    first = srv.netlist_sha("p", "l", "top", "top", "sim")
    assert srv.netlist_sha("p", "l", "top", "top", "sim") == first and len(runs) == 1
    sch.write_text(sch.read_text() + "\n")                                     # another size: the fingerprint moves
    srv.netlist_sha("p", "l", "top", "top", "sim")
    assert len(runs) == 2


def test_an_open_that_migrates_the_project_drops_what_the_server_held_on_flat_paths(api):
    """Server.project: the format 3 -> 4 step ran in this open (Project.migration), so editors keyed by the old flat
    paths and the netlist hashes go; the next request opens them on the cell folders."""
    srv, cl, prj, lib = api
    (lib.path / "amp.sch").write_text(xschem.dump(xschem.XFile(version=EMPTY)))
    meta = json.loads((prj.path / "project.json").read_text())
    meta["format"] = 3
    (prj.path / "project.json").write_text(json.dumps(meta))
    stale = lib.path / "amp.sch"
    srv.editors[stale] = object()
    srv.netlist_shas[("x",)] = ([], "stale")
    opened = srv.project("p")
    assert opened.migration is not None and opened.meta["format"] == 4
    assert stale not in srv.editors and srv.netlist_shas == {}
    assert (lib.path / "amp" / "amp.sch").is_file() and not stale.exists()
    ed = srv.editor("p", "l", "amp", "schematic")
    assert ed.path == lib.path / "amp" / "amp.sch"
    srv.editors[ed.path] = ed
    assert srv.project("p").migration is None and srv.editors.get(ed.path) is ed     # a later open keeps them
