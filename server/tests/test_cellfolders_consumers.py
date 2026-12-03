"""Cell folders (project format 4, store/cellpath.py) as the dependency, package, changeset and git-history modules read
them: a cell is `<lib>/<cell>/<cell><suffix>`, a schematic places a project's or a package's cell as
`C {<lib>/<cell>/<cell>.sym}`, and a cell file at the top of a library is refused loudly (FlatLayoutError) where a
library is read, never taken for a library without cells."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from undine.schematics import xschem  # noqa: E402
from undine.store import cellpath, cellviews, depreview, deps, pkgsource, renamerefs  # noqa: E402
from undine.store.project import Library  # noqa: E402
from undine.vcs import gitmerge, history  # noqa: E402

HEAD = "v {xschem version=3.4.5 file_version=1.2}\nG {}\nK {}\nV {}\nS {}\nE {}\n"
SYM = "v {}\nK {type=subcircuit}\n"


def _sch(*placed: str) -> str:
    return HEAD + "".join(f"C {{{s}}} {i * 100} 0 0 0 {{name=x{i}}}\n" for i, s in enumerate(placed))


def _write(lib: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        f = lib / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
    return lib


class _Prj:
    """The part of a Project these readers use: its own libraries (and dependencies) by name."""

    def __init__(self, libs: dict[str, Library], deps_: dict[str, Library] | None = None):
        self.libs, self.deps = libs, deps_ or {}

    def library_specs(self):
        return {**{n: {"path": str(x.path)} for n, x in self.libs.items()},
                **{n: {"git": "https://example.org/x.git", "rev": "v1"} for n in self.deps}}

    def library(self, name):
        return {**self.libs, **self.deps}[name]

    def libraries(self):
        return {**self.libs, **self.deps}


# ------------------------------------------------------------------ deps


def test_changed_cells_reads_the_cell_from_its_folder():
    got = deps.changed_cells(["inv/inv.sch", "inv/inv.oas", "comp/comp.netlist.yaml", "README.md", "old.sch",
                              "inv/notes.sch", "a/b/b.sch"])
    # old.sch: a cell file of an install before cell folders, which an update to cell folders removes
    assert got == {"inv": {".sch", ".oas"}, "comp": {".netlist.yaml"}, "old": {".sch"}}


def test_installed_cells_are_folders_and_a_flat_install_has_none(tmp_path):
    d = _write(tmp_path / "ip", {"inv/inv.sym": SYM, "unit/unit.oas": "", "notes/notes.txt": "", "README.md": ""})
    assert deps._cells(d) == ["inv", "unit"]
    assert sorted(deps._rel_files(d)) == ["inv/inv.sym", "unit/unit.oas"]
    _write(d, {"old.sch": HEAD})
    assert deps._cells(d) == ["inv", "unit"]                 # status names the flat file (FlatLayoutError text)
    with pytest.raises(cellpath.FlatLayoutError) as e:
        deps._rel_files(d, strict=True, hint=deps.flat_hint("ip"))
    assert "old.sch" in str(e.value) and "lib update" in str(e.value)


def test_project_cells_refuse_a_library_not_migrated(tmp_path):
    lib = _write(tmp_path / "libs" / "mylib", {"inv/inv.sch": HEAD, "unit/unit.oas": ""})

    class P:
        def library_specs(self):
            return {"mylib": {"path": "libs/mylib"}}

        def lib_path(self, p):
            return tmp_path / p
    assert deps._project_cells(P()) == {"mylib": {"inv"}}    # a layout-only cell is no logic cell
    _write(lib, {"top.sch": HEAD})
    with pytest.raises(cellpath.FlatLayoutError):
        deps._project_cells(P())


# ------------------------------------------------------------------ depreview


def test_review_finds_the_project_schematics_placing_a_package_cell_by_its_folder(tmp_path):
    lib = _write(tmp_path / "mylib", {
        "top/top.sch": _sch("ip/comp/comp.sym", "ip/other/other.sym", "sky130_fd_pr/nfet_01v8.sym"),
        "tb/tb.sch": _sch("ip/comp/comp.sym"),
        "flatref/flatref.sch": _sch("ip/comp.sym")})          # the form before cell folders: not a placement
    prj = _Prj({"mylib": Library("mylib", lib)})
    got = depreview._placements(prj, ["ip"])
    assert got == {("ip", "comp"): ["mylib/tb", "mylib/top"], ("ip", "other"): ["mylib/top"]}
    used = depreview._used_by(prj, "ip", {"modified": ["comp/comp.sym", "README.md"], "removed": [], "added": []})
    assert used == ["mylib/tb (schematic) places comp", "mylib/top (schematic) places comp"]


# ------------------------------------------------------------------ pkgsource


def test_placements_read_folder_refs_and_pdk_refs(tmp_path):
    lib = _write(tmp_path / "ip", {
        "top/top.sch": _sch("dep/comp/comp.sym", "sky130_fd_pr/nfet_01v8.sym", "inv.sym", "../unit/unit.sym",
                            "ip/inv/inv.sym"),
        "unit/unit.sch": _sch("devices/res.sym"), "README.md": "x"})
    assert pkgsource.placements(lib) == {"dep": {"comp": ["top"]}, "sky130_fd_pr": {"nfet_01v8": ["top"]},
                                         "": {"inv": ["top"], "unit": ["top"]}, "ip": {"inv": ["top"]},
                                         "devices": {"res": ["unit"]}}
    _write(lib, {"flat.sch": HEAD})
    with pytest.raises(cellpath.FlatLayoutError):
        pkgsource.placements(lib)


# ------------------------------------------------------------------ renamerefs


def test_rename_rewrites_the_folder_reference():
    text = _sch("ip/comp/comp.sym", "ip/keep/keep.sym")
    ids = xschem.comp_ids(xschem.parse(text))
    r = renamerefs.Ref("mylib", "top", Path("top.sch"), ids[0], "ip", "comp", "comparator", "1.1.0", None)
    out = renamerefs.rewritten(text, [r])
    assert "C {ip/comparator/comparator.sym}" in out and "C {ip/keep/keep.sym}" in out
    assert "ip/comp/comp.sym" not in out
    moved = renamerefs.Ref("mylib", "top", Path("top.sch"), ids[0], "ip", "comp", "comparator", "1.1.0", True,
                           "pin a removed")
    assert renamerefs.left(renamerefs.Plan([moved]))[0]["to"] == "ip/comparator/comparator.sym"
    with pytest.raises(ValueError, match="no longer places ip/comp/comp.sym"):
        renamerefs.rewritten(out, [r])


def test_own_schematics_are_the_cell_folders(tmp_path):
    lib = _write(tmp_path / "mylib", {"top/top.sch": HEAD, "inv/inv.sym": SYM, "README.md": ""})
    got = renamerefs._own_schematics(_Prj({"mylib": Library("mylib", lib)}))
    assert got == [("mylib", "top", lib / "top" / "top.sch")]


# ------------------------------------------------------------------ cellviews


def test_users_match_the_folder_reference_in_every_library(tmp_path):
    a = _write(tmp_path / "a", {"inv/inv.sch": HEAD, "inv/inv.sym": SYM,
                                "buf/buf.sch": _sch("a/inv/inv.sym", "devices/ipin.sym"),
                                "tb_inv/tb_inv.sch": _sch("a/inv/inv.sym", "devices/vsource.sym"),
                                "bare/bare.sch": _sch("inv.sym", "devices/ipin.sym")})   # no longer resolves
    b = _write(tmp_path / "b", {"top/top.sch": _sch("a/inv/inv.sym", "devices/ipin.sym")})
    prj = _Prj({"a": Library("a", a), "b": Library("b", b)})
    tests, used = cellviews.users(prj, "a", "inv", {})
    assert tests == [{"lib": "a", "cell": "tb_inv", "why": ["places inv"]}]
    assert sorted((u["lib"], u["cell"]) for u in used) == [("a", "buf"), ("b", "top")]


# ------------------------------------------------------------------ git history


def _history_project(libs: dict[str, str]) -> history._Project:
    p = history._Project.__new__(history._Project)
    p.libs, p.lib_of = libs, {v: k for k, v in libs.items()}
    return p


def test_history_places_folder_files_and_flat_files_of_old_commits():
    p = _history_project({"mylib": "libs/mylib"})
    assert p.place("libs/mylib/inv/inv.sch") == ("mylib", "inv", "schematic")
    assert p.place("libs/mylib/inv/inv.netlist.yaml") == ("mylib", "inv", "netlist")
    assert p.place("libs/mylib/a%2Fb/a%2Fb.oas") == ("mylib", "a/b", "layout")
    assert p.place("libs/gone/inv/inv.sym") == ("gone", "inv", "symbol")          # a library removed since
    assert p.place("libs/mylib/inv.sch") == ("mylib", "inv", "schematic")        # a commit before cell folders
    for other in ("libs/mylib/inv/notes.sch", "libs/mylib/%41/%41.sch", "libs/mylib/inv/sub/inv.sch",
                  "libs/mylib/.x/.x.sch", "libs/mylib/README.md", "history/mylib.jsonl"):
        assert p.place(other) is None, other


def test_history_of_a_cell_asks_for_its_folder_and_its_flat_files():
    paths = _history_project({"mylib": "libs/mylib"}).cell_paths("mylib", "inv")
    assert "libs/mylib/inv/inv.sch" in paths and "libs/mylib/inv/inv.oas" in paths
    assert "libs/mylib/inv.sch" in paths and "libs/mylib/inv.oas" in paths


# ------------------------------------------------------------------ merge check


class _Parser:
    def __init__(self, symbols: dict[str, list[str]], ghosts: dict[str, list[str]] | None = None):
        self.symbols, self.ghosts = symbols, ghosts or {}

    def schematic(self, oid, data):
        return self.symbols.get(oid, [])

    def layout(self, oid, data):
        return self.ghosts.get(oid, [])


def test_merge_check_hierarchy_reads_cell_folders():
    files = {"libs/l/top/top.sch": "o1", "libs/l/top/top.oas": "o5", "libs/l/inv/inv.sym": "o2",
             "libs/l/inv/inv.sch": "o3", "libs/l/sub/sub.oas": "o6", "libs/l/old.sch": "o4",
             "libs/l/top/notes.sch": "o7"}
    h = gitmerge._Hierarchy(files, lambda p: b"", {"l": "libs/l"},
                            _Parser({"o1": ["l/inv/inv.sym", "inv.sym", "sky130_fd_pr/nfet_01v8.sym"]},
                                    {"o5": ["sub"]}))
    assert sorted(h.cells) == [("l", "inv"), ("l", "sub"), ("l", "top")]
    assert "libs/l/old.sch" not in h.files and "libs/l/top/notes.sch" not in h.files
    assert h.children(("l", "top")) == [("l", "inv"), ("l", "sub")]


def test_merge_check_worktree_lists_cell_folder_files(tmp_path, monkeypatch):
    _write(tmp_path / "libs" / "l", {"inv/inv.sch": HEAD, "inv/inv.sym": SYM, "inv/notes.txt": "", "top.sch": HEAD})
    repo = gitmerge._Repo.__new__(gitmerge._Repo)
    repo.top = tmp_path

    def hash_objects(top, *args, input=b""):              # git hash-object --stdin-paths: an id per path
        return b"".join(b"%040d\n" % i for i, _ in enumerate(input.decode().splitlines()))
    monkeypatch.setattr(gitmerge, "_git", hash_objects)
    assert sorted(repo.worktree(["libs/l"])) == ["libs/l/inv/inv.sch", "libs/l/inv/inv.sym"]
