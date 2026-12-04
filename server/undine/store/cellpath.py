"""Where a cell's files are in a library: one folder per cell (project format 4).

    libs/<lib>/                       a project library (or .undine/deps/<lib>, an installed dependency)
        inv/                          the folder of cell `inv`
            inv.sch  inv.sym          its views: schematic, symbol,
            inv.oas                   layout (layoutstore.py), netlist (netlist.py), intent, RTL
            inv.netlist.yaml  inv.intent.yaml  inv.sv
        tb_inv/tb_inv.sch             a testbench is a cell like any other
        nfet_01v8_3f2a1c/nfet_01v8_3f2a1c.oas   so is a layout-only cell (a PCell variant, a copied standard cell)
        README.md  LICENSE  undine-package.toml  layout.oas.pre-split     not cells: they stay at the library's root

The folder's name and the stem of every view file in it are the cell name, %-encoded the way layoutstore has always
named layout files (`encode`): a name of [A-Za-z0-9_.+$-] that does not start with a dot is itself; anything else
is quoted, so a layout cell called `a/b` or `.x` still gets one plain path component. Every cell name NAME_RE allows
(schematic, symbol and RTL cells) is its own encoding. A file is a view of a cell only as
`<encoded cell>/<encoded cell><suffix>` with `suffix` one of the view suffixes: any other file in a cell folder (a
flow's output, an include file, notes) is not a view, and readers ignore it. A folder whose name is not the canonical
encoding of the name it decodes to (`%41` for `A`) holds no cell either, so two folders never name one cell.

PDK libraries (an Xschem PDK's symbols, libs.ref, Xschem's devices) keep their own flat layout and are never read
through this module's folder functions; `Library.cell_path` / `Library.cell_dir` (project.py) know which is which.

Schematics place a project's or a dependency's cell by its folder path below the libraries' parent directory,
`C {<lib>/<cell>/<cell>.sym}` (`sym_ref`, `parse_ref`): with XSCHEM_LIBRARY_PATH (and Undine's symbol paths) at the
libraries' parent, real Xschem resolves the same reference. PDK and device references (`sky130_fd_pr/nfet_01v8.sym`,
`devices/ipin.sym`) are unchanged.

A cell file at the top of a project's or a dependency's library is the layout of an Undine before cell folders:
`cells_in` refuses it (FlatLayoutError) unless asked not to, and `flat_files` / `flat_of` list such files. The
project migration (project.py, format 3 -> 4) is the one reader of that layout.

The functions here are pure path arithmetic (no KLayout, no YAML): every module that enumerates cells, builds a cell's
file path or reads a cell reference goes through them, so the rule is written once.
"""
from __future__ import annotations

import re
from pathlib import Path, PurePosixPath
from urllib.parse import quote, unquote

# The suffixes of a cell's views, compound ones first (a longest match is never needed, since the stem is known from the
# folder, but listing them so keeps `split_name` right for a flat file name, where it is not).
VIEW_SUFFIXES: tuple[str, ...] = (".netlist.yaml", ".intent.yaml", ".sch", ".sym", ".oas", ".sv", ".v")
# What a cell folder holds that a tree comparison (celldiff) also reads as a view of the cell.
ALL_SUFFIXES: tuple[str, ...] = (".netlist.yaml", ".intent.yaml", ".intent.json", ".sch", ".sym", ".oas", ".gds",
                                 ".sv", ".v", ".svh", ".vh")
SYMBOL = ".sym"
_SAFE = re.compile(r"[A-Za-z0-9_.+$-]+")


class FlatLayoutError(ValueError):
    """A project's or a dependency's library holds cell files at its top (the layout before cell folders)."""

    def __init__(self, lib_dir: Path | str, files: list[str], hint: str | None = None):
        self.lib_dir = Path(lib_dir)
        self.files = list(files)
        shown = ", ".join(self.files[:5]) + (f" and {len(self.files) - 5} more" if len(self.files) > 5 else "")
        super().__init__(
            f"{self.lib_dir}: {shown} {'is' if len(self.files) == 1 else 'are'} at the top of the library, where this "
            "Undine no longer reads cells: each cell is a folder, <cell>/<cell>.sch. "
            + (hint or "In a project's library, `python -m undine migrate PROJECT` moves them into their cell "
                       "folders and says what it moved (opening a project of format 3 does it too; at format 4 a file "
                       "that came to the top later, from a merge of an older branch or a copy, is moved only by that "
                       "command); an installed dependency in this layout was published before cell folders: update it "
                       "to a version published with them (`lib update`)."))


# ------------------------------------------------------------------ names


def encode(cell: str) -> str:
    """The folder name and file stem of `cell`: itself when it is made of [A-Za-z0-9_.+$-] and does not start with a
    dot, else %-quoted (a leading dot as %2E). The same rule as layoutstore.file_name, which uses this."""
    if not cell:
        raise ValueError("a cell name is empty")
    name = cell if _SAFE.fullmatch(cell) else quote(cell, safe="+$")
    if name.startswith("."):
        name = "%2E" + name[1:]
    return name


def decode(name: str) -> str:
    """The cell name of a folder name or file stem (`encode`'s inverse; a name it does not produce decodes too, check
    with `is_canonical`)."""
    return unquote(name)


def is_canonical(name: str) -> bool:
    """Whether `name` is what `encode` makes of the cell it decodes to: a cell folder's name must be, or the folder is
    not a cell (it would be a second spelling of one)."""
    try:
        return bool(name) and encode(decode(name)) == name
    except ValueError:
        return False


# ------------------------------------------------------------------ paths of one cell


def cell_dir(lib_path: Path, cell: str) -> Path:
    """The folder of `cell` in the library at `lib_path` (lib_path / encode(cell)); it may not exist yet."""
    return Path(lib_path) / encode(cell)


def cell_file(lib_path: Path, cell: str, suffix: str) -> Path:
    """The file of `cell`'s view with `suffix` (".sch", ".netlist.yaml", ...): lib_path/<cell>/<cell><suffix>."""
    e = encode(cell)
    return Path(lib_path) / e / (e + suffix)


def cell_rel(cell: str, suffix: str) -> str:
    """The same as a POSIX path relative to the library (a tree's key, a manifest's path): '<cell>/<cell><suffix>'."""
    e = encode(cell)
    return f"{e}/{e}{suffix}"


def ensure_dir(lib_path: Path, cell: str) -> Path:
    """cell_dir, made (with the library folder) when missing: what a writer of a new cell file calls first."""
    d = cell_dir(lib_path, cell)
    d.mkdir(parents=True, exist_ok=True)
    return d


def remove_dir_if_empty(lib_path: Path, cell: str) -> bool:
    """Removes `cell`'s folder when nothing is left in it (after its last view file was deleted); never removes a
    file. Returns whether it removed the folder."""
    d = cell_dir(lib_path, cell)
    try:
        d.rmdir()
        return True
    except OSError:                    # not empty, gone, or not a folder
        return False


# ------------------------------------------------------------------ reading a path


def split_name(name: str, suffixes=VIEW_SUFFIXES) -> tuple[str, str] | None:
    """(encoded stem, suffix) of a file name ending in one of `suffixes` (the first that matches, compound suffixes
    are listed first), None otherwise or when the stem would be empty. For a flat file name; inside a cell folder use
    `cell_of`, which knows the stem."""
    for s in suffixes:
        if name.endswith(s) and len(name) > len(s):
            return name[:-len(s)], s
    return None


def cell_of(relpath: str | PurePosixPath, suffixes=VIEW_SUFFIXES) -> tuple[str, str] | None:
    """(cell, suffix) of a path relative to a library's folder when it is a view file of a cell folder,
    '<encoded cell>/<encoded cell><suffix>' with `suffix` among `suffixes`; None for anything else: a file at the top
    (README.md, a flat cell file), a deeper file, another file in a cell folder, a folder name that is not canonical
    (`is_canonical`) or hidden. `relpath` is POSIX ('/'-separated); a Path's parts are read the same way."""
    parts = relpath.parts if isinstance(relpath, PurePosixPath) else str(relpath).split("/")
    if len(parts) != 2:
        return None
    folder, name = parts
    if not folder or folder.startswith(".") or not name.startswith(folder):
        return None
    suffix = name[len(folder):]
    if suffix not in suffixes or not is_canonical(folder):
        return None
    return decode(folder), suffix


def flat_cell_of(name: str, suffixes=VIEW_SUFFIXES) -> tuple[str, str] | None:
    """(cell, suffix) of a file name at the top of a library in the layout before cell folders ('inv.sch',
    'a%2Fb.oas'); None for a hidden file, a non-view file and layoutstore's format-1 'layout.oas'. For the migration
    and for reporting such files (flat_files, flat_of), never for reading a library."""
    if "/" in name or name.startswith(".") or name == "layout.oas":
        return None
    sp = split_name(name, suffixes)
    if sp is None or not is_canonical(sp[0]):
        return None
    return decode(sp[0]), sp[1]


# ------------------------------------------------------------------ enumerating


def flat_files(lib_path: Path, suffixes=VIEW_SUFFIXES) -> list[Path]:
    """The cell files at the top of the library's folder (flat_cell_of), sorted: none in a library in cell folders."""
    lib_path = Path(lib_path)
    if not lib_path.is_dir():
        return []
    return sorted(p for p in lib_path.iterdir() if flat_cell_of(p.name, suffixes) is not None and p.is_file())


def cells_in(lib_path: Path, suffixes=VIEW_SUFFIXES, *, strict: bool = True,
             hint: str | None = None) -> dict[str, dict[str, Path]]:
    """{cell: {suffix: file}} of the library at `lib_path`, sorted by cell: each canonical, non-hidden folder holding
    at least one '<folder>/<folder><suffix>' file with `suffix` in `suffixes` (an empty folder, or one holding other
    files only, is no cell). A missing folder has no cells. strict: FlatLayoutError when cell files are at the top of
    the library (`hint`: the error's advice in place of the default); strict=False ignores them."""
    lib_path = Path(lib_path)
    if not lib_path.is_dir():
        return {}
    if strict and (flat := flat_files(lib_path, suffixes)):
        raise FlatLayoutError(lib_path, [p.name for p in flat], hint)
    out: dict[str, dict[str, Path]] = {}
    for d in sorted(lib_path.iterdir()):
        name = d.name
        if name.startswith(".") or not is_canonical(name) or not d.is_dir():
            continue
        views = {}
        for s in suffixes:
            f = d / (name + s)
            if f.is_file():
                views[s] = f
        if views:
            out[decode(name)] = views
    return out


def cells_of(paths, suffixes=VIEW_SUFFIXES) -> dict[str, dict[str, str]]:
    """cells_in for a list of POSIX paths relative to a library (a git tree, a store tree's keys, a manifest
    selection): {cell: {suffix: path}}, sorted by cell. Paths that are not view files of a cell folder (cell_of) are
    left out; flat ones too (flat_of lists them)."""
    out: dict[str, dict[str, str]] = {}
    for p in paths:
        if (cs := cell_of(p, suffixes)) is not None:
            out.setdefault(cs[0], {})[cs[1]] = p
    return dict(sorted(out.items()))


def flat_of(paths, suffixes=VIEW_SUFFIXES) -> list[str]:
    """The paths of a list that are cell files at the top of a library (flat_cell_of), sorted: a tree in the layout
    before cell folders (an old package version) has some, and no cells for cells_of."""
    return sorted(p for p in paths if flat_cell_of(str(p), suffixes) is not None)


# ------------------------------------------------------------------ references in schematics


def sym_ref(lib: str, cell: str) -> str:
    """The reference a schematic places `lib`'s `cell` with: 'lib/cell/cell.sym' (resolves under the libraries'
    parent directory, Undine's symbol paths and XSCHEM_LIBRARY_PATH alike)."""
    e = encode(cell)
    return f"{lib}/{e}/{e}{SYMBOL}"


def parse_ref(ref: str, suffixes=(SYMBOL,)) -> tuple[str | None, str] | None:
    """(library, cell) of a cell-folder reference: '.../<lib>/<cell>/<cell>.sym' gives (lib, cell); a reference to a
    cell of the placing schematic's own library, '../<cell>/<cell>.sym' (from <lib>/<s>/<s>.sch), gives (None, cell).
    None for anything else: a flat or PDK reference ('sky130_fd_pr/nfet_01v8.sym', 'devices/ipin.sym', a bare
    'inv.sym'), a folder that is not the file's stem, and a two-part '<x>/<x>.sym' (or './<x>/<x>.sym'): from a
    schematic in its cell folder that is no cell (<lib>/<s>/<x>/<x>.sym), and under the libraries' parent it is the
    flat file of library x's cell x, the qualified reference of the layout before cell folders.
    Backslashes are not separators (Xschem references are POSIX). `suffixes`: the file suffixes accepted (.sym)."""
    if not ref:
        return None
    parts = [p for p in ref.split("/") if p not in ("", ".")]
    if len(parts) < 2:
        return None
    cs = cell_of(f"{parts[-2]}/{parts[-1]}", tuple(suffixes))
    if cs is None:
        return None
    if len(parts) == 2:
        return None
    lib = parts[-3]
    return (None if lib == ".." else lib), cs[0]


def ref_cell(ref: str) -> str:
    """The stem of a reference's file, which Xschem takes as the symbol's (and the subcircuit's) name: 'inv' of
    'lib/inv/inv.sym' and of a flat 'lib/inv.sym' alike."""
    return PurePosixPath(ref).stem if ref.endswith((".sym", ".sch")) else PurePosixPath(ref).name
