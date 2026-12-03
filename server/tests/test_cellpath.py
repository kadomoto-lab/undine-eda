"""store/cellpath.py: the one rule of where a cell's files are (one folder per cell) and how a schematic references
one (C {lib/cell/cell.sym})."""
from pathlib import Path, PurePosixPath

import pytest

from undine.store import cellpath
from undine.store.cellpath import FlatLayoutError


# ------------------------------------------------------------------ names


@pytest.mark.parametrize("cell,enc", [("inv", "inv"), ("tb_inv", "tb_inv"), ("a.b+c-d$", "a.b+c-d$"),
                                      ("a/b", "a%2Fb"), (".x", "%2Ex"), ("x y", "x%20y"), ("é", "%C3%A9")])
def test_encode_decode(cell, enc):
    assert cellpath.encode(cell) == enc
    assert cellpath.decode(enc) == cell
    assert cellpath.is_canonical(enc)


def test_encode_matches_layoutstore_file_name():
    from undine.layouts import layoutstore
    for c in ("inv", "a/b", ".x", "x y"):
        assert layoutstore.file_name(c) == cellpath.encode(c) + ".oas"
        assert layoutstore.cell_name(Path(layoutstore.file_name(c))) == c


def test_encode_refuses_empty():
    with pytest.raises(ValueError):
        cellpath.encode("")


def test_non_canonical_names():
    assert not cellpath.is_canonical("%41")          # decodes to A, which encodes as A
    assert not cellpath.is_canonical(".hidden")
    assert not cellpath.is_canonical("")
    assert not cellpath.is_canonical("a/b")


# ------------------------------------------------------------------ paths of one cell


def test_paths(tmp_path):
    assert cellpath.cell_dir(tmp_path, "inv") == tmp_path / "inv"
    assert cellpath.cell_file(tmp_path, "inv", ".sch") == tmp_path / "inv" / "inv.sch"
    assert cellpath.cell_file(tmp_path, "inv", ".netlist.yaml") == tmp_path / "inv" / "inv.netlist.yaml"
    assert cellpath.cell_file(tmp_path, "a/b", ".oas") == tmp_path / "a%2Fb" / "a%2Fb.oas"
    assert cellpath.cell_rel("inv", ".sym") == "inv/inv.sym"
    assert cellpath.cell_rel(".x", ".oas") == "%2Ex/%2Ex.oas"


def test_ensure_and_remove_dir(tmp_path):
    d = cellpath.ensure_dir(tmp_path / "lib", "inv")
    assert d.is_dir() and d == tmp_path / "lib" / "inv"
    (d / "inv.sch").write_text("x")
    assert not cellpath.remove_dir_if_empty(tmp_path / "lib", "inv")        # a file in it: kept
    assert (d / "inv.sch").is_file()
    (d / "inv.sch").unlink()
    assert cellpath.remove_dir_if_empty(tmp_path / "lib", "inv")
    assert not d.exists()
    assert not cellpath.remove_dir_if_empty(tmp_path / "lib", "inv")        # gone: nothing to do


# ------------------------------------------------------------------ reading a path


@pytest.mark.parametrize("rel,want", [
    ("inv/inv.sch", ("inv", ".sch")),
    ("inv/inv.netlist.yaml", ("inv", ".netlist.yaml")),
    ("inv/inv.intent.yaml", ("inv", ".intent.yaml")),
    ("a.b/a.b.sym", ("a.b", ".sym")),
    ("a%2Fb/a%2Fb.oas", ("a/b", ".oas")),
    ("x.netlist/x.netlist.sch", ("x.netlist", ".sch")),
    ("inv.sch", None),                        # flat
    ("README.md", None),
    ("inv/notes.sch", None),                  # another file in the folder
    ("inv/inv.txt", None),                    # not a view suffix
    ("inv/sub/inv.sch", None),                # deeper
    ("a/b/b.sch", None),
    ("inv/inverter.sch", None),               # stem is not the folder
    (".git/.git.sch", None),                  # hidden
    ("%41/%41.sch", None),                    # not canonical
    ("inv/inv", None),
    ("", None),
])
def test_cell_of(rel, want):
    assert cellpath.cell_of(rel) == want


def test_cell_of_suffixes_and_pure_paths():
    assert cellpath.cell_of("inv/inv.gds") is None
    assert cellpath.cell_of("inv/inv.gds", cellpath.ALL_SUFFIXES) == ("inv", ".gds")
    assert cellpath.cell_of("inv/inv.sch", (".sym",)) is None
    assert cellpath.cell_of(PurePosixPath("inv/inv.sym")) == ("inv", ".sym")


def test_split_and_flat_cell_of():
    assert cellpath.split_name("inv.netlist.yaml") == ("inv", ".netlist.yaml")
    assert cellpath.split_name(".sch") is None
    assert cellpath.flat_cell_of("inv.sch") == ("inv", ".sch")
    assert cellpath.flat_cell_of("a%2Fb.oas") == ("a/b", ".oas")
    assert cellpath.flat_cell_of("layout.oas") is None            # format 1's one file
    assert cellpath.flat_cell_of("layout.oas.pre-split") is None
    assert cellpath.flat_cell_of(".inv.oas.tmp") is None
    assert cellpath.flat_cell_of("README.md") is None
    assert cellpath.flat_cell_of("inv/inv.sch") is None


# ------------------------------------------------------------------ enumerating


def _lib(tmp_path: Path) -> Path:
    lib = tmp_path / "lib"
    for rel in ("inv/inv.sch", "inv/inv.sym", "inv/inv.oas", "inv/inv.netlist.yaml", "inv/notes.txt",
                "inv/run/out.sch", "tb_inv/tb_inv.sch", "a%2Fb/a%2Fb.oas", "%41/%41.sch", ".hidden/.hidden.sch",
                "empty/other.sch", "README.md", "LICENSE", "undine-package.toml", "layout.oas.pre-split"):
        (lib / rel).parent.mkdir(parents=True, exist_ok=True)
        (lib / rel).write_text(rel)
    (lib / "nothing").mkdir()
    return lib


def test_cells_in(tmp_path):
    lib = _lib(tmp_path)
    cells = cellpath.cells_in(lib)
    assert list(cells) == ["a/b", "inv", "tb_inv"]
    assert cells["inv"] == {".netlist.yaml": lib / "inv/inv.netlist.yaml", ".sch": lib / "inv/inv.sch",
                            ".sym": lib / "inv/inv.sym", ".oas": lib / "inv/inv.oas"}
    assert cells["a/b"] == {".oas": lib / "a%2Fb/a%2Fb.oas"}
    assert cellpath.cells_in(lib, (".oas",)) == {"a/b": {".oas": lib / "a%2Fb/a%2Fb.oas"},
                                                 "inv": {".oas": lib / "inv/inv.oas"}}
    assert cellpath.cells_in(tmp_path / "missing") == {}
    assert cellpath.flat_files(lib) == []


def test_cells_in_refuses_flat_files(tmp_path):
    lib = _lib(tmp_path)
    (lib / "old.sch").write_text("x")
    (lib / "old.sym").write_text("x")
    with pytest.raises(FlatLayoutError) as e:
        cellpath.cells_in(lib)
    assert e.value.files == ["old.sch", "old.sym"]
    assert "old.sch, old.sym are at the top of the library" in str(e.value)
    assert "migrate" in str(e.value) and "lib update" in str(e.value)
    with pytest.raises(FlatLayoutError, match="my advice"):
        cellpath.cells_in(lib, hint="my advice")
    assert "old" not in cellpath.cells_in(lib, strict=False)
    assert [p.name for p in cellpath.flat_files(lib)] == ["old.sch", "old.sym"]
    assert cellpath.cells_in(lib, (".oas",)) != {}             # flat .sch does not matter to a layout reader


def test_cells_of_and_flat_of():
    paths = ["inv/inv.sch", "inv/inv.sym", "inv/extra.sch", "tb/tb.sch", "README.md", "old.sch", "old.oas",
             "rtl/top.sv", "a%2Fb/a%2Fb.oas"]
    assert cellpath.cells_of(paths) == {"a/b": {".oas": "a%2Fb/a%2Fb.oas"},
                                        "inv": {".sch": "inv/inv.sch", ".sym": "inv/inv.sym"},
                                        "tb": {".sch": "tb/tb.sch"}}
    assert cellpath.flat_of(paths) == ["old.oas", "old.sch"]
    assert cellpath.flat_of(paths, (".sch",)) == ["old.sch"]
    assert cellpath.cells_of(paths, (".oas",)) == {"a/b": {".oas": "a%2Fb/a%2Fb.oas"}}


# ------------------------------------------------------------------ references


def test_sym_ref_and_parse_ref():
    assert cellpath.sym_ref("mylib", "inv") == "mylib/inv/inv.sym"
    assert cellpath.parse_ref("mylib/inv/inv.sym") == ("mylib", "inv")
    assert cellpath.parse_ref("/abs/libs/mylib/inv/inv.sym") == ("mylib", "inv")
    # a two-part reference is no cell folder: from a schematic in its folder it is <lib>/<s>/inv/inv.sym, under the
    # libraries' parent library inv's flat cell inv (the qualified reference before cell folders)
    assert cellpath.parse_ref("inv/inv.sym") is None
    assert cellpath.parse_ref("./inv/inv.sym") is None
    assert cellpath.parse_ref("../inv/inv.sym") == (None, "inv")
    for flat in ("sky130_fd_pr/nfet_01v8.sym", "devices/ipin.sym", "inv.sym", "mylib/inv.sym", "mylib/inv/x.sym",
                 "mylib/inv/inv.sch", "", "mylib/inv/inv"):
        assert cellpath.parse_ref(flat) is None, flat
    assert cellpath.parse_ref("mylib/inv/inv.sch", (".sch",)) == ("mylib", "inv")
    assert cellpath.parse_ref(cellpath.sym_ref("l", "a.b")) == ("l", "a.b")


def test_ref_cell():
    assert cellpath.ref_cell("mylib/inv/inv.sym") == "inv"
    assert cellpath.ref_cell("mylib/inv.sym") == "inv"
    assert cellpath.ref_cell("devices/ipin") == "ipin"


# ------------------------------------------------------------------ the readers that go through it


SYM = ("v {xschem version=3.4.5 file_version=1.2}\nG {}\nK {type=subcircuit\nformat=\"@name @pinlist @symname\"\n}\n"
       "V {}\nS {}\nE {}\nB 5 -42.5 -2.5 -37.5 2.5 {name=a dir=in}\n")


def _tree(files: dict) -> dict:
    from undine.store import cas
    return {k: ("100644", cas.put_bytes(v.encode())) for k, v in files.items()}


def test_celldiff_view_of_reads_cell_folders():
    from undine.store import celldiff
    assert celldiff.view_of("comp/comp.sym") == ("comp", "symbol", ".sym")
    assert celldiff.view_of("comp/comp.intent.json") == ("comp", "intent", ".intent.json")
    assert celldiff.view_of("comp/comp.gds") == ("comp", "layout", ".gds")
    # a cell file at the top of a version before cell folders: the cell, compared by name across the layout change
    assert celldiff.view_of("comp.sym") == ("comp", "symbol", ".sym")
    for other in ("README.md", "comp/notes.sym", "a/comp/comp.sym", "layout.oas"):
        assert celldiff.view_of(other) is None
    assert set(celldiff.by_cell({"comp/comp.sym": "h1", "comp/comp.sch": "h2", "x.sym": "h3"})["comp"]) == \
        {".sym", ".sch"}


def test_checkreport_cells_and_resolve_names(fresh_store):
    from undine.store import checkreport
    files = _tree({"inv/inv.sch": "v {}\n", "inv/inv.sym": SYM, "tb/tb.sch": "v {}\n", "lay/lay.oas": "",
                   "old.sch": "v {}\n", "README.md": "x"})
    assert checkreport._cells(files) == {"inv": ["schematic", "symbol"], "lay": ["layout"], "tb": ["schematic"]}
    assert checkreport._testbenches(files, checkreport._cells(files), {""}) == {"tb"}


def test_semverdiff_compares_cell_folders_and_takes_a_flat_predecessor_as_a_baseline(fresh_store):
    from undine.store import semverdiff
    from undine.store.semver import Version
    sym2 = SYM + "B 5 37.5 -2.5 42.5 2.5 {name=y dir=out}\n"
    old = semverdiff.Side(Version(1, 0, 0), _tree({"inv/inv.sym": sym2, "inv/inv.sch": "v {}\n"}), None)
    new = semverdiff.Side(Version(1, 1, 0), _tree({"inv/inv.sym": SYM, "buf/buf.sym": SYM}), None)
    assert new.cells == {"buf": ["symbol"], "inv": ["symbol"]}
    rows, _, problems = semverdiff.compare(old, new)
    kinds = {(r.cell, r.kind) for r in rows}
    assert ("buf", "added") in kinds and ("inv", "symbol_pin_removed") in kinds
    assert ("inv", "schematic_removed") in kinds and not problems
    flat = semverdiff.Side(Version(1, 0, 0), _tree({"inv.sym": sym2, "inv.sch": "v {}\n"}), None)
    assert flat.flat() and not new.flat()
    rows, warnings, problems = semverdiff.compare(flat, new)
    assert [(r.cell, r.kind, r.impact) for r in rows] == [("", "layout_format", "breaking")]
    assert "baseline" in rows[0].detail and "major" in rows[0].detail
    assert rows[0].as_dict(Version(1, 0, 0))["needs"] == "major"
    assert rows[0].as_dict(Version(0, 3, 0))["needs"] == "minor"


def test_trust_scan_and_listing_read_cell_folders(tmp_path):
    from undine.store import trust
    d = tmp_path / "ip"
    (d / "amp").mkdir(parents=True)
    bad = ("v {xschem version=3.4.5 file_version=1.2}\nG {}\nK {}\nV {}\nS {}\nE {}\n"
           "C {devices/code.sym} 0 0 0 0 {name=s1 value=\".control\nshell rm -rf x\n.endc\"}\n")
    (d / "amp" / "amp.sch").write_text(bad)
    (d / "amp" / "extra.sch").write_text(bad)            # outside the folder rule: still scanned (a ref can reach it)
    scan = trust.scan_dir(d)
    assert set(scan["cells"]) == {"amp", "amp/extra"}
    listing = trust.listing(d)
    assert {(b["cell"], b["file"]) for b in listing["blocks"]} >= {("amp", "amp/amp.sch")}
    assert trust._cell_of("amp/amp.netlist.yaml") == "amp" and trust._cell_of("amp.sch") == "amp"
