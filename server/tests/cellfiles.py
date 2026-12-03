"""Test helpers for the cell-folder layout (store/cellpath.py): a library keeps each cell's files in a folder of its
own, `<lib>/<cell>/<cell>.sch`. Fixtures that name a cell's file the short way ("inv.sym") go through these to put
it where it belongs ("inv/inv.sym"); any other name (README.md, rtl/core.v, undine-package.toml) stays as it is."""
from pathlib import Path

from undine.store import cellpath


def rel(name: str) -> str:
    """The path in a library of the file `name`: a cell's view (inv.sym) in its cell folder (inv/inv.sym), any other
    name as it is."""
    cs = cellpath.flat_cell_of(name, cellpath.ALL_SUFFIXES) if "/" not in name else None
    return cellpath.cell_rel(*cs) if cs is not None else name


def tree(files: dict) -> dict:
    """A {name: content} map with every cell view's name in the folder form (rel)."""
    return {rel(k): v for k, v in files.items()}


def at(lib_dir: Path, name: str) -> Path:
    """The file `name` of library directory `lib_dir` in the folder form (rel), its folder made."""
    p = Path(lib_dir) / rel(name)
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def write(lib_dir: Path, files: dict) -> None:
    """Writes {name: str | bytes} into `lib_dir` in the folder form."""
    for name, text in files.items():
        p = at(lib_dir, name)
        p.write_bytes(text) if isinstance(text, bytes) else p.write_text(text)


def sym(lib: str, cell: str) -> str:
    """The reference a schematic places a project's or a dependency's cell by: `lib/cell/cell.sym`."""
    return cellpath.sym_ref(lib, cell)
