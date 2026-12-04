"""Project format 3 -> 4 (store/cellmigrate.py): each cell's files move into its folder, references become
C {lib/cell/cell.sym}, netlist views follow, the history gets a barrier; idempotent, resumable, refused while a
changeset is open, git mv in a repository."""
import json
import subprocess
from pathlib import Path

import pytest

from undine import tools
from undine.schematics import netlist
from undine.store import cellmigrate, cellpath, oplog
from undine.store import project as project_mod
from undine.store.project import Project, ProjectStore

HEAD = "v {xschem version=3.4.5 file_version=1.2}\nG {}\nK {}\nV {}\nS {}\nE {}\n"
TOP = HEAD + """C {inv.sym} 0 0 0 0 {name=x1}
C {./inv.sym} 100 0 0 0 {name=x2}
C {../other/buf.sym} 200 0 0 0 {name=x3}
C {mylib/inv.sym} 300 0 0 0 {name=x4}
C {other/buf} 350 0 0 0 {name=x4b}
C {sky130_fd_pr/nfet_01v8.sym} 400 0 0 0 {name=M1 W=1}
C {devices/ipin.sym} 500 0 0 0 {name=p1 lab=A}
C {ip/amp.sym} 600 0 0 0 {name=x5}
C {ip/gone.sym} 700 0 0 0 {name=x6}
C {mylib/inv/inv.sym} 800 0 0 0 {name=x7}
C {nowhere.sym} 900 0 0 0 {name=x8}
"""
SYM = HEAD.replace("K {}", "K {type=subcircuit}") + "B 5 -2.5 -2.5 2.5 2.5 {name=A dir=in}\n"


@pytest.fixture(autouse=True)
def _no_xschem(monkeypatch):
    monkeypatch.setattr(tools, "xschem_library", lambda: None)


def _netlist_model() -> dict:
    m = netlist.empty()
    m["instances"] = {"x1": {"symbol": "inv.sym", "props": {}, "pins": {}},
                      "x4": {"symbol": "mylib/inv.sym", "props": {}, "pins": {}},
                      "M1": {"symbol": "sky130_fd_pr/nfet_01v8.sym", "props": {"W": "1"}, "pins": {}},
                      "x5": {"symbol": "ip/amp.sym", "props": {}, "pins": {}}}
    m["code"] = [{"name": "s1", "symbol": "devices/code_shown.sym", "props": {"value": ".op"}}]
    return m


def _project(root: Path) -> Path:
    """A format 3 project: libs mylib (flat: inv, top, tb_top, a layout-only cell, README) and other (buf), a git
    dependency ip installed flat (amp), a PDK symbol directory on project.json's symbol_paths."""
    p = root / "p"
    lib = p / "libs" / "mylib"
    other = p / "libs" / "other"
    pdk = root / "pdksyms"
    for d in (lib, other, p / ".undine" / "deps" / "ip", pdk / "sky130_fd_pr"):
        d.mkdir(parents=True)
    (pdk / "sky130_fd_pr" / "nfet_01v8.sym").write_text(SYM)
    (lib / "top.sch").write_text(TOP)
    (lib / "top.sym").write_text(SYM)
    (lib / "top.netlist.yaml").write_text(netlist.dump(_netlist_model()))
    (lib / "top.intent.yaml").write_text("specs: []\n")
    (lib / "inv.sch").write_text(HEAD)
    (lib / "inv.sym").write_text(SYM)
    (lib / "inv.oas").write_bytes(b"oas-inv")
    (lib / "tb_top.sch").write_text(HEAD + "C {top.sym} 0 0 0 0 {name=x1}\n")
    (lib / "nfet_01v8_3f2a1c.oas").write_bytes(b"oas-dev")
    (lib / "a%2Fb.oas").write_bytes(b"oas-ab")
    (lib / "rtl.sv").write_text("module rtl; endmodule\n")
    (lib / "README.md").write_text("# mylib\n")
    (lib / "LICENSE").write_text("MIT\n")
    (lib / "layout.oas.pre-split").write_bytes(b"old")
    (lib / "notes.txt").write_text("not a cell\n")
    (other / "buf.sym").write_text(SYM)
    (other / "buf.sch").write_text(HEAD + "C {../mylib/inv.sym} 0 0 0 0 {name=x1}\n")
    (p / ".undine" / "deps" / "ip" / "amp.sym").write_text(SYM)
    (p / "project.json").write_text(json.dumps({
        "name": "p", "format": 3, "pdk": None, "symbol_paths": [str(pdk)],
        "libraries": {"mylib": "libs/mylib", "other": "libs/other",
                      "ip": {"git": "https://example.com/ip.git", "rev": "v1"}}}, indent=2) + "\n")
    hist = p / "history"
    hist.mkdir()
    log = oplog.OpLog(hist / "mylib.jsonl")
    log.append({"actor": "user", "cell": "inv", "view": "schematic", "op": "add_instance", "args": {},
                "reason": None, "changeset": None, "sha": "x",
                "effects": [{"k": "i", "id": "x9", "do": "add", "index": 0,
                             "obj": {"sym": "inv.sym", "x": 0, "y": 0, "rot": 0, "flip": 0, "props": {}}}]})
    return p


def _open(root: Path, **kw) -> Project:
    return Project(root / "p", {}, **kw)


def _refs(path: Path) -> list[str]:
    return [line.split("}")[0][3:] for line in path.read_text().splitlines() if line.startswith("C {")]


def test_moves_rewrites_and_reports(tmp_path):
    p = _project(tmp_path)
    prj = ProjectStore(tmp_path, {}).get("p")
    assert json.loads((p / "project.json").read_text())["format"] == project_mod.FORMAT == 4
    lib = p / "libs" / "mylib"
    for rel in ("top/top.sch", "top/top.sym", "top/top.netlist.yaml", "top/top.intent.yaml", "inv/inv.sch",
                "inv/inv.sym", "inv/inv.oas", "tb_top/tb_top.sch", "nfet_01v8_3f2a1c/nfet_01v8_3f2a1c.oas",
                "a%2Fb/a%2Fb.oas", "rtl/rtl.sv"):
        assert (lib / rel).is_file(), rel
    assert sorted(f.name for f in lib.iterdir() if f.is_file()) == ["LICENSE", "README.md", "layout.oas.pre-split",
                                                                     "notes.txt"]
    assert (lib / "inv" / "inv.oas").read_bytes() == b"oas-inv"
    assert _refs(lib / "top" / "top.sch") == [
        "mylib/inv/inv.sym", "mylib/inv/inv.sym", "other/buf/buf.sym", "mylib/inv/inv.sym", "other/buf/buf.sym",
        "sky130_fd_pr/nfet_01v8.sym",                 # the PDK's: untouched
        "devices/ipin.sym",                           # resolves to nothing here: left as written
        "ip/amp/amp.sym", "ip/gone/gone.sym",         # a dependency's, installed or not
        "mylib/inv/inv.sym", "nowhere.sym"]
    assert (lib / "top" / "top.sch").read_text().splitlines()[6] == "C {mylib/inv/inv.sym} 0 0 0 0 {name=x1}"
    assert _refs(lib / "tb_top" / "tb_top.sch") == ["mylib/top/top.sym"]
    assert _refs(p / "libs" / "other" / "buf" / "buf.sch") == ["mylib/inv/inv.sym"]
    model = netlist.load(lib / "top" / "top.netlist.yaml")
    assert {n: i["symbol"] for n, i in model["instances"].items()} == {
        "x1": "mylib/inv/inv.sym", "x4": "mylib/inv/inv.sym", "M1": "sky130_fd_pr/nfet_01v8.sym",
        "x5": "ip/amp/amp.sym"}
    assert model["code"][0]["symbol"] == "devices/code_shown.sym"
    assert (lib / "top" / "top.netlist.yaml").read_text() == netlist.dump(model)
    # the dependency's install is not touched
    assert (p / ".undine" / "deps" / "ip" / "amp.sym").is_file()
    rep = prj.migration
    assert rep["moved"]["mylib"]["inv"] == ["inv.oas", "inv.sch", "inv.sym"]
    assert rep["moved"]["other"] == {"buf": ["buf.sch", "buf.sym"]}
    assert rep["refs"]["mylib"]["top/top.sch"] == 7
    assert rep["netlists"] == {"mylib": ["top/top.netlist.yaml"]}
    assert rep["left"]["mylib"] == ["LICENSE", "README.md", "layout.oas.pre-split", "notes.txt"]
    assert rep["unresolved"]["mylib"]["top/top.sch"] == ["devices/ipin.sym", "nowhere.sym"]
    assert rep["git"] is False
    # the readers see the folders, with the same shape as before
    cells = {c["name"]: c["views"] for c in prj.library("mylib").cells(layout=([], []))}
    assert cells == {"inv": ["schematic", "symbol"], "rtl": ["rtl"], "tb_top": ["schematic"],
                     "top": ["schematic", "symbol"]}
    assert prj.library("mylib").cell_path("inv", ".sym") == lib / "inv" / "inv.sym"
    assert prj.library("mylib").cell_dir("a/b") == lib / "a%2Fb"


def test_symbol_paths_drop_project_library_folders(tmp_path):
    p = _project(tmp_path)
    prj = _open(tmp_path)
    paths = prj.symbol_paths()
    assert p / "libs" in paths and p / ".undine" / "deps" in paths
    assert p / "libs" / "mylib" not in paths and p / ".undine" / "deps" / "ip" not in paths


def test_dependency_still_flat_is_reported(tmp_path):
    p = _project(tmp_path)
    prj = _open(tmp_path)
    with pytest.raises(cellpath.FlatLayoutError, match="Dependency ip was published before cell folders"):
        prj.library("ip").cells(layout=([], []))
    assert prj.dependency_cell_names() == {}          # a flat install has no cells here
    (p / ".undine" / "deps" / "ip" / "amp").mkdir()
    (p / ".undine" / "deps" / "ip" / "amp.sym").rename(p / ".undine" / "deps" / "ip" / "amp" / "amp.sym")
    assert prj.dependency_cell_names() == {"amp": "ip"}
    assert [c["name"] for c in prj.library("ip").cells(layout=([], []))] == ["amp"]


def test_a_stray_flat_file_is_refused_loudly(tmp_path):
    p = _project(tmp_path)
    prj = _open(tmp_path)
    (p / "libs" / "mylib" / "late.sch").write_text(HEAD)            # a stale editor wrote the old layout
    with pytest.raises(cellpath.FlatLayoutError, match="late.sch is at the top of the library"):
        prj.library("mylib").cells(layout=([], []))


def test_idempotent_and_resumes_a_partial_move(tmp_path):
    p = _project(tmp_path)
    lib = p / "libs" / "mylib"
    # a run that stopped half way: inv moved (one file copied back), top's schematic moved and rewritten
    (lib / "inv").mkdir()
    for n in ("inv.sch", "inv.sym"):
        (lib / n).rename(lib / "inv" / n)
    (lib / "inv" / "inv.oas").write_bytes(b"oas-inv")          # the same bytes on both sides
    (lib / "top").mkdir()
    (lib / "top.sch").rename(lib / "top" / "top.sch")
    (lib / "top" / "top.sch").write_text((lib / "top" / "top.sch").read_text().replace("C {inv.sym}",
                                                                                       "C {mylib/inv/inv.sym}"))
    prj = _open(tmp_path)
    assert json.loads((p / "project.json").read_text())["format"] == 4
    assert cellpath.flat_files(lib) == []
    assert (lib / "inv" / "inv.oas").read_bytes() == b"oas-inv"
    assert _refs(lib / "top" / "top.sch")[:2] == ["mylib/inv/inv.sym", "mylib/inv/inv.sym"]
    assert _refs(lib / "tb_top" / "tb_top.sch") == ["mylib/top/top.sym"]     # the bare ref of a cell moved before
    assert prj.migration["refs"]["mylib"]["top/top.sch"] == 6
    # run again: nothing left to do, no second barrier
    before = (p / "history" / "mylib.jsonl").read_text()
    again = cellmigrate.migrate(prj)
    assert not again.changed()
    assert (p / "history" / "mylib.jsonl").read_text() == before
    assert again.lines()[0].startswith("mylib: left at the library's root")


def test_conflicting_file_refuses_before_moving_anything(tmp_path):
    p = _project(tmp_path)
    lib = p / "libs" / "mylib"
    (lib / "inv").mkdir()
    (lib / "inv" / "inv.sch").write_text("something else")
    prj = _open(tmp_path, migrate=False)
    with pytest.raises(cellmigrate.MigrationRefused, match="inv.sch"):
        prj.migrate()
    assert (lib / "top.sch").is_file() and (lib / "inv.sym").is_file()
    assert json.loads((p / "project.json").read_text())["format"] == 3


def test_refused_while_a_changeset_is_open(tmp_path, capsys):
    p = _project(tmp_path)
    (p / "changesets").mkdir()
    (p / "changesets" / "cs-abc123.json").write_text(json.dumps({"id": "cs-abc123", "status": "open"}))
    (p / "changesets" / "cs-def456.json").write_text(json.dumps({"id": "cs-def456", "status": "applied"}))
    prj = _open(tmp_path)
    assert "cs-abc123" in prj.migration_refused and "apply or discard" in prj.migration_refused.lower()
    assert "cs-def456" not in prj.migration_refused
    assert json.loads((p / "project.json").read_text())["format"] == 3
    assert (p / "libs" / "mylib" / "inv.sch").is_file()
    with pytest.raises(cellmigrate.MigrationRefused, match="cs-abc123"):
        _open(tmp_path, migrate=False).migrate()
    (p / "changesets" / "cs-abc123.json").write_text(json.dumps({"id": "cs-abc123", "status": "discarded"}))
    rep = _open(tmp_path, migrate=False).migrate()
    assert "inv" in rep.moved["mylib"]
    assert json.loads((p / "project.json").read_text())["format"] == 4
    assert not _open(tmp_path, migrate=False).migrate().changed()       # at format 4: nothing to do


def test_a_changeset_copy_never_migrates(tmp_path):
    root = tmp_path / ".changesets" / "p" / "cs-abc123" / "work"
    root.mkdir(parents=True)
    _project(root)
    prj = Project(root / "p", {})
    assert json.loads((root / "p" / "project.json").read_text())["format"] == 3
    assert (root / "p" / "libs" / "mylib" / "inv.sch").is_file()
    assert prj.migration is None

    class Copy(Project):
        MIGRATES = False
    _project(tmp_path)
    Copy(tmp_path / "p", {})
    assert (tmp_path / "p" / "libs" / "mylib" / "inv.sch").is_file()


def test_history_barrier(tmp_path):
    p = _project(tmp_path)
    log = oplog.OpLog(p / "history" / "mylib.jsonl")
    assert log.stacks("inv", "schematic")[0]                      # undoable before
    prj = _open(tmp_path)
    assert prj.migration["barriers"] == ["mylib"]                 # other has no history: none written
    last = log.history()[-1]
    assert last["op"] == "merge" and last["actor"] == "undine" and last["args"] == {"migration": "cell-folders"}
    assert log.stacks("inv", "schematic") == ([], [])             # nothing before it is undone
    assert not (p / "history" / "other.jsonl").exists()


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def test_git_mv_in_a_repository(tmp_path):
    p = _project(tmp_path)
    _git(p, "init", "-q")
    _git(p, "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A")
    _git(p, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "flat")
    (p / "libs" / "mylib" / "untracked.sym").write_text(SYM)       # not in git: a plain move
    prj = _open(tmp_path)
    assert prj.migration["git"] is True
    status = _git(p, "status", "--porcelain")
    assert "R  libs/mylib/inv.oas -> libs/mylib/inv/inv.oas" in status
    assert "R  libs/mylib/a%2Fb.oas -> libs/mylib/a%2Fb/a%2Fb.oas" in status
    assert "libs/mylib/top.sch -> libs/mylib/top/top.sch" in status         # renamed, then rewritten
    assert (p / "libs" / "mylib" / "untracked" / "untracked.sym").is_file()
    assert "untracked" not in _git(p, "ls-files")


def test_cli_migrate(tmp_path, monkeypatch, capsys):
    import sys

    from undine import __main__ as cli
    _project(tmp_path)
    monkeypatch.setattr(cli, "discover", lambda roots: {})
    monkeypatch.setattr(sys, "argv", ["undine", "--root", str(tmp_path), "migrate", "p"])
    cli.main()
    out = capsys.readouterr().out
    assert "mylib: 6 cell(s) moved into cell folders" in out
    assert "reference(s) rewritten" in out and "history: undo stops at the migration in mylib" in out
    monkeypatch.setattr(sys, "argv", ["undine", "--root", str(tmp_path), "migrate", "p"])
    cli.main()
    assert "already in cell folders" in capsys.readouterr().out
