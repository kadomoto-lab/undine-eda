"""Projects and libraries on the server.

    <root>/<project>/project.json   name, format, pinned PDK, libraries, symbol paths
    <root>/<project>/libs/<lib>/    one library
        <cell>/                     one folder per cell (cellpath.py), holding its views:
          <cell>.sch / <cell>.sym   schematic / symbol (Xschem format; Xschem resolves C {<lib>/<cell>/<cell>.sym}
                                    with XSCHEM_LIBRARY_PATH at the libraries' parent)
          <cell>.oas                layout (layoutstore.py)
          <cell>.netlist.yaml, <cell>.intent.yaml, <cell>.sv / .v
        README.md, LICENSE          the library's own files, at its root

`format` in project.json is the version of this layout. Opening a project of an older format converts it:
    1 -> 2   layout.oas (all cells of a library) -> one <cell>.oas per cell
    2 -> 3   every schematic gets its netlist view, <cell>.netlist.yaml (netlist.py)
    3 -> 4   each cell's files move into its folder, references become <lib>/<cell>/<cell>.sym (cellmigrate.py);
             refused (the project stays at 3) while a changeset is open
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import klayout.db as kdb

from undine.store import cellpath, deps
from undine.store import manifest as mf
from undine.layouts import layoutstore
from undine.pdks import compat, pcell, pin
from undine import tools
from undine.pdks.pdk import Pdk, family_of

FORMAT = 4
# \Z, not $: $ also matches before a final newline, and "p\n" would pass .match() (web/src/dialog.tsx: JS $ is \Z)
NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.+-]*\Z")
# cells generated for schematic devices: pcell.cell_name() (type, parameters, a 6-digit hash), then the wrapper's
# suffixes (sdl.DEVICE_CELL): "_par" when its fingers are strapped, "_tie" its butted tap, "_left" mirrored
DEVICE_CELL = re.compile(r"^[A-Za-z0-9_]+_[0-9a-f]{6}(_par)?(_tie)?(_left)?$")


def check_name(name: str) -> str:
    if not NAME_RE.match(name or ""):
        raise ValueError(f"invalid name: {name!r}")
    return name


def name_mismatch(path: Path, name) -> dict | None:
    """The project in directory `path` whose project.json names it `name`, when that is not its folder's name: a copy
    or a clone of a project under another folder keeps the original's "name". Undine finds a project by its folder
    (ProjectStore.get, the URLs), while its name is what the command lines it prints, the records and the listing
    use: {"folder", "name", "fix" (the command that sets the name to the folder's), "message"}; None when they agree,
    and for a changeset's working copy or baseline (<root>/.changesets/...: its folder is never the project's)."""
    folder = Path(path).name
    if name == folder or ".changesets" in Path(path).parts:
        return None
    fix = f"undine fix-name {folder}"
    root = Path(path).parent
    try:
        from undine.__main__ import DEFAULT_ROOT        # the command line's (it imports the store)
        if os.path.abspath(root) != os.path.abspath(DEFAULT_ROOT.expanduser()):
            fix = f"undine --root {shlex.quote(str(root))} fix-name {shlex.quote(folder)}"
    except Exception:                                   # no command line here: the plain form
        pass
    return {"folder": folder, "name": name, "fix": fix,
            "message": f"project {folder}: project.json names it {name!r}, not {folder!r} (its folder, which Undine "
                       f"finds it by; a copy or a clone keeps the original's name): run `{fix}` to set the name to "
                       f"the folder's, or rename the folder to {name}"}


_COMPONENT_BASE = os.sep + "_"


def plain_component(name, pattern: re.Pattern = NAME_RE) -> str | None:
    """`name` when `pattern` matches all of it and it is one plain path component (no separator, not . or ..), else
    None: a project, library or changeset id (CID) taken from a request before it names a directory or a file. The
    component is checked as a path normalised under a fixed base and tested for that base's prefix, and the checked
    value is the one returned, so a static analysis (CodeQL's py/path-injection) sees it confined, too."""
    if not isinstance(name, str) or not pattern.fullmatch(name):
        return None
    p = os.path.normpath(os.path.join(_COMPONENT_BASE, name))
    if not p.startswith(_COMPONENT_BASE + os.sep):
        return None
    out = p[len(_COMPONENT_BASE) + 1:]
    return out if out == name and os.sep not in out else None


@dataclass
class Library:
    name: str
    path: Path
    readonly: bool = False
    origin: str = "project"  # project | dep (a pinned dependency, deps.py) | pdk
    version: str | None = None  # a dependency's rev @ commit, or 'analog_ip 1.2.0 (v1.2.0 @ 2299146)'
    layout_file: str | None = None  # one file with all cells (a PDK's GDS); None: a file per cell (layoutstore)
    package: str | None = None  # a dependency's [package] name, from its install marker
    direct: bool = True         # False: installed only because a package needs it (not in project.json)
    via: tuple = ()             # for those, the packages that need it
    exports: tuple | None = None  # a package's public cells ([exports]); None: every cell is public
    _layout_cells: tuple[tuple, list[str], list[str]] | None = field(default=None, repr=False)

    def __post_init__(self):
        if self.readonly:                      # a PDK's or a dependency's files are never written, even if the disk allows it
            from undine.schematics import netlist

            netlist.protect(self.path)

    def _hint(self) -> str | None:
        """What FlatLayoutError advises for this library."""
        if self.origin == "dep":
            return (f"Dependency {self.name} was published before cell folders: update it to a version published "
                    f"with them (`lib update`).")
        return None

    def cell_dir(self, cell: str) -> Path:
        """The folder of `cell` (cellpath.cell_dir); a PDK library has none: its own folder."""
        return self.path if self.origin == "pdk" else cellpath.cell_dir(self.path, cell)

    def cell_path(self, cell: str, suffix: str) -> Path:
        """The file of `cell`'s view with `suffix` (".sch", ".sym", ".oas", ".netlist.yaml", ...):
        <lib>/<cell>/<cell><suffix> (cellpath.cell_file); in a PDK library the flat <lib>/<cell><suffix>."""
        if self.origin == "pdk":
            return self.path / f"{cellpath.encode(cell)}{suffix}"
        return cellpath.cell_file(self.path, cell, suffix)

    def cell_files(self, suffixes=cellpath.VIEW_SUFFIXES) -> dict[str, dict[str, Path]]:
        """{cell: {suffix: file}} of the library's views (cellpath.cells_in; a PDK library's flat files).
        cellpath.FlatLayoutError when a project's or a dependency's library has cell files at its top."""
        if self.origin == "pdk":
            out: dict[str, dict[str, Path]] = {}
            if self.path.is_dir() and not self.layout_file:
                for f in sorted(self.path.iterdir()):
                    if (cs := cellpath.flat_cell_of(f.name, suffixes)) is not None and f.is_file():
                        out.setdefault(cs[0], {})[cs[1]] = f
            return out
        return cellpath.cells_in(self.path, suffixes, hint=self._hint())

    def layout_files(self) -> list[Path]:
        if self.layout_file:
            p = self.path / self.layout_file
            return [p] if p.is_file() else []
        if self.origin == "pdk":
            return [v[layoutstore.SUFFIX] for v in self.cell_files((layoutstore.SUFFIX,)).values()]
        try:
            return layoutstore.cell_files(self.path)
        except cellpath.FlatLayoutError as e:
            raise cellpath.FlatLayoutError(self.path, e.files, self._hint()) from None

    def has_layout(self) -> bool:
        return bool(self.layout_files())

    def read_layout(self, layout: kdb.Layout) -> None:
        for f in self.layout_files():
            layout.read(str(f))

    def layout_cells(self) -> tuple[list[str], list[str]]:
        """(all cells, top cells) of the layout, cached by the files' modification times."""
        files = self.layout_files()
        key = tuple((f.parent.name, f.name, f.stat().st_mtime_ns) for f in files)
        if self._layout_cells is None or self._layout_cells[0] != key:
            ly = kdb.Layout()
            self.read_layout(ly)
            cells = sorted(c.name for c in ly.each_cell() if not c.is_ghost_cell())
            tops = sorted(c.name for c in ly.top_cells() if not c.is_ghost_cell())
            self._layout_cells = (key, cells, tops)
        return self._layout_cells[1], self._layout_cells[2]

    def cells(self, layout: tuple[list[str], list[str]] | None = None) -> list[dict]:
        """The library's cells with their views. `layout`: (all cells, top cells) of its layout as the server holds it
        (a deletion or a new cell not saved yet), in place of its cell files' (layout_cells). A project's or a
        dependency's cells are its cell folders (cellpath.cells_in: FlatLayoutError for cell files at its top), a PDK
        library's are its flat files."""
        views: dict[str, set[str]] = {}
        kinds = {".sch": "schematic", ".sym": "symbol", ".sv": "rtl", ".v": "rtl"}
        for c, files in self.cell_files(tuple(kinds)).items():
            views[c] = {kinds[s] for s in files}
        all_cells, tops = layout if layout is not None else self.layout_cells()
        for c in all_cells:
            views.setdefault(c, set()).add("layout")
        order = {"schematic": 0, "symbol": 1, "rtl": 2, "layout": 3}
        return [
            {"name": c, "views": sorted(v, key=order.get), "top": c in tops,
             "device": v == {"layout"} and bool(DEVICE_CELL.match(c)),         # placed or left over, never a design cell
             **({"internal": True} if self.internal(c) else {})}
            for c, v in sorted(views.items(), key=lambda kv: (kv[0] not in tops, kv[0].lower()))
        ]

    def internal(self, cell: str) -> bool:
        """Whether a dependency's cell is outside its package's [exports]: hidden from the picker, still resolvable,
        netlisted and placeable (Decisions: [exports] in phase 2)."""
        return self.origin == "dep" and self.exports is not None and cell not in self.exports

    def public(self) -> dict:
        return {"name": self.name, "readonly": self.readonly, "origin": self.origin,
                "has_layout": self.has_layout(), "readme": (self.path / "README.md").is_file(),
                **({"version": self.version} if self.version else {}),
                "package": self.package, "direct": self.direct, "via": list(self.via)}


# Install markers, and the [exports] of their manifests, by marker path: libraries() runs on almost every request, and
# a reinstall writes a new marker, so (inode, mtime_ns, size) tells a changed one apart. {path: (key, marker, exports)}
_MARKERS: dict[Path, tuple[tuple, dict | None, tuple | None]] = {}
_MARKERS_LOCK = threading.Lock()


def _installed(d: Path, name: str) -> tuple[dict | None, tuple | None]:
    """(the install marker of dependency directory d, or None; its package's [exports], or None when it has none,
    is not a package, or its manifest cannot be read: status reports that). Cached by the marker's inode, mtime and
    size."""
    p = d / deps.MARKER
    try:
        st = os.stat(p)
    except OSError:
        return None, None
    key = (st.st_ino, st.st_mtime_ns, st.st_size)          # the inode too: a reinstall writes a new file
    with _MARKERS_LOCK:
        hit = _MARKERS.get(p)
    if hit is not None and hit[0] == key:
        return hit[1], hit[2]
    try:
        marker = json.loads(p.read_text())
    except (OSError, ValueError):
        marker = None
    if not isinstance(marker, dict):
        marker = None
    exports = None
    if marker and marker.get("package"):          # a plain or phase 1 dependency: every cell public, as before
        try:
            m = mf.from_dir(d, name)
            exports = m.exports if m is not None else None
        except (ValueError, OSError):            # manifest.ManifestError among them
            exports = None
    with _MARKERS_LOCK:
        _MARKERS[p] = (key, marker, exports)
    return marker, exports


def _label(marker: dict) -> str | None:
    """'analog_ip 1.2.0' when the marker names a package."""
    package = marker.get("package")
    if not isinstance(package, str) or not package:
        return None
    version = marker.get("version")
    return f"{package} {version}" if isinstance(version, str) and version else package


_MIGRATE = threading.Lock()


class PdkMove(tuple):
    """What set_pdk returns: (old id, new id), as it always has, and .created, whether it made undine.lock."""
    created: bool

    def __new__(cls, old: str | None, new: str, created: bool = False):
        t = super().__new__(cls, (old, new))
        t.created = created
        return t


def pick_pdk(pdks: dict[str, Pdk], spec: str, pinned: str | None = None) -> Pdk | None:
    """A PDK by id ("sky130A@8afc8346a57f") or by name ("sky130A"); for a name, the version undine.lock pins comes
    first (`pinned`, a full commit: the pin does not move when another version becomes preferred), then a version
    whose PCells Undine runs, of those a version Undine is tested with (the built-in profile's [[pdk]] tested =
    true), then the order of discovery."""
    from undine.pdks import profiledata
    # a copy: the server's rescan adds and removes PDKs while requests read the dict
    match = [x for x in list(pdks.values()) if x.id == spec or x.name == spec]
    pin = (pinned or "").lower()
    match.sort(key=lambda x: (x.id != spec, not (pin and x.version and pin.startswith(str(x.version).lower())),
                              pcell.macros_dir(x) is None,
                              not x.version or x.version not in profiledata.tested_commits(x.family)))
    return match[0] if match else None


class Project:
    # False on a changeset's working copy and baseline (changeset.py): their trees are a branch's and never migrate
    MIGRATES = True

    def __init__(self, path: Path, pdks: dict[str, Pdk], migrate: bool = True):
        """`migrate`: convert an older format when opening (the default); False opens it as it is (the explicit
        `migrate` command calls migrate() then). A project whose format 3 -> 4 step is refused (an open changeset)
        opens at format 3 with `migration_refused` saying why."""
        self.path = path
        self.pdks = pdks
        self.migration_refused: str | None = None
        self.migration: dict | None = None        # what the format 4 step did when this open ran it (cellmigrate)
        self.meta = json.loads((path / "project.json").read_text())
        if migrate and self.meta.get("format", 1) < FORMAT:
            self._migrate()

    def migrate(self):
        """Converts the project to the current format now, raising when the format 3 -> 4 step cannot run
        (cellmigrate.MigrationRefused: an open changeset, a conflicting file). Returns the cellmigrate.Report of that
        step. A project at format 4 already gets its stray cell files folded in (cellmigrate.migrate fold: cell files
        at the top of a library since, from a merge of an older branch, an older Undine's commit, a copy); an empty
        report when there are none."""
        from undine.store import cellmigrate
        if self.meta.get("format", 1) >= FORMAT:
            if not self.MIGRATES or cellmigrate.in_changeset_copy(self.path):
                return cellmigrate.Report(self.name)
            with _MIGRATE:
                rep = cellmigrate.migrate(self, fold=True)
            if rep.changed():
                self.migration = rep.as_dict()
            return rep
        rep = self._migrate(strict=True)
        return rep if rep is not None else cellmigrate.Report(self.name)

    def _migrate(self, strict: bool = False):
        """The steps from the project's format to FORMAT (module docstring). The 3 -> 4 step (cellmigrate) is skipped
        on a changeset's copy, and when refused: strict raises cellmigrate.MigrationRefused, else the project stays at
        format 3 and migration_refused says why. Returns the step's report, None when it did not run."""
        from undine.store import cellmigrate
        rep = None
        with _MIGRATE:
            self.meta = json.loads((self.path / "project.json").read_text())   # another request may have done it
            if self.meta.get("format", 1) < 2:
                for spec in self.library_specs().values():
                    if "path" in spec:
                        layoutstore.split_legacy(self.lib_path(spec["path"]))
            if self.meta.get("format", 1) < 3:
                from undine.schematics import netlist, xschem  # every schematic gets its netlist view, once
                # the flat layout's search path (bare `cell.sym` in a library's own folder): the files are flat still
                resolver = xschem.SymbolResolver(cellmigrate._legacy_paths(self))
                for spec in self.library_specs().values():
                    d = self.lib_path(spec["path"]) if "path" in spec else None
                    for sch in sorted(d.glob("*.sch")) if d and d.is_dir() else []:
                        try:
                            netlist.current(sch, resolver, write=True)
                        except Exception as e:     # a broken schematic keeps its drawing; its netlist comes later
                            import sys
                            print(f"undine: no netlist for {sch}: {e}", file=sys.stderr)
            fmt = FORMAT
            if self.meta.get("format", 1) < 4:
                if not self.MIGRATES or cellmigrate.in_changeset_copy(self.path):
                    fmt = 3
                else:
                    try:
                        rep = cellmigrate.migrate(self)
                        self.migration = rep.as_dict()
                    except cellmigrate.MigrationRefused as e:
                        if strict:
                            if self.meta.get("format", 1) < 3:
                                self.meta["format"] = 3
                                self.save()
                            raise
                        import sys
                        print(f"undine: {e}", file=sys.stderr)
                        self.migration_refused = str(e)
                        fmt = 3
            if self.meta.get("format", 1) != fmt:
                self.meta["format"] = fmt
                self.save()
        return rep

    @property
    def name(self) -> str:
        return self.meta["name"]

    def name_mismatch(self) -> dict | None:
        """project.json's name against the folder's (name_mismatch); None when they agree, and on a changeset's
        working copy or baseline."""
        if not self.MIGRATES:
            return None
        return name_mismatch(self.path, self.meta.get("name"))

    @property
    def pdk(self) -> Pdk | None:
        pid = self.meta.get("pdk")
        if not pid:
            return None
        if "@" not in pid:                   # a bare name ("sky130A"): the version the lock pins, when it pins one
            try:
                pin = deps.lock_pdk(deps.read_lock(self.path) or {}) or {}
            except deps.DepError:
                pin = {}
            if pin.get("variant") == pid and pin.get("commit"):
                return pick_pdk(self.pdks, pid, pin["commit"])
        return pick_pdk(self.pdks, pid)      # an exact id, or a bare name

    def _refuse_incompatible(self, lock: dict | None, new: Pdk) -> None:
        """IncompatiblePdk when a package the lock pins does not accept `new` (compat.locked_incompatible, the
        manifests from the store or the install, never git). A lock that pins no dependency has nothing to refuse,
        whatever `new` tells of itself."""
        if not isinstance(lock, dict) or not (lock.get("libraries") or lock.get("packages")):
            return
        variant = getattr(new, "variant", None) or getattr(new, "name", None) or new.id
        commit = getattr(new, "commit", None)
        root = getattr(new, "root", None)
        target = compat.Target(family_of(variant), variant, commit, None, new.id, str(root) if root else None)
        bad = compat.locked_incompatible(self.path, lock, target)
        if bad:
            raise compat.IncompatiblePdk(new.id, bad)

    def prepare_pdk(self, spec: str) -> tuple:
        """set_pdk's slow part, run before any lock (a changeset holds its own while it commits, _DepGuard): the PDK
        picked (KeyError: none), refused when a locked package does not accept it, the tools asked for their versions
        when there is no lock to keep them, a format 2 pin hashed. Returns what set_pdk takes as `prepared`."""
        new = pick_pdk(self.pdks, spec)
        if new is None:
            raise KeyError(f"no PDK {spec}")
        # The tools answer, and a format 2 pin is hashed (seconds for a PDK not hashed before), outside meta_lock (as
        # in relock); the tools only when there is no lock to keep their versions.
        seen = deps.read_lock(self.path)           # a lock this Undine cannot read: refused before anything runs
        if self.meta.get("pdk") != new.id:
            self._refuse_incompatible(seen, new)   # before seconds of hashing
        env = None if seen is not None else deps.environment(new)
        pinned = pin.pin_object(new) if seen is not None and deps.lock_format(seen) == 2 else None
        return new, env, pinned

    def set_pdk(self, spec: str, prepared: tuple | None = None) -> PdkMove:
        """Pins the project to another PDK version: project.json's pdk (the requirement) and undine.lock's (the pin),
        always both, so they never disagree after it. A project without a lock gets one, recording the tool versions
        now, as `lib lock` would. A format 1 lock gets the id; a format 2 lock keeps its format and gets the new PDK's
        pin (full commit and part hashes, pin.pin_object), its tools left as they are. Returns (old id, new id), with
        .created telling whether it made the lock. Layout cells generated from the old PDK's PCells stay until
        regenerated (the schematic-driven layout panel lists them as out of date, since generated cell names depend on
        the generator). Refused (compat.IncompatiblePdk, nothing changed) when a locked package's [pdk] does not
        accept the new PDK; checked before hashing and again on the lock as it is under the project lock. Setting the
        PDK the project already names is never refused. `prepared`: prepare_pdk(spec), run before (default: now)."""
        new, env, pinned = prepared if prepared is not None else self.prepare_pdk(spec)
        with self.editing():
            old = self.meta.get("pdk")
            lock = deps.read_lock(self.path)       # one this Undine cannot write: refused before project.json changes
            if old != new.id:
                self._refuse_incompatible(lock, new)   # the lock as it is now (a lib add meanwhile)
            fmt = deps.lock_format(lock) if lock is not None else deps.FORMAT
            if fmt == 2 and pinned is None:        # made format 2 meanwhile (a git pull): rare, hashed here
                pinned = pin.pin_object(new)
            if old != new.id:
                self.meta["pdk"] = new.id
                self.meta.setdefault("pdk_history", []).append(
                    {"from": old, "to": new.id, "time": time.strftime("%Y-%m-%dT%H:%M:%S%z")})
                self.save()
            created = lock is None
            if fmt == 2:
                was = lock.get("pdk") if isinstance(lock.get("pdk"), dict) else {}
                if (was.get("id"), was.get("variant"), was.get("commit")) != (new.id, new.variant, new.commit):
                    lock["pdk"] = pinned           # the same PDK keeps its pin: a modified tree stays reported
                    deps.write_lock(self.path, lock)
            elif lock is None or deps.lock_pdk_id(lock) != new.id:   # the same PDK again too: a missing or stale pin
                lock = lock or deps.new_lock(env or deps.environment(new))
                lock["pdk"] = new.id
                deps.write_lock(self.path, lock)
        return PdkMove(old, new.id, created)

    @contextlib.contextmanager
    def editing(self):
        """project.json as it is on disk now (self.meta read again), kept from other writers (another request, the
        CLI, a dependency operation) until the block ends: deps.meta_lock. Not reentrant."""
        with deps.meta_lock(self.path):
            self.meta = json.loads((self.path / "project.json").read_text())
            yield self

    def save(self) -> None:
        (self.path / "project.json").write_text(json.dumps(self.meta, indent=2) + "\n")

    def library_specs(self) -> dict[str, dict]:
        """The libraries of project.json: {"path": dir} (the project's own; a bare string means the same),
        {"git": url, "rev": ..., "subdir": ...} (a git dependency, deps.py) or {"package": ..., "version": ...,
        "index": ...} (a package from an index, each key optional)."""
        return {n: ({"path": s} if isinstance(s, str) else dict(s)) for n, s in self.meta.get("libraries", {}).items()}

    def lib_path(self, rel: str) -> Path:
        p = Path(rel).expanduser()
        return p if p.is_absolute() else self.path / p

    def _deps_root(self) -> Path | None:
        """.undine/deps when it is a real directory of the project; None when it is absent or a link (lib sync
        refuses that, deps._deps_root)."""
        try:
            root = deps._deps_root(self.path)
        except deps.DepError:
            return None
        return root if root.is_dir() else None

    def _transitive(self, taken: dict) -> dict[str, Library]:
        """The dependencies installed only because a package needs them: the directories of .undine/deps whose
        marker says direct false, from the markers alone (opening a project never reads undine.lock). A name
        project.json already uses is left to it."""
        root = self._deps_root()
        out: dict[str, Library] = {}
        if root is None:
            return out
        used = {n.casefold() for n in taken}
        for d in sorted(root.iterdir()):
            name = d.name
            if name.startswith(".") or not NAME_RE.match(name) or name.casefold() in used or d.is_symlink():
                continue
            marker, exports = _installed(d, name)
            if not marker or marker.get("direct") is not False:
                continue
            commit = marker.get("commit") if isinstance(marker.get("commit"), str) else ""
            label = _label(marker) or (marker.get("rev") if isinstance(marker.get("rev"), str) else None) or "HEAD"
            via = tuple(v for v in marker.get("via") or () if isinstance(v, str)) \
                if isinstance(marker.get("via"), list) else ()
            out[name] = Library(name, d, readonly=True, origin="dep", version=f"{label} @ {commit[:7]}",
                                package=marker.get("package") if isinstance(marker.get("package"), str) else None,
                                direct=False, via=via, exports=exports)
        return out

    def libraries(self) -> dict[str, Library]:
        libs: dict[str, Library] = {}
        for name, spec in self.library_specs().items():
            if deps.is_dep(spec):
                d = deps.dep_dir(self.path, name)
                have, exports = _installed(d, name)
                have = have or {}
                commit = have.get("commit") if isinstance(have.get("commit"), str) else ""
                asked = spec.get("rev") or "HEAD" if "git" in spec else spec.get("version") or "*"
                at = f"{asked} @ {commit[:7]}"
                label = _label(have)
                ver = (f"{label} ({at})" if label else at) if commit else "not installed"
                package = have.get("package") if isinstance(have.get("package"), str) else None
                libs[name] = Library(name, d, readonly=True, origin="dep", version=ver, package=package,
                                     exports=exports)
            else:
                libs[name] = Library(name, self.lib_path(spec["path"]))
        libs.update(self._transitive(libs))
        pdk = self.pdk
        if pdk and pdk.xschem_dir:
            for d in sorted(pdk.xschem_dir.iterdir()):
                if d.is_dir() and any(d.glob("*.sym")) and d.name not in libs:
                    libs[d.name] = Library(d.name, d, readonly=True, origin="pdk")
        if pdk:
            # layout-only PDK libraries (standard cells etc.)
            for gds in sorted(pdk.root.glob("libs.ref/*/gds/*.gds")):
                lib = gds.parent.parent.name
                if lib not in libs:
                    libs[lib] = Library(lib, gds.parent, readonly=True, origin="pdk", layout_file=gds.name)
        return libs

    def library(self, name: str) -> Library:
        libs = self.libraries()
        if name not in libs:
            raise KeyError(f"no library {name}")
        return libs[name]

    def symbol_paths(self) -> list[Path]:
        """Directories `lib/cell/cell.sym` (cellpath.sym_ref) is looked up under, first hit. A library's parent makes
        `lib/` resolve, so every
        dependency puts .undine/deps/ there, and with it any directory left in it: one that project.json no longer
        names keeps resolving until `lib sync` removes it, and `lib status` reports it meanwhile. Not one entry per
        declared dependency: the Rust core and Xschem (XSCHEM_LIBRARY_PATH) take the same list of directories, and a
        directory on it cannot hide one child; that would need one parent directory per dependency, another install
        layout. A PDK library's own folder is on it too (a bare `nfet_01v8.sym`); a project's or a dependency's is not:
        its cells are folders, placed by their library-qualified reference (bare `cell.sym` references were rewritten
        by the format 4 migration)."""
        libs = self.libraries()
        paths = [lib.path.parent for lib in libs.values()]
        root = self._deps_root()
        if root is not None:
            paths.append(root)                # also with only transitive installs, or none declared any more
        paths += [lib.path for lib in libs.values() if lib.origin == "pdk"]
        pdk = self.pdk
        if pdk and pdk.xschem_dir:
            paths.append(pdk.xschem_dir)
        paths += [Path(p).expanduser() for p in self.meta.get("symbol_paths", [])]
        xl = tools.xschem_library()
        if xl:
            paths += [xl, xl / "devices"]
        seen, out = set(), []
        for p in paths:
            if p not in seen:
                seen.add(p)
                out.append(p)
        return out

    def dependency_cell_names(self) -> dict[str, str]:
        """{casefolded cell name: local name} of the logic cells (cell folders with a .sch, .sym, .sv or .v) of every
        installed dependency, direct ones first: what status compares the project's own cells with. A dependency
        installed in the flat layout has none here (reading its cells says why)."""
        from undine.store import resolve
        out: dict[str, str] = {}
        for lib in self.libraries().values():
            if lib.origin != "dep" or not lib.path.is_dir():
                continue
            logic, _ = resolve.cell_names(cellpath.cell_rel(c, s) for c, views in
                                          cellpath.cells_in(lib.path, strict=False).items() for s in views)
            for cf in logic:
                out.setdefault(cf, lib.name)
        return out

    def _installed_name(self, name: str) -> str | None:
        """The directory of .undine/deps that is `name` on a case-insensitive file system, if any."""
        root = self._deps_root()
        if root is None:
            return None
        return next((d.name for d in root.iterdir() if not d.name.startswith(".")
                     and d.name.casefold() == name.casefold()), None)

    def create_library(self, name: str) -> Library:
        check_name(name)
        with self.editing():
            libs = self.meta.setdefault("libraries", {})
            if name in libs:
                raise ValueError(f"library {name} exists")
            have = self._installed_name(name)
            if have is not None:
                raise ValueError(f"library {name}: a dependency is installed under the name {have} "
                                 f"(.undine/deps/{have}), and the two would share one symbol path: choose another name")
            d = self.path / "libs" / name
            d.mkdir(parents=True, exist_ok=True)
            libs[name] = f"libs/{name}"
            self.save()
        return self.library(name)

    def public(self) -> dict:
        pdk = self.pdk
        return {
            "name": self.name,
            "pdk": pdk.public() if pdk else None,
            "pdk_requested": self.meta.get("pdk"),
            "pdk_unsupported": pcell.unavailable_reason(pdk) if pcell.legacy(pdk) else None,
            "pdk_upgrade": (lambda u: u.id if u and pcell.macros_dir(u) and u.id != pdk.id else None)(
                pick_pdk(self.pdks, pdk.name)) if pcell.legacy(pdk) else None,
            "created": self.meta.get("created"),
            **({"name_mismatch": m} if (m := self.name_mismatch()) else {}),
        }


class ProjectStore:
    def __init__(self, root: Path, pdks: dict[str, Pdk]):
        from undine.schematics import netlist

        self.root = root
        self.pdks = pdks
        netlist.protect(*(p.root for p in list(pdks.values()) if getattr(p, "root", None)))   # also PDK schematics reached without a Library (subcells)
        root.mkdir(parents=True, exist_ok=True)

    def list(self) -> list[Project]:
        """The projects that can be read; one whose project.json cannot (a git merge left conflict markers in it) is in
        broken()."""
        out = []
        for p in sorted(self.root.glob("*/project.json")):
            try:
                # never migrated here: a listing is no open of the project, and a migration must be seen by the
                # opener (Server.project drops the editors and layouts holding the flat paths)
                out.append(Project(p.parent, self.pdks, migrate=False))
            except ValueError:            # json.JSONDecodeError
                continue
        return out

    def broken(self) -> dict[str, str]:
        """{name: why} of the projects whose project.json cannot be read."""
        out = {}
        for p in sorted(self.root.glob("*/project.json")):
            try:
                json.loads(p.read_text())
            except ValueError as e:
                out[p.parent.name] = f"project.json cannot be read ({e}): a git merge may have left conflict markers in it"
        return out

    def name_mismatches(self) -> list[dict]:
        """name_mismatch of each project whose project.json can be read and names it otherwise than its folder."""
        out = []
        for p in sorted(self.root.glob("*/project.json")):
            try:
                meta = json.loads(p.read_text())
            except (OSError, ValueError):     # broken() says so
                continue
            if isinstance(meta, dict) and (m := name_mismatch(p.parent, meta.get("name"))):
                out.append(m)
        return out

    def get(self, name: str) -> Project:
        check_name(name)
        p = self.root / name
        if not (p / "project.json").is_file():
            raise KeyError(f"no project {name}")
        try:
            return Project(p, self.pdks)
        except ValueError as e:           # json.JSONDecodeError: resolving it is git's business, say so
            raise ValueError(f"project {name}: project.json cannot be read ({e}): a git merge may have left conflict "
                             "markers in it; resolve it (the History panel lists the conflict)") from e

    def create(self, name: str, pdk: str | None = None) -> Project:
        check_name(name)
        p = self.root / name
        if (p / "project.json").exists():
            raise ValueError(f"project {name} exists")
        pid = None
        if pdk:  # before creating anything: a failed create must not leave a directory behind
            match = pick_pdk(self.pdks, pdk)
            if match is None:
                raise KeyError(f"no PDK {pdk}")
            pid = match.id  # pin the exact version
        p.mkdir(parents=True, exist_ok=True)
        (p / "project.json").write_text(json.dumps({
            "name": name, "format": FORMAT, "pdk": pid, "libraries": {},
            "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }, indent=2) + "\n")          # the tool versions are the lock's (undine.lock), not project.json's
        prj = Project(p, self.pdks)
        deps.relock(prj)                      # undine.lock: the PDK and tool versions the project starts with
        return prj


def stdcell_copies(layout: kdb.Layout, pdk, prefixed: bool = False) -> set[str]:
    """The cells of a library's layout that are copies of the PDK's standard cells: under their PDK names, or under
    the prefix LibreLane's stream-out gives each macro's cells (Profile.stdcell_base: SB_sky130_fd_sc_hd__inv_2);
    `prefixed`: those under a prefix only."""
    prof = getattr(pdk, "profile", None)
    if prof is None or not prof.stdcells:
        return set()
    return {c.name for c in layout.each_cell() if not c.is_ghost_cell() and (b := prof.stdcell_base(c.name))
            and not (prefixed and b == c.name)}


def import_layout(lib: Library, src: Path, replace: bool | list[str] | tuple = (), pdk=None, prune: bool = False,
                  report: dict | None = None) -> list[str]:
    """Imports a GDS/OASIS file into the library's layout and writes the cells that changed; returns the cells added.
    A cell the library has with the same content stays as it is; one it has with other content is refused (CellClash,
    nothing imported), as LayoutDB.import_cells refuses it, unless `replace` names it (True: all): then it becomes the
    file's cell. KLayout's own read would add the file's shapes and instances to the cell of the same name, two
    layouts on top of each other. Replacing a cell changes only that cell: the cells its old version placed stay in the
    library (each is a design cell of its own), also those the file's version no longer places.

    With the project's `pdk`, `report` gets {"stdcell_copies": [the cells added that are copies of the PDK's standard
    cells (stdcell_copies; a LibreLane GDS with macros brings each macro's set under its own prefix)], "unplaced":
    [the library's prefixed standard-cell copies that no cell places after the import: an earlier run's set, which a
    replaced macro no longer places; a cell under the PDK's own name is never listed], "pruned": [...]}. `prune`
    deletes those unplaced copies, only layout-only ones (a folder with nothing but the layout) and none the file has
    as a top cell."""
    from undine.layouts.layout import CellClash, _content
    if lib.readonly or lib.layout_file:
        raise ValueError("library is read-only")
    ly = kdb.Layout()
    layoutstore.read(lib.path, ly)
    saved = layoutstore.snapshot(ly)
    other = kdb.Layout()
    other.read(str(src))
    clash = sorted(c.name for c in other.each_cell() if not c.is_ghost_cell()
                   and (have := ly.cell(c.name)) is not None and not have.is_ghost_cell()
                   and replace is not True and c.name not in (replace or ())
                   and _content(ly, have) != _content(other, c))
    if clash:
        raise CellClash(lib.name, clash)
    # Each library cell the file also has is emptied (a replaced one, or one of the same content) and the file read
    # into it (AddToCell, the default): the cell becomes the file's. Not OverwriteCell: that also deletes the old
    # cell's child cells nothing else places, library cells nobody named.
    for c in other.each_cell():
        if not c.is_ghost_cell() and (have := ly.cell(c.name)) is not None and not have.is_ghost_cell():
            have.clear()
    ly.read(str(src))
    added = sorted(set(layoutstore.snapshot(ly)) - set(saved))
    copies = stdcell_copies(ly, pdk)
    tops = {c.name for c in other.top_cells()}
    unplaced = sorted(n for n in stdcell_copies(ly, pdk, prefixed=True)
                      if n not in tops and not any(True for _ in ly.cell(n).each_parent_cell()))

    def layout_only(n: str) -> bool:
        d = layoutstore.cell_path(lib.path, n).parent
        return not d.is_dir() or {p.name for p in d.iterdir()} <= {layoutstore.file_name(n)}
    pruned = [n for n in unplaced if prune and layout_only(n)]
    for n in pruned:
        ly.delete_cell(ly.cell(n).cell_index())
    layoutstore.write(lib.path, ly, saved)
    if report is not None:
        report.update(stdcell_copies=[n for n in added if n in copies], pruned=pruned,
                      unplaced=[n for n in unplaced if n not in pruned])
    return [n for n in added if n not in pruned]
