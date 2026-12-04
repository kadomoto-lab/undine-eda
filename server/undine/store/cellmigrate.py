"""Project format 3 -> 4: every cell of a project library into its own folder (store/cellpath.py).

    libs/<lib>/inv.sch inv.sym inv.oas inv.netlist.yaml       ->   libs/<lib>/inv/inv.sch inv/inv.sym ...
    C {inv.sym} / C {./inv.sym} / C {mylib/inv.sym}           ->   C {mylib/inv/inv.sym}

Project._migrate runs it after the 1 -> 2 and 2 -> 3 steps (which read the flat files) when a project is opened, and
`python -m undine migrate PROJECT` runs it explicitly, printing what it did. Per library of the project's own (a
"path" library of project.json; installed dependencies and PDK libraries are never touched):

1. refuses while a changeset of the project is open (MigrationRefused): its branch and baseline are flat, and the apply
   would see every cell deleted and added; apply or discard them first. A refused open leaves the project at format 3.
2. plans every move first and refuses (MigrationRefused, nothing moved) when a cell folder already holds a different
   file of the same name;
3. moves each top-level cell file (cellpath.flat_cell_of: .sch .sym .oas .netlist.yaml .intent.yaml .sv .v, testbenches
   and layout-only cells too) into <cell>/, with `git mv` when the file is tracked by a git repository holding the
   project (so the commit shows renames), a plain rename otherwise. README.md, LICENSE, undine-package.toml,
   layout.oas.pre-split and every other file stay at the library's root;
4. rewrites the `C {...}` references of every .sch and .sym of the project's libraries that resolved (with the old
   search order: the file's library first, then the symbol paths with each library's own folder on them) to a cell of
   a project library or an installed dependency: to `<lib>/<cell>/<cell>.sym`. PDK and Xschem device references, and
   references that resolve to nothing, are left as they are (the latter reported);
5. rewrites the `symbol` fields of every .netlist.yaml the same way (netlist.dump, so the file stays in its own form);
6. appends a barrier record to history/<lib>.jsonl ({"op": "merge", "actor": "undine", "args": {"migration":
   "cell-folders"}}): undo, redo and a layout journal's replay never cross it, so no pre-migration text or instance
   with an old reference is replayed onto the moved files.

Every step is idempotent: a migration stopped half way (a crash, a full disk) is finished by the next run (the next
open), which moves what is left, rewrites what still has the old form and appends no second barrier; each rewritten
file is replaced whole (a temporary file renamed over it), never left truncated. project.json's format becomes 4 only
at the end (Project._migrate). References are read as the flat layout wrote them: `amp/amp.sym` is library amp's cell
amp there, though it looks like a cell folder's. The report warns when a rewritten `<lib>/...` cannot resolve where
it goes: a library whose folder is not named as the library, one published under another package name.

At format 4, `python -m undine migrate PROJECT` folds in cell files that came to the top of a library since (a merge
of a branch made before the migration, an older Undine's commit, a copied file): migrate(fold=True) moves them and
rewrites their references only, with or without open changesets (those are in cell folders already).

An installed dependency still in the flat layout is not converted: it is re-installed from a version published with
cell folders (`lib update`); until then its cells do not resolve, and reading it says so (cellpath.FlatLayoutError).
A running server's open editors hold the old paths: migrate with the server stopped, or drop its caches after (api).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from undine.store import cellpath

BARRIER = {"op": "merge", "actor": "undine", "cell": None, "view": None, "effects": [],
           "args": {"migration": "cell-folders"},
           "reason": "project format 4: the cells moved into cell folders; nothing before this is undone or redone"}
_C_LINE = re.compile(r"^(C \{)([^}\n]*)(\})", re.M)


class MigrationRefused(ValueError):
    """The migration cannot run now (open changesets, a conflicting file); nothing was moved."""


@dataclass
class Report:
    project: str
    moved: dict = field(default_factory=dict)        # {lib: {cell: [file names moved]}}
    refs: dict = field(default_factory=dict)         # {lib: {relative file: number of references rewritten}}
    netlists: dict = field(default_factory=dict)     # {lib: [relative .netlist.yaml files rewritten]}
    left: dict = field(default_factory=dict)         # {lib: [files left at the library's root]}
    unresolved: dict = field(default_factory=dict)   # {lib: {relative file: [references that resolve to nothing]}}
    barriers: list = field(default_factory=list)     # libs whose history got the barrier record now
    git: bool = False                                # whether tracked files were moved with git mv
    warnings: list = field(default_factory=list)     # what the rewritten references need that the project lacks

    def changed(self) -> bool:
        return bool(self.moved or self.refs or self.netlists or self.barriers)

    def as_dict(self) -> dict:
        return {"project": self.project, "moved": self.moved, "refs": self.refs, "netlists": self.netlists,
                "left": self.left, "unresolved": self.unresolved, "barriers": self.barriers, "git": self.git,
                "warnings": self.warnings}

    def lines(self) -> list[str]:
        """What a person reads: per library the cells moved, the files rewritten, what was left alone."""
        out = []
        for lib in sorted(set(self.moved) | set(self.refs) | set(self.netlists) | set(self.left) | set(self.unresolved)):
            m = self.moved.get(lib, {})
            if m:
                out.append(f"{lib}: {len(m)} cell(s) moved into cell folders ({sum(map(len, m.values()))} files"
                           + (", git mv" if self.git else "") + ")")
            if self.refs.get(lib):
                out.append(f"{lib}: {sum(self.refs[lib].values())} reference(s) rewritten in "
                           f"{len(self.refs[lib])} file(s)")
            if self.netlists.get(lib):
                out.append(f"{lib}: {len(self.netlists[lib])} netlist view(s) rewritten")
            if self.left.get(lib):
                out.append(f"{lib}: left at the library's root: {', '.join(self.left[lib])}")
            for f, refs in sorted(self.unresolved.get(lib, {}).items()):
                out.append(f"{lib}: {f}: {', '.join(refs)} resolve(s) to nothing here; left as written")
        if self.barriers:
            out.append(f"history: undo stops at the migration in {', '.join(self.barriers)}")
        out += [f"warning: {w}" for w in self.warnings]
        return out or [f"{self.project}: already in cell folders, nothing to do"]


# ------------------------------------------------------------------ preconditions


def open_changesets(project_dir: Path) -> list[str]:
    """The ids of the project's open changesets (<project>/changesets/<id>.json with status "open")."""
    d = Path(project_dir) / "changesets"
    out = []
    if not d.is_dir():
        return out
    for rec in sorted(d.glob("cs-*.json")):
        try:
            if json.loads(rec.read_text()).get("status") == "open":
                out.append(rec.stem)
        except (OSError, ValueError, AttributeError):
            continue
    return out


def refuse_if_open(prj) -> None:
    ids = open_changesets(prj.path)
    if ids:
        raise MigrationRefused(
            f"project {prj.name}: cannot move its cells into cell folders (project format 4) while changesets are "
            f"open ({', '.join(ids)}): their branches hold the flat layout, so applying one would delete and re-add "
            "every cell. Apply or discard them first, then open the project again (or run `python -m undine migrate "
            f"{prj.name}`)")


def in_changeset_copy(path: Path) -> bool:
    """Whether `path` is a changeset's working copy or baseline (<root>/.changesets/...): never migrated."""
    return ".changesets" in Path(path).parts


# ------------------------------------------------------------------ the libraries


@dataclass
class _Lib:
    name: str
    path: Path
    own: bool                         # a project library (migrated), else an installed dependency (read only)
    cells: set = field(default_factory=set)     # the cells with a symbol, flat or in a folder


def _symbol_cells(d: Path) -> set[str]:
    out = set()
    if not d.is_dir():
        return out
    for f in d.iterdir():
        if (cs := cellpath.flat_cell_of(f.name, (cellpath.SYMBOL,))) is not None and f.is_file():
            out.add(cs[0])
    out |= {c for c, v in cellpath.cells_in(d, (cellpath.SYMBOL,), strict=False).items()}
    return out


def _libs(prj) -> dict[str, _Lib]:
    out = {}
    for name, lib in prj.libraries().items():
        if lib.origin == "pdk":
            continue
        own = lib.origin == "project" and not lib.readonly
        out[name] = _Lib(name, lib.path, own, _symbol_cells(lib.path))
    return out


def _legacy_paths(prj) -> list[Path]:
    """The symbol search path as the flat layout had it (project.symbol_paths before format 4): each library's parent,
    .undine/deps, each library's own folder (bare `cell.sym`), the PDK's Xschem folder, project.json's symbol paths,
    Xschem's library and devices."""
    from undine import tools
    libs = prj.libraries()
    paths = [lib.path.parent for lib in libs.values()]
    root = prj._deps_root()
    if root is not None:
        paths.append(root)
    paths += [lib.path for lib in libs.values()]
    pdk = prj.pdk
    if pdk and pdk.xschem_dir:
        paths.append(pdk.xschem_dir)
    paths += [Path(p).expanduser() for p in prj.meta.get("symbol_paths", [])]
    xl = tools.xschem_library()
    if xl:
        paths += [xl, xl / "devices"]
    return list(dict.fromkeys(paths))


class Rewriter:
    """Maps one reference, as a file of library `base` wrote it in the flat layout, to its cell-folder form."""

    def __init__(self, libs: dict[str, _Lib], search: list[Path]):
        self.libs = libs
        self.by_dir = {os.path.normpath(lib.path): lib for lib in libs.values()}
        self.search = search
        self.used: set[str] = set()           # the libraries a rewritten reference names

    def _hit(self, cand: str) -> tuple[str, str] | None | bool:
        """(lib, cell) when `cand` is a symbol of a project or dependency library; True when it is another existing
        file (the search stops there); None when nothing is there."""
        cand = os.path.normpath(cand)
        folder = os.path.dirname(cand)
        if os.path.dirname(folder) in self.by_dir and \
                cellpath.cell_of(f"{os.path.basename(folder)}/{os.path.basename(cand)}") is not None:
            return None        # a cell folder's file: not there in the flat layout the reference was written for
        lib = self.by_dir.get(folder)
        if lib is not None:
            cs = cellpath.flat_cell_of(os.path.basename(cand), (cellpath.SYMBOL,))
            if cs is not None and cs[0] in lib.cells:
                return lib.name, cs[0]
        return True if os.path.isfile(cand) else None

    def new_ref(self, ref: str, base: Path) -> str | None:
        """The cell-folder reference for `ref` (None: leave it as written, it is not a project's or a dependency's
        flat cell reference, or it is one already: `<lib>/<cell>/<cell>.sym` of a library of the project's); raises
        LookupError when it resolves to nothing at all. A reference that reads as a cell folder's but names no library
        of the project's (`amp/amp.sym`, `../amp/amp.sym`: in the flat layout library amp's cell amp) is resolved as
        the flat layout did."""
        if not ref:
            return None
        r = cellpath.parse_ref(ref)
        if r is not None and r[0] is not None and r[0] in self.libs:
            return None
        try:
            new = self._flat_ref(ref, base)
        except LookupError:
            if r is not None and r[0] is not None:
                return None                    # '<x>/<cell>/<cell>.sym' of a directory on the symbol path: not ours
            raise
        if new is not None:
            self.used.add(cellpath.parse_ref(new)[0])
        return new

    def _flat_ref(self, ref: str, base: Path) -> str | None:
        name = ref if ref.endswith(cellpath.SYMBOL) else ref + cellpath.SYMBOL if "." not in ref.rsplit("/", 1)[-1] \
            else None
        if name is None:                       # a .sch placed as a symbol, another suffix: not ours to rewrite
            return None
        cands = []
        if os.path.isabs(name):
            cands.append(name)
        else:
            cands.append(os.path.join(base, name))
            cands += [os.path.join(p, name) for p in self.search]
        for c in cands:
            hit = self._hit(c)
            if hit is True:
                return None
            if hit:
                return cellpath.sym_ref(*hit)
        parts = name.split("/")
        if len(parts) == 2 and parts[0] in self.libs and (cs := cellpath.flat_cell_of(parts[1], (cellpath.SYMBOL,))):
            return cellpath.sym_ref(parts[0], cs[0])     # a library of the project's not installed here (a dependency)
        raise LookupError(ref)

    def rewrite_text(self, text: str, base: Path) -> tuple[str, int, list[str]]:
        """(new text, references rewritten, references resolving to nothing) of a .sch or .sym file's text."""
        n = 0
        missing: list[str] = []

        def sub(m: re.Match) -> str:
            nonlocal n
            try:
                new = self.new_ref(m.group(2), base)
            except LookupError:
                missing.append(m.group(2))
                return m.group(0)
            if new is None or new == m.group(2):
                return m.group(0)
            n += 1
            return m.group(1) + new + m.group(3)
        return _C_LINE.sub(sub, text), n, sorted(set(missing))

    def rewrite_netlist(self, model: dict, base: Path) -> int:
        """Rewrites the `symbol` fields of a netlist model in place; returns how many changed."""
        n = 0
        items = list((model.get("instances") or {}).values()) + list(model.get("code") or [])
        for it in items:
            if not isinstance(it, dict) or not isinstance(it.get("symbol"), str):
                continue
            try:
                new = self.new_ref(it["symbol"], base)
            except LookupError:
                continue
            if new is not None and new != it["symbol"]:
                it["symbol"] = new
                n += 1
        return n


# ------------------------------------------------------------------ moving


def _git_top(d: Path) -> Path | None:
    try:
        out = subprocess.run(["git", "-C", str(d), "rev-parse", "--show-toplevel"], capture_output=True, text=True,
                             timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    return Path(out.stdout.strip()) if out.returncode == 0 and out.stdout.strip() else None


def _tracked(top: Path, d: Path) -> set[Path]:
    try:
        out = subprocess.run(["git", "-C", str(top), "ls-files", "-z", "--full-name", "--", str(d)],
                             capture_output=True, timeout=300)
    except (OSError, subprocess.SubprocessError):
        return set()
    if out.returncode != 0:
        return set()
    top = top.resolve()
    return {(top / p.decode("utf-8", "surrogateescape")) for p in out.stdout.split(b"\0") if p}


def _plan(d: Path) -> tuple[dict[str, list[tuple[Path, Path]]], list[str], list[str]]:
    """({cell: [(file, destination)]}, conflicts, files left at the root) of one library folder."""
    plan: dict[str, list[tuple[Path, Path]]] = {}
    conflicts, left = [], []
    if not d.is_dir():
        return plan, conflicts, left
    for f in sorted(d.iterdir()):
        if not f.is_file() or f.name.startswith("."):
            continue
        cs = cellpath.flat_cell_of(f.name)
        if cs is None:
            left.append(f.name)
            continue
        dest = cellpath.cell_file(d, *cs)
        if dest.parent.exists() and not dest.parent.is_dir():
            conflicts.append(f"{f} (and {dest.parent.name} at the library's root is a file, where its cell folder "
                             "goes)")
            continue
        if dest.exists():
            if dest.is_file() and dest.read_bytes() == f.read_bytes():
                plan.setdefault(cs[0], []).append((f, dest))       # moved before and copied back: one copy is enough
                continue
            conflicts.append(f"{f} (and {dest.relative_to(d)} is there, different)")
            continue
        plan.setdefault(cs[0], []).append((f, dest))
    return plan, conflicts, left


def _move(plan: dict[str, list[tuple[Path, Path]]], top: Path | None, tracked: set[Path]) -> tuple[dict, bool]:
    moved: dict[str, list[str]] = {}
    used_git = False
    for cell, pairs in plan.items():
        dest_dir = pairs[0][1].parent
        dest_dir.mkdir(exist_ok=True)
        git_srcs = [s for s, t in pairs if top is not None and s.resolve() in tracked and not t.exists()]
        if git_srcs:
            r = subprocess.run(["git", "-C", str(top), "mv", "--", *map(str, git_srcs), str(dest_dir)],
                               capture_output=True, text=True, timeout=300)
            if r.returncode == 0:
                used_git = True
            else:                                 # git refused (a conflict in the index): a plain move does as well
                print(f"undine: git mv into {dest_dir} failed ({r.stderr.strip()}): moving without git",
                      file=sys.stderr)
        for s, t in pairs:
            if not s.exists():
                continue                          # git moved it
            if t.exists():                        # the same bytes (_plan): the folder's copy stays
                s.unlink()
            else:
                os.replace(s, t)
        moved[cell] = [s.name for s, _ in pairs]
    return moved, used_git


# ------------------------------------------------------------------ the migration


def _barrier(prj, lib: str) -> bool:
    """Appends the barrier record to history/<lib>.jsonl unless its last record is one; whether it appended."""
    from undine.store import oplog
    p = prj.path / "history" / f"{lib}.jsonl"
    if not p.is_file():
        return False                              # no history: nothing to replay
    for line in oplog.tail_lines(p):
        try:
            last = json.loads(line)
        except ValueError:
            continue
        if isinstance(last, dict) and last.get("op") == "merge" and \
                (last.get("args") or {}).get("migration") == BARRIER["args"]["migration"]:
            return False
        break
    oplog.OpLog(p).append(json.loads(json.dumps(BARRIER)))
    return True


def _write(f: Path, text: str) -> None:
    """Replaces `f`'s text all at once (a temporary file beside it, renamed over it): a crash or a full disk leaves the
    old text or the new one, never a truncated file (which a resumed run would find nothing to rewrite in)."""
    tmp = f.with_name(f".{f.name}.undine-migrate")
    try:
        with open(tmp, "w", errors="surrogateescape") as out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        try:
            os.chmod(tmp, f.stat().st_mode & 0o7777)
        except OSError:
            pass
        os.replace(tmp, f)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _package_name(lib: _Lib) -> str | None:
    """The [package] name of the library's undine-package.toml, None without one (or one that does not read)."""
    from undine.store import manifest as mf
    try:
        m = mf.from_dir(lib.path, f"{lib.name}/{mf.MANIFEST}")
    except Exception:
        return None
    return m.name if m is not None else None


def _warnings(prj, own: dict[str, _Lib], used: set[str]) -> list[str]:
    """What the rewritten references need that the project does not give them: a library whose folder is not named
    as the library (`<lib>/...` resolves under the libraries' parent by folder name), a library published under
    another package name (a consumer installs it under that name, where `<lib>/...` does not resolve)."""
    out = []
    for n in sorted(used):
        lib = own.get(n) or None
        if lib is None:
            continue
        if lib.path.name != n:
            out.append(f"library {n} is the folder {lib.path} (project.json): references to its cells are now "
                       f"{n}/<cell>/<cell>.sym, which resolve only from a folder named {n}: rename the folder to {n} "
                       "and its path in project.json")
        pkg = _package_name(lib)
        if pkg is not None and pkg != n:
            out.append(f"library {n} is published as package {pkg} (undine-package.toml): its schematics now place "
                       f"its own cells as {n}/<cell>/<cell>.sym, which a project installing {pkg} does not resolve: "
                       f"name the package {n} in its [package] name (pkg check refuses the version until then)")
    return out


def migrate(prj, fold: bool = False) -> Report:
    """Moves the project's own libraries into cell folders and rewrites their references (module docstring). Does not
    touch project.json (Project._migrate sets the format). MigrationRefused when a changeset is open or a move would
    overwrite a different file; nothing is moved then.

    fold (a project at format 4 already, `python -m undine migrate`): moves the cell files found at the top of its
    libraries since (a merge of a branch made before the migration, a pull of an older Undine's commit, a copied file)
    into their folders, rewriting the references of those files only; the project's changesets are in cell folders
    already, so an open one does not refuse it, and the barrier goes only into the libraries whose files moved."""
    from undine.schematics import netlist
    if not fold:
        refuse_if_open(prj)
    rep = Report(prj.name)
    libs = _libs(prj)
    own = {n: lib for n, lib in libs.items() if lib.own}
    plans = {}
    conflicts = []
    for n, lib in own.items():
        plans[n], c, left = _plan(lib.path)
        conflicts += c
        if left and not fold:
            rep.left[n] = left
    if conflicts:
        raise MigrationRefused(f"project {prj.name}: cannot move these files into their cell folders: "
                               + "; ".join(conflicts) + ". Keep one of each pair (rename or move a file that is in "
                               "the way), then open the project again")
    rw = Rewriter(libs, _legacy_paths(prj))
    top = _git_top(prj.path)
    for n, lib in own.items():
        if not plans[n]:
            continue
        tracked = _tracked(top, lib.path) if top is not None else set()
        moved, used = _move(plans[n], top, tracked)
        rep.git |= used
        if moved:
            rep.moved[n] = moved
    for n, lib in own.items():
        cells = cellpath.cells_in(lib.path, strict=False)
        if fold:
            cells = {c: v for c, v in cells.items() if c in rep.moved.get(n, {})}
        for cell, views in cells.items():
            for suf in (".sch", ".sym"):
                f = views.get(suf)
                if f is None:
                    continue
                text = f.read_text(errors="surrogateescape")
                new, count, missing = rw.rewrite_text(text, lib.path)
                rel = f.relative_to(lib.path).as_posix()
                if missing:
                    rep.unresolved.setdefault(n, {})[rel] = missing
                if count:
                    _write(f, new)
                    rep.refs.setdefault(n, {})[rel] = count
            f = views.get(netlist.SUFFIX)
            if f is not None:
                try:
                    model = netlist.load(f)
                except Exception as e:            # a broken netlist view: the schematic regenerates it
                    print(f"undine: {f}: cannot read ({e}); left as it is", file=sys.stderr)
                    continue
                if model is not None and rw.rewrite_netlist(model, lib.path):
                    _write(f, netlist.dump(model))
                    rep.netlists.setdefault(n, []).append(f.relative_to(lib.path).as_posix())
    for n in own:
        if (not fold or n in rep.moved) and _barrier(prj, n):
            rep.barriers.append(n)
    rep.warnings = _warnings(prj, own, rw.used)
    return rep
