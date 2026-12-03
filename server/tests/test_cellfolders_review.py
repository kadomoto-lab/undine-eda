"""Cell folders (project format 4): the cases a review found the first change left silent or stuck. A stray flat file
in a format 4 project is folded in by `undine migrate`; `amp/amp.sym` is read as the flat layout wrote it; a rewrite is
never left truncated; a file in the way of a cell folder refuses the migration; the report warns about references
that cannot resolve; listing projects never migrates them and the server drops its editors after a migration made
elsewhere; an update review compares a flat predecessor by its cells; a package mixing flat files and folders is
refused at publish and at lock time; the merge check says what it does not read; a changeset opened before the
migration can still be applied, and one applied before it is not reverted onto the folders."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from undine import tools  # noqa: E402
from undine.schematics import xschem  # noqa: E402
from undine.store import celldiff, cellmigrate, cellpath, depreview, deps  # noqa: E402
from undine.store import manifest as mf  # noqa: E402
from undine.store.project import Project, ProjectStore  # noqa: E402

HEAD = "v {xschem version=3.4.5 file_version=1.2}\nG {}\nK {}\nV {}\nS {}\nE {}\n"
SYM = HEAD.replace("K {}", "K {type=subcircuit}") + "B 5 -2.5 -2.5 2.5 2.5 {name=A dir=in}\n"
SYM2 = SYM + "B 5 -2.5 17.5 2.5 22.5 {name=B dir=out}\n"


@pytest.fixture(autouse=True)
def _no_xschem(monkeypatch):
    monkeypatch.setattr(tools, "xschem_library", lambda: None)


def _sch(*placed: str) -> str:
    return HEAD + "".join(f"C {{{s}}} {i * 100} 0 0 0 {{name=x{i}}}\n" for i, s in enumerate(placed))


def _refs(path: Path) -> list[str]:
    return [line.split("}")[0][3:] for line in path.read_text().splitlines() if line.startswith("C {")]


def _flat_project(root: Path, libs: dict[str, dict[str, str]], specs: dict | None = None, fmt: int = 3) -> Path:
    p = root / "p"
    for lib, files in libs.items():
        d = p / "libs" / lib
        d.mkdir(parents=True, exist_ok=True)
        for name, text in files.items():
            (d / name).write_text(text)
    (p / "project.json").write_text(json.dumps({"name": "p", "format": fmt, "pdk": None,
                                                "libraries": specs or {n: f"libs/{n}" for n in libs}}))
    return p


# ------------------------------------------------------------------ a stray flat file at format 4


def test_migrate_folds_in_a_stray_flat_file_at_format_4(tmp_path):
    p = _flat_project(tmp_path, {"l": {"inv.sch": HEAD, "inv.sym": SYM, "top.sch": _sch("inv.sym")}})
    prj = Project(p, {})
    assert prj.meta["format"] == 4
    lib = p / "libs" / "l"
    (lib / "late.sch").write_text(_sch("inv.sym", "./inv.sym", "top.sym"))   # a merge of an older branch
    (lib / "late.sym").write_text(SYM)
    (lib / "top" / "top.sch").write_text(_sch("l/inv/inv.sym", "../inv/inv.sym"))   # already folders: untouched
    (p / "changesets").mkdir()
    (p / "changesets" / "cs-abc123.json").write_text(json.dumps({"id": "cs-abc123", "status": "open"}))
    with pytest.raises(cellpath.FlatLayoutError) as e:
        Project(p, {}).library("l").cells(layout=([], []))
    assert "`python -m undine migrate PROJECT` moves them" in str(e.value)
    rep = Project(p, {}, migrate=False).migrate()               # an open changeset (in folders) does not refuse it
    assert rep.moved == {"l": {"late": ["late.sch", "late.sym"]}}
    assert _refs(lib / "late" / "late.sch") == ["l/inv/inv.sym", "l/inv/inv.sym", "top.sym"]
    assert rep.unresolved == {"l": {"late/late.sch": ["top.sym"]}}       # top has no symbol: said, left
    assert _refs(lib / "top" / "top.sch") == ["l/inv/inv.sym", "../inv/inv.sym"]
    assert cellpath.flat_files(lib) == []
    assert [c["name"] for c in Project(p, {}).library("l").cells(layout=([], []))] == ["inv", "late", "top"]
    assert not Project(p, {}, migrate=False).migrate().changed()


def test_cli_migrate_at_format_4_reports_what_it_folded(tmp_path, monkeypatch, capsys):
    from undine import __main__ as cli
    p = _flat_project(tmp_path, {"l": {"inv.sym": SYM}})
    Project(p, {})
    (p / "libs" / "l" / "new.sch").write_text(_sch("inv.sym"))
    monkeypatch.setattr(cli, "discover", lambda roots: {})
    monkeypatch.setattr(sys, "argv", ["undine", "--root", str(tmp_path), "migrate", "p"])
    cli.main()
    out = capsys.readouterr().out
    assert "l: 1 cell(s) moved into cell folders" in out and "already in cell folders" not in out
    assert _refs(p / "libs" / "l" / "new" / "new.sch") == ["l/inv/inv.sym"]


# ------------------------------------------------------------------ references named like a cell folder


def test_a_cell_named_as_its_library_is_rewritten(tmp_path):
    p = _flat_project(tmp_path, {
        "amp": {"amp.sym": SYM, "amp.sch": HEAD},
        "bandgap": {"bandgap.sym": SYM},
        "top": {"t.sch": _sch("amp/amp.sym", "../bandgap/bandgap.sym", "bandgap/bandgap.sym", "amp.sym"),
                "amp.sym": SYM, "amp.sch": HEAD}})             # top has an amp cell too: bare amp.sym is its own
    assert cellpath.parse_ref("amp/amp.sym") is None
    prj = Project(p, {})
    assert prj.migration is not None
    assert _refs(p / "libs" / "top" / "t" / "t.sch") == ["amp/amp/amp.sym", "bandgap/bandgap/bandgap.sym",
                                                          "bandgap/bandgap/bandgap.sym", "top/amp/amp.sym"]
    assert "top" not in prj.migration["unresolved"]


def test_rewriter_reads_a_folder_like_ref_of_a_library_as_flat(tmp_path):
    p = _flat_project(tmp_path, {"bandgap": {"bandgap.sym": SYM}, "top": {"top.sch": HEAD}})
    prj = Project(p, {}, migrate=False)
    rw = cellmigrate.Rewriter(cellmigrate._libs(prj), cellmigrate._legacy_paths(prj))
    base = p / "libs" / "top"
    assert rw.new_ref("bandgap/bandgap.sym", base) == "bandgap/bandgap/bandgap.sym"
    assert rw.new_ref("../bandgap/bandgap.sym", base) == "bandgap/bandgap/bandgap.sym"
    assert rw.new_ref("bandgap.sym", p / "libs" / "bandgap") == "bandgap/bandgap/bandgap.sym"
    assert rw.new_ref("bandgap/bandgap/bandgap.sym", base) is None           # already in its folder form
    assert rw.new_ref("pdk/nfet/nfet.sym", base) is None                    # not a library of the project's


# ------------------------------------------------------------------ the rewrite, the plan


def test_a_rewrite_that_fails_leaves_the_old_text(tmp_path, monkeypatch):
    f = tmp_path / "a.sch"
    f.write_text("old text")

    def full(fd):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(os, "fsync", full)
    with pytest.raises(OSError):
        cellmigrate._write(f, "new text " * 1000)
    assert f.read_text() == "old text" and sorted(x.name for x in tmp_path.iterdir()) == ["a.sch"]
    monkeypatch.undo()
    cellmigrate._write(f, "new text")
    assert f.read_text() == "new text" and sorted(x.name for x in tmp_path.iterdir()) == ["a.sch"]


def test_a_file_where_a_cell_folder_goes_refuses_before_moving(tmp_path, capsys):
    p = _flat_project(tmp_path, {"l": {"a.sch": HEAD, "inv.sch": HEAD, "inv.sym": SYM, "inv": "my notes\n"}})
    prj = Project(p, {})
    assert prj.meta["format"] == 3 and "inv at the library's root is a file" in prj.migration_refused
    assert (p / "libs" / "l" / "a.sch").is_file()                        # nothing moved
    assert [x.name for x in ProjectStore(tmp_path, {}).list()] == ["p"]


# ------------------------------------------------------------------ what a rewritten reference needs


def test_warns_about_a_library_folder_named_otherwise_and_another_package_name(tmp_path):
    p = _flat_project(tmp_path, {"analog_v2": {"inv.sym": SYM, "top.sch": _sch("inv.sym")},
                                 "ana": {"unit.sym": SYM, "big.sch": _sch("unit.sym"),
                                         mf.MANIFEST: '[package]\nname = "ip"\nversion = "1.0.0"\n'}},
                      specs={"analog": "libs/analog_v2", "ana": "libs/ana"})
    prj = Project(p, {})
    warns = prj.migration["warnings"]
    assert any("library analog is the folder" in w and "rename the folder to analog" in w for w in warns), warns
    assert any("library ana is published as package ip" in w and "name the package ana" in w for w in warns), warns
    assert any(line.startswith("warning: library analog") for line in cellmigrate.Report(
        "p", warnings=warns).lines())


# ------------------------------------------------------------------ who sees a migration


def test_listing_projects_never_migrates(tmp_path):
    p = _flat_project(tmp_path, {"l": {"inv.sym": SYM}})
    assert [x.name for x in ProjectStore(tmp_path, {}).list()] == ["p"]
    assert json.loads((p / "project.json").read_text())["format"] == 3
    assert (p / "libs" / "l" / "inv.sym").is_file()


def test_the_server_drops_its_editors_after_a_migration_made_elsewhere(tmp_path):
    from undine.server.api import Server
    p = _flat_project(tmp_path, {"l": {"inv.sym": SYM, "top.sch": HEAD}})
    (p / "changesets").mkdir()
    rec = p / "changesets" / "cs-abc123.json"
    rec.write_text(json.dumps({"id": "cs-abc123", "status": "open"}))
    srv = Server(tmp_path, {}, [tmp_path])
    assert srv.project("p").meta["format"] == 3                  # refused while the changeset is open
    stale = p / "libs" / "l" / "top.sch"
    srv.editors[stale] = object()                                # an editor holding the flat path
    rec.write_text(json.dumps({"id": "cs-abc123", "status": "discarded"}))
    Project(p, {}, migrate=False).migrate()                      # `python -m undine migrate p`, another process
    assert srv.project("p").migration is None                    # this open did not migrate it ...
    assert stale not in srv.editors                              # ... and the editor is dropped all the same


# ------------------------------------------------------------------ an update from a flat version


def test_update_review_compares_a_flat_predecessor_by_its_cells():
    a_bytes = {"comp.sym": SYM.encode(), "comp.sch": HEAD.encode(), "gone.sym": SYM.encode(), "README.md": b"x"}
    b_bytes = {"comp/comp.sym": SYM2.encode(), "comp/comp.sch": HEAD.encode(), "README.md": b"x"}

    def side(files):
        return celldiff.Side({k: str(hash(v)) for k, v in files.items()}, lambda path, cap: files.get(path))
    rows = celldiff.cells(side(a_bytes), side(b_bytes), {})
    assert [(r["cell"], r["do"]) for r in rows] == [("gone", "del"), ("comp", "mod")]
    assert rows[1]["views"] == ["symbol"] and rows[1]["symbol"]["added"] == ["B"]
    assert celldiff.flat(a_bytes) and not celldiff.flat(b_bytes)
    ch = depreview._file_changes({k: str(hash(v)) for k, v in a_bytes.items()},
                                 {k: str(hash(v)) for k, v in b_bytes.items()})
    assert ch == {"added": [], "removed": ["gone/gone.sym"], "modified": ["comp/comp.sym"]}
    assert deps.changed_cells(["gone.sym", "comp/comp.sym"]) == {"gone": {".sym"}, "comp": {".sym"}}


def test_install_diff_and_renames_read_a_flat_install(tmp_path):
    old, new = tmp_path / "old", tmp_path / "new"
    for d, files in ((old, {"comp.sym": SYM, "gone.sym": SYM, "unit.oas": "u"}),
                     (new, {"comp/comp.sym": SYM2, "unit/unit.oas": "u", "keep/keep.sym": SYM})):
        for rel, text in files.items():
            (d / rel).parent.mkdir(parents=True, exist_ok=True)
            (d / rel).write_text(text)
    assert deps._diff_files(old, new) == {"added": ["keep/keep.sym"], "removed": ["gone/gone.sym"],
                                          "modified": ["comp/comp.sym"]}
    (new / mf.MANIFEST).write_text('[package]\nname = "ip"\nversion = "2.0.0"\n\n[renames]\n"2.0.0" = { gone = "keep" }\n')
    (old / mf.MANIFEST).write_text('[package]\nname = "ip"\nversion = "1.0.0"\n')
    assert deps._renamed(old, new, "ip") == {"gone": "keep"}


# ------------------------------------------------------------------ a package mixing the layouts


def test_a_package_with_a_stray_flat_file_beside_its_folders_is_refused(tmp_path):
    m = mf.Manifest(name="ip", version=mf.parse(b'[package]\nname = "ip"\nversion = "1.0.0"\n', "x").version,
                    include=("*/*.sch", "*/*.sym", "*.sym"))
    files = ["inv/inv.sch", "inv/inv.sym", "old.sym", mf.MANIFEST]
    with pytest.raises(mf.ManifestError, match="old.sym at the top of the package"):
        mf.check_files(m, files, "ip", strict=True)
    mf.check_files(m, ["inv/inv.sch", "inv/inv.sym", mf.MANIFEST], "ip", strict=True)


def _git(d: Path, *a: str) -> str:
    return subprocess.run(["git", "-C", str(d), "-c", "user.name=t", "-c", "user.email=t@t", *a],
                          check=True, capture_output=True, text=True).stdout.strip()


@pytest.mark.skipif(not shutil.which("git"), reason="needs git")
def test_a_flat_version_is_refused_when_it_is_locked(tmp_path, fresh_store):
    def repo_at(name: str, manifest: bool) -> Path:
        repo = tmp_path / "src" / name
        repo.mkdir(parents=True)
        if manifest:
            (repo / mf.MANIFEST).write_text(f'[package]\nname = "{name}"\nversion = "1.0.0"\n')
        (repo / "comp.sym").write_text(SYM)
        (repo / "comp.sch").write_text(HEAD)
        _git(repo, "init", "-q")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "v1")
        _git(repo, "tag", "v1.0.0")
        return repo
    store = ProjectStore(tmp_path / "projects", {})
    prj = store.create("p")
    # a manifest's [files] selection is checked (check_files: "manifest")
    with pytest.raises(deps.ResolveError, match="the layout before cell folders"):
        deps.add(prj, "ip", str(repo_at("ip", True)), "v1.0.0")
    # a tree without a manifest is not: its cells are not seen by the clash check either; refused for its layout
    before = (prj.path / "project.json").read_bytes()
    with pytest.raises(deps.ResolveError) as e:
        deps.add(store.get("p"), "plain", str(repo_at("plain", False)), "v1.0.0")
    assert [p.code for p in e.value.problems] == ["layout_format"], str(e.value)
    assert "comp.sch, comp.sym are at the top of the package" in str(e.value)
    assert (prj.path / "project.json").read_bytes() == before
    assert not deps.dep_dir(prj.path, "plain").exists()


# ------------------------------------------------------------------ the merge check


@pytest.mark.skipif(not shutil.which("git"), reason="needs git")
def test_merge_check_says_a_flat_cell_file_is_not_read(tmp_path, monkeypatch):
    from undine.vcs import gitmerge
    for k, v in {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                 "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}.items():
        monkeypatch.setenv(k, v)
    d = tmp_path / "prj"
    lib = d / "libs" / "l"
    (lib / "inv").mkdir(parents=True)
    (d / "project.json").write_text(json.dumps({"name": "prj", "format": 4, "pdk": None, "libraries": {"l": "libs/l"}}))
    (lib / "inv" / "inv.sch").write_text(HEAD)
    (lib / "inv" / "inv.sym").write_text(SYM)
    _git(d, "init", "-q")
    _git(d, "add", "-A")
    _git(d, "commit", "-qm", "base")
    _git(d, "checkout", "-qb", "old")
    (lib / "newcell.sch").write_text(_sch("inv.sym"))           # made before the migration, on another branch
    _git(d, "add", "-A")
    _git(d, "commit", "-qm", "old")
    _git(d, "checkout", "-q", "-")
    (lib / "inv" / "inv.sch").write_text(_sch("l/inv/inv.sym"))
    _git(d, "commit", "-qam", "ours")
    subprocess.run(["git", "-C", str(d), "merge", "--no-commit", "--no-ff", "old"], capture_output=True)
    check = gitmerge.merge_check(d)
    assert [w["path"] for w in check["warnings"]] == ["libs/l/newcell.sch"]
    assert "python -m undine migrate" in check["warnings"][0]["warning"]
    _git(d, "commit", "-qm", "merged")
    assert [w["path"] for w in gitmerge.merge_check(d, "HEAD")["warnings"]] == ["libs/l/newcell.sch"]


# ------------------------------------------------------------------ a changeset opened before the migration


R_SYM = 'v {}\nK {type=resistor\nformat="@name @pinlist @value"\ntemplate="name=R1 value=1k"}\n' \
        'B 5 -2.5 -32.5 2.5 -27.5 {name=P}\nB 5 -2.5 27.5 2.5 32.5 {name=M}\n'


@pytest.mark.skipif(not shutil.which("git"), reason="needs git")
def test_a_changeset_opened_before_the_migration_applies_then_is_not_reverted(tmp_path, monkeypatch):
    from undine.server.api import Server
    from undine.store.changeset import ChangesetError, Changesets
    for k, v in {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                 "GIT_COMMITTER_EMAIL": "t@t"}.items():
        monkeypatch.setenv(k, v)
    top = HEAD + "C {r.sym} 0 0 0 0 {name=R1 value=1k}\n"
    p = _flat_project(tmp_path, {"l": {"r.sym": R_SYM, "top.sch": top, "old.sym": R_SYM}})
    real = cellmigrate.migrate

    def older_undine(prj, fold=False):              # the changeset was opened by an Undine before cell folders
        raise cellmigrate.MigrationRefused("not yet")
    monkeypatch.setattr(cellmigrate, "migrate", older_undine)
    srv = Server(tmp_path, {}, [tmp_path])
    cs = Changesets(srv)
    meta = cs.create("p", "Raise R1")
    work = srv.preview(meta["preview"]).work
    (work / "libs" / "l" / "top.sch").write_text(top.replace("value=1k", "value=10k"))
    (work / "libs" / "l" / "old.sym").unlink()
    monkeypatch.setattr(cellmigrate, "migrate", real)
    assert "cs-" in (srv.project("p").migration_refused or "")  # refused now: the changeset is open
    cs.apply("p", meta["id"], "user")                            # the way out the refusal names
    prj = srv.project("p")                                       # an open after it migrated it
    assert prj.meta["format"] == 4 and prj.migration_refused is None
    sch = p / "libs" / "l" / "top" / "top.sch"
    assert "value=10k" in sch.read_text() and _refs(sch) == ["l/r/r.sym"]
    assert not (p / "libs" / "l" / "old.sym").exists() and not (p / "libs" / "l" / "old").exists()
    with pytest.raises(ChangesetError, match="applied before the project's cells moved into cell folders"):
        cs.revert("p", meta["id"], "user")
    assert cellpath.flat_files(p / "libs" / "l") == []
    assert xschem.parse(sch.read_text()).comps[0].props["value"] == "10k"
