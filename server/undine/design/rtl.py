"""The RTL view of a cell (Verilog / SystemVerilog), Verilator lint and simulation.

A cell's RTL is one file in its cell folder, `<cell>/<cell>.sv` or `<cell>/<cell>.v` (store/cellpath.py), holding at
least the module of the same name. The other cells' RTL files of the library are its sources too (submodules,
packages), so a testbench cell simulates the design cells it instantiates. Any other file in a cell folder (an include
file) is no source; Verilator finds an `include` there through -I of every cell folder (lint).

A module the library does not define comes from the project's dependency libraries (resolve): the files of the
modules the top instantiates, transitively, and only those, read where they are installed and copied into a job under
src/deps/<library>/; the trust gate checks them as it checks a dependency's own top.

RtlEditor records each change in the library's operation log (view "rtl"), so RTL has undo / redo, changesets and
review like the other views:

    {"k": "v", "do": "add", "text": "<file text>", "file": "counter.sv"}     # the RTL file was created (in the cell's folder)
    {"k": "r", "do": "mod", "changes": {"text": [before, after]}}            # its text changed

Simulation runs a testbench cell with Verilator (`--binary --timing`): the sources are copied into the job, built,
run, and the job keeps the log, the VCD (`wave.vcd`) and a summary of what the testbench printed ($display), its
errors ($error / $fatal / failed assertions) and where it finished ($finish).
"""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from undine.store import cellpath, oplog, provenance, trust
from undine import tools
from undine.simulation.sim import Job, Jobs, new_run, stop

SUFFIXES = (".sv", ".v")
TEMPLATE = "module {cell} (\n    input  logic clk,\n    input  logic rst\n);\n\nendmodule\n"
LINT_TIMEOUT = 120
BUILD_TIMEOUT = 900
RUN_TIMEOUT = 600
MAX_DISPLAY = 200


def find_file(lib_dir: Path, cell: str) -> Path | None:
    """The RTL file of `cell` in the library at `lib_dir` (<cell>/<cell>.sv, else .v), None when it has none."""
    for suffix in SUFFIXES:
        p = cellpath.cell_file(lib_dir, cell, suffix)
        if p.is_file():
            return p
    return None


def sources(lib_dir: Path) -> list[Path]:
    """The library's RTL files (every cell's <cell>/<cell>.sv|.v), in a stable order (by cell). A library with cell
    files at its top (before cell folders) is refused (cellpath.FlatLayoutError), never read as one without RTL."""
    return [f for views in cellpath.cells_in(lib_dir, SUFFIXES).values() for s in SUFFIXES if (f := views.get(s))]


def include_dirs(lib_dir: Path) -> list[Path]:
    """Where Verilator looks for an `include of the library's RTL: the library's folder and every cell folder."""
    lib_dir = Path(lib_dir)
    return [lib_dir, *(cellpath.cell_dir(lib_dir, c) for c in cellpath.cells_in(lib_dir, SUFFIXES))]


_COMMENTS = re.compile(r"//[^\n]*|/\*.*?\*/", re.S)
_DIR = r"(input|output|inout)"


def module_ports(text: str, module: str) -> list[tuple[str, str]]:
    """[(name, direction)] of `module` in Verilog / SystemVerilog source, ANSI or non-ANSI headers."""
    src = _COMMENTS.sub(" ", text)
    m = re.search(rf"\bmodule\s+{re.escape(module)}\b\s*(#\s*\((?:[^()]|\([^()]*\))*\)\s*)?\((.*?)\)\s*;(.*?)\bendmodule\b", src, re.S)
    if not m:
        return []
    header, body = m.group(2), m.group(3)
    out: list[tuple[str, str]] = []
    if re.search(rf"\b{_DIR}\b", header):                      # ANSI: directions in the header
        direction = "inout"
        for part in header.split(","):
            d = re.search(rf"\b{_DIR}\b", part)
            if d:
                direction = d.group(1)
            name = re.findall(r"([A-Za-z_]\w*)\s*(?:\[[^\]]*\]\s*)*(?:=[^,]*)?$", part.strip())
            if name:
                out.append((name[-1], direction))
        return out
    names = [n.strip() for n in header.split(",") if n.strip()]
    dirs = {}
    for d, decl in re.findall(rf"\b{_DIR}\b([^;]*);", body):
        for n in re.findall(r"([A-Za-z_]\w*)\s*(?:\[[^\]]*\]\s*)*(?:,|$)", decl.strip()):
            dirs[n] = d
    return [(n, dirs.get(n, "inout")) for n in names if re.fullmatch(r"[A-Za-z_]\w*", n)]


def modules(text: str) -> list[str]:
    return re.findall(r"\bmodule\s+([A-Za-z_]\w*)", _COMMENTS.sub(" ", text))


# ------------------------------------------------------------------ RTL of the project's dependencies


class SourceError(ValueError):
    """A module the RTL needs that two dependency libraries define, or a file taken that defines a module the project's
    library defines too."""


# `A [#(...)] b [dims] (`: an instance of module A (a call or declaration whose first word is a keyword is none)
_INSTANCE = re.compile(r"(?<![`\w$.:'])([A-Za-z_]\w*)\b\s*(?:#\s*\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)\s*)?"
                       r"(\\?[A-Za-z_][\w$]*)\s*(?:\[[^\]]*\]\s*)*\(")
_STRINGS = re.compile(r'"(?:[^"\\\n]|\\.)*"')
_NOT_AFTER = {"function", "task", "import", "export", "extern", "virtual", "pure", "static", "automatic", "new",
              "return", "typedef"}
# SystemVerilog words that gatelevel.KEYWORDS (a Verilog netlist's) lacks and that start `name x (` with no instance
_NOT_INSTANCE = {"covergroup", "coverpoint", "cross", "bins", "checker", "endchecker", "let", "constraint", "with",
                 "randsequence", "class", "illegal_bins", "ignore_bins", "wildcard"}
# what can be instantiated `A b (...)`: a module, an interface, a program, a UDP, a checker
_DEFINES = re.compile(r"\b(?:module|macromodule|interface|program|primitive|checker)\s+(?:(?:automatic|static)\s+)?"
                      r"([A-Za-z_]\w*)")
_INCLUDE = re.compile(r"`include\b")


def _bare(text: str) -> str:
    """The text without comments and string literals."""
    return _STRINGS.sub('""', _COMMENTS.sub(" ", text))


def _unconditional(text: str) -> str:
    """The text without its `ifdef / `ifndef regions (which code they keep depends on defines)."""
    out, depth = [], 0
    for line in text.splitlines():
        s = line.strip()
        if re.match(r"`(ifdef|ifndef)\b", s):
            depth += 1
        elif re.match(r"`endif\b", s):
            depth = max(depth - 1, 0)
        elif depth == 0:
            out.append(line)
    return "\n".join(out)


def instantiated(text: str) -> list[str]:
    """The module names `text` (comments and strings removed: _bare) instantiates, in order of first use."""
    from undine.design.gatelevel import KEYWORDS
    out: list[str] = []
    for m in _INSTANCE.finditer(text):
        name = m.group(1)
        if name in KEYWORDS or name in _NOT_INSTANCE or m.group(2) in KEYWORDS or name in out:  # `l: wait (`, `foo if (`
            continue
        before = re.search(r"([A-Za-z_]\w*)\s*$", text[max(0, m.start() - 40):m.start()])
        if before and before.group(1) in _NOT_AFTER:
            continue
        out.append(name)
    return out


def definitions(text: str) -> list[str]:
    """What `text` (comments removed) defines that can be instantiated: modules, interfaces, programs, UDPs (primitive)
    and checkers (`interface class` is none)."""
    return [n for n in _DEFINES.findall(text) if n != "class"]


def dependency_libs(prj, lib: str | None = None) -> dict[str, Path]:
    """{name: folder} of the project's dependency libraries (installed under .undine/deps as the lock has them, read
    only), `lib` itself left out, by name."""
    return {n: l.path for n, l in sorted(prj.libraries().items()) if l.origin == "dep" and n != lib}


class DepRtl:
    """The dependency RTL files a top needs: (library, file) in the order they were reached, and the libraries' folders."""

    def __init__(self, files: list[tuple[str, Path]] | None = None, dirs: dict[str, Path] | None = None,
                 missing: list[dict] | None = None):
        self.files = files or []
        self.dirs = dirs or {}
        # [{module, file, message}]: what the top instantiates that neither the library nor a dependency defines
        # (only judged when the project has dependency libraries; Verilator reports it as before either way)
        self.missing = missing or []

    def __bool__(self) -> bool:
        return bool(self.files)

    def paths(self) -> list[Path]:
        return [f for _, f in self.files]

    def by_lib(self) -> dict[str, list[Path]]:
        out: dict[str, list[Path]] = {}
        for lib, f in self.files:
            out.setdefault(lib, []).append(f)
        return out

    @staticmethod
    def dest(lib: str, f: Path) -> str:
        """Where a job keeps a dependency file, beside the library's own (flat) ones: deps/<library>/<file>."""
        return f"deps/{lib}/{f.name}"

    def dests(self) -> list[tuple[Path, str]]:
        return [(f, self.dest(lib, f)) for lib, f in self.files]

    def check_trust(self, full: bool) -> None:
        """trust.check_rtl on the files taken from each dependency (UntrustedContent unless it is trusted)."""
        for lib, files in self.by_lib().items():
            trust.check_rtl(self.dirs[lib], full=full, files=files)

    def public(self) -> dict[str, list[str]]:
        return {lib: [f.relative_to(self.dirs[lib]).as_posix() for f in files] for lib, files in self.by_lib().items()}

    def messages(self) -> list[dict]:
        """The missing modules as lint messages (warnings: Verilator's own error says the module is not found)."""
        return [{"level": "warning", "code": "DEPMISSING", "file": m["file"].rsplit("/", 1)[-1], "line": None,
                 "col": None, "message": m["message"]} for m in self.missing]


def _defs(files: list[Path]) -> tuple[dict[str, Path], dict[Path, str]]:
    texts = {f: _bare(f.read_text(errors="replace")) for f in files}
    defs: dict[str, Path] = {}
    for f, t in texts.items():
        for m in definitions(t):
            defs.setdefault(m, f)
    return defs, texts


def resolve(lib_dir: Path, top: str, deps: dict[str, Path], *, own: list[Path] | None = None,
            known=None, missing: bool = True, skip=(), name: str | None = None) -> DepRtl:
    """The dependency RTL files that `top` (an RTL module of the library at `lib_dir`) needs: the transitive closure of
    the modules it and the files it reaches instantiate that the library does not define, looked up in the dependency
    libraries `deps` ({name: folder}; a module a dependency file instantiates is first looked up in its own
    library, then in the project's library: a module the project defines stands for one the dependency expects from
    its user, and is not taken again from another dependency). The library's own files (`own`, by default all its
    RTL) are not returned: they are read as before. A module, interface, program, UDP or checker counts as defined.
    SourceError when a needed module is defined in two dependency libraries, or when a file taken defines a module
    the library defines too. With `missing` and dependency libraries, a module instantiated that is defined nowhere
    and that `known(name)` (a standard cell, a schematic cell's netlist) does not account for is listed in
    DepRtl.missing (no error: Verilator reports it); instances inside `ifdef regions are not counted. `skip`:
    modules that are not RTL here; `name`: the library's name in messages (by default its folder's)."""
    lib_dir = Path(lib_dir)
    name = name or lib_dir.name
    own = sources(lib_dir) if own is None else own
    own_defs, texts = _defs(own)
    first = own_defs.get(top) or find_file(lib_dir, top)
    if first is None or not first.resolve().is_relative_to(lib_dir.resolve()):    # a `top` naming a path outside
        return DepRtl()
    if first not in texts:
        texts[first] = _bare(first.read_text(errors="replace"))
    lib_defs: dict[str, dict[str, Path]] = {}
    where: dict[str, list[str]] = {}
    for dep, d in deps.items():
        try:
            defs, t = _defs(sources(d))
        except cellpath.FlatLayoutError:            # a dependency published before cell folders has no RTL to give
            continue
        texts.update(t)
        lib_defs[dep] = defs
        for m in defs:
            where.setdefault(m, []).append(dep)
    skip = set(skip)
    taken: list[tuple[str, Path]] = []
    seen = {first}
    todo: list[tuple[str | None, Path]] = [(None, first)]
    absent: dict[str, Path] = {}
    while todo:
        at, f = todo.pop(0)
        for m in instantiated(texts[f]):
            if m in skip:
                continue
            if at is None and m in own_defs:
                hit = (None, own_defs[m])
            elif at is not None and m in lib_defs[at]:
                hit = (at, lib_defs[at][m])
            elif m in own_defs:
                continue
            else:
                libs = [n for n in where.get(m, []) if n != at]
                if len(libs) > 1:
                    places = ", ".join(f"{n} ({_rel(lib_defs[n][m], lib_dir, deps, name)})" for n in libs)
                    raise SourceError(f"module {m} ({_rel(f, lib_dir, deps, name)} instantiates it) is defined in more "
                                      f"than one dependency library: {places}; remove one of the dependencies, or "
                                      "copy the module you mean into your own library under another name")
                if not libs:
                    absent.setdefault(m, f)
                    continue
                hit = (libs[0], lib_defs[libs[0]][m])
            if hit[1] not in seen:
                seen.add(hit[1])
                todo.append(hit)
                if hit[0] is not None:
                    taken.append((hit[0], hit[1]))
    for lib, f in taken:                             # what a taken file defines besides the module it was taken for
        for m in definitions(texts[f]):
            if m in own_defs and own_defs[m] != f:
                raise SourceError(f"{_rel(f, lib_dir, deps, name)} (needed for {top}) defines module {m}, which "
                                  f"{_rel(own_defs[m], lib_dir, deps, name)} defines too: rename one of them")
            other = next((g for n, g in taken if g != f and m in definitions(texts[g])), None)
            if other is not None:
                raise SourceError(f"module {m} is defined both in {_rel(f, lib_dir, deps, name)} and in "
                                  f"{_rel(other, lib_dir, deps, name)}, and {top} needs both files: rename one of them")
    gone = missing_modules(lib_dir, name, deps, lib_defs, texts, seen, absent, known) if missing else []
    return DepRtl(taken, {n: deps[n] for n in dict.fromkeys(n for n, _ in taken)}, gone)


def missing_modules(lib_dir, name, deps, look_in, texts, seen, absent, known=None) -> list[dict]:
    """Use the same missing-module diagnostics for file-level and generated-model resolution."""
    gone: list[dict] = []
    if deps and absent and not any(_INCLUDE.search(texts[f]) for f in seen):   # an `include can define
        looked = ", ".join([name, *look_in])                                              # modules: not judged
        for m, f in absent.items():
            if (known and known(m)) or m not in instantiated(_unconditional(texts[f])):
                continue
            where_ = _rel(f, lib_dir, deps, name)
            sch = [n for n, d in deps.items() if ".sch" in (cellpath.cells_in(d, strict=False).get(m) or {})]
            if sch:
                msg = (f"module {m} ({where_} instantiates it) is a schematic cell of {', '.join(sch)} with no RTL: "
                       "it is not available as RTL here; give it an RTL model (a behavioural stub) in your library")
            else:
                msg = (f"module {m} ({where_} instantiates it) is defined in no library: looked in {looked}; add the "
                       "library that defines it as a dependency (undine lib add), or write it")
            gone.append({"module": m, "file": where_, "message": msg})
    return gone


def _rel(f: Path, lib_dir: Path, deps: dict[str, Path], name: str | None = None) -> str:
    """`f` as <library>/<cell>/<file>."""
    for n, d in [(name or Path(lib_dir).name, Path(lib_dir)), *deps.items()]:
        try:
            return f"{n}/{f.relative_to(d).as_posix()}"
        except ValueError:
            pass
    return f.name


# ------------------------------------------------------------------ the editor


class RtlEditor:
    """Edits one cell's RTL file and records each change in the library's operation log (view "rtl")."""

    view_kind = "rtl"

    def __init__(self, lib_dir: Path, cell: str, log: oplog.OpLog | None = None):
        self.lib_dir = lib_dir
        self.cell = cell
        self.log = log
        self.lock = threading.RLock()
        self._meta: dict = {"op": "edit", "args": {}, "actor": "user"}

    @property
    def path(self) -> Path:
        return find_file(self.lib_dir, self.cell) or cellpath.cell_file(self.lib_dir, self.cell, ".sv")

    @contextmanager
    def recording(self, op: str, args: dict, actor: str = "user", reason: str | None = None,
                  changeset: str | None = None):
        with self.lock:
            self._meta = {"op": op, "args": args, "actor": actor, "reason": reason, "changeset": changeset}
            try:
                yield
            finally:
                self._meta = {"op": "edit", "args": {}, "actor": "user"}

    def text(self) -> str:
        p = find_file(self.lib_dir, self.cell)
        return p.read_text(errors="replace") if p else ""

    def _append(self, text: str, effects: list[dict]) -> None:
        if self.log is not None:
            self.log.append({**self._meta, "cell": self.cell, "view": self.view_kind, "sha": oplog.sha(text), "effects": effects})

    def create_file(self, text: str | None = None, suffix: str = ".sv") -> Path:
        with self.lock:
            if self.log is not None:
                self.log.guard()
            if find_file(self.lib_dir, self.cell):
                raise ValueError(f"{self.cell} already has RTL")
            if suffix not in SUFFIXES:
                raise ValueError("RTL files end in .sv or .v")
            text = TEMPLATE.format(cell=self.cell) if text is None else text
            cellpath.ensure_dir(self.lib_dir, self.cell)
            p = cellpath.cell_file(self.lib_dir, self.cell, suffix)
            p.write_text(text)
            self._append(text, [{"k": "v", "do": "add", "text": text, "file": p.name}])
            return p

    def save(self, text: str) -> bool:
        """Replaces the text (creating the file when there is none); False when nothing changed."""
        with self.lock:
            if self.log is not None:
                self.log.guard()
            p = find_file(self.lib_dir, self.cell)
            if p is None:
                self.create_file(text)
                return True
            before = p.read_text(errors="replace")
            if before == text:
                return False
            p.write_text(text)
            self._append(text, [{"k": "r", "do": "mod", "changes": {"text": [before, text]}}])
            return True

    def _apply(self, effects: list[dict], backwards: bool) -> str:
        p = self.path
        text = self.text()
        for e in (reversed(effects) if backwards else effects):
            if e["k"] == "v":
                if backwards:
                    if text != e["text"]:
                        raise ValueError("conflict: the RTL changed outside this operation")
                    p.unlink(missing_ok=True)
                    cellpath.remove_dir_if_empty(self.lib_dir, self.cell)
                    text = ""
                else:
                    if find_file(self.lib_dir, self.cell) and text != e["text"]:
                        raise ValueError(f"conflict: {self.cell} got RTL in the meantime")
                    # the record names the file only (older records too): it is in the cell's folder
                    p = cellpath.cell_dir(self.lib_dir, self.cell) / Path(
                        e.get("file") or cellpath.encode(self.cell) + ".sv").name
                    text = e["text"]
            elif e["k"] == "r":
                old, new = e["changes"]["text"]
                if backwards:
                    old, new = new, old
                if text != old:
                    raise ValueError("conflict: the RTL changed outside this operation")
                text = new
        if text or any(e["k"] == "r" for e in effects):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        return text

    def replay(self, effects: list[dict], meta: dict) -> None:
        with self.lock:
            if self.log is not None:
                self.log.guard()
            text = self._apply(effects, False)
            self._meta = meta
            try:
                self._append(text, effects)
            finally:
                self._meta = {"op": "edit", "args": {}, "actor": "user"}

    def _step(self, backwards: bool) -> bool:
        if self.log is None:
            return False
        self.log.guard()
        done, redo = self.log.stacks(self.cell, self.view_kind)
        rec = (done[-1] if backwards else redo[-1]) if (done if backwards else redo) else None
        if rec is None:
            return False
        text = self._apply(rec["effects"], backwards)
        self.log.append({"op": "undo" if backwards else "redo", "of": rec["seq"], "actor": self._meta.get("actor", "user"),
                         "cell": self.cell, "view": self.view_kind, "sha": oplog.sha(text), "effects": None})
        return True

    def undo(self) -> bool:
        with self.lock:
            return self._step(True)

    def redo(self) -> bool:
        with self.lock:
            return self._step(False)

    def can_undo_redo(self) -> dict:
        if self.log is None:
            return {"undo": False, "redo": False}
        done, redo = self.log.stacks(self.cell, self.view_kind)
        return {"undo": bool(done), "redo": bool(redo)}


# ------------------------------------------------------------------ Verilator


_MSG = re.compile(r"^%(Warning|Error)(?:-([A-Z0-9_]+))?:\s*(?:(\S+?):(\d+):(?:(\d+):)?\s*)?(.*)$")


def parse_messages(log: str, lib_dir: Path | None = None) -> list[dict]:
    """Verilator's %Warning / %Error lines: [{level, code, file, line, col, message}]."""
    out = []
    for line in log.splitlines():
        m = _MSG.match(line.strip())
        if not m or m.group(6).startswith("Exiting due to"):
            continue
        level, code, f, ln, col, text = m.groups()
        out.append({"level": level.lower(), "code": code or "", "file": Path(f).name if f else "",
                    "line": int(ln) if ln else None, "col": int(col) if col else None, "message": text.strip()})
    return out


def verilator() -> str:
    exe = tools.find("verilator")
    if not exe:
        raise RuntimeError("Verilator is not installed (pixi install adds it; or put verilator on PATH)")
    return exe


def _extra_args(extra: dict | None, gen_dir: Path) -> tuple[list[str], list[str]]:
    """(Verilator arguments, file names) for gatelevel.rtl_inputs' `extra`: its gate-level netlists written into
    `gen_dir`, the PDK's cell models with their defines, and a configuration that keeps the models' own warnings and
    the netlists' outputs left open (.LO()) out of the lint."""
    if not extra:
        return [], []
    args, names, vlt = [f"-D{d}" for d in extra.get("defines") or []], [], ["`verilator_config"]
    gen_dir.mkdir(parents=True, exist_ok=True)
    for name, text in (extra.get("generated") or {}).items():
        (gen_dir / name).write_text(text)
        vlt.append(f'lint_off -rule PINCONNECTEMPTY -file "*/{name}"')
        names.append(name)
    if model := extra.get("functional_verilog"):
        rel = "undine-models/functional.v"
        path = gen_dir / rel
        path.parent.mkdir()
        path.write_bytes(model.encode())
        names.append(rel)
        vlt.append(f'lint_off -file "*/{rel}"')
        vlt.append("lint_off -rule TIMESCALEMOD")
    for m in extra.get("models") or []:
        vlt.append(f'lint_off -file "{m}"')
    if extra.get("models"):                     # the models' `timescale: the RTL's modules need none for them
        vlt.append("lint_off -rule TIMESCALEMOD")
    (gen_dir / "undine.vlt").write_text("\n".join(vlt) + "\n")
    args += [str(gen_dir / "undine.vlt"), *[str(gen_dir / n) for n in names], *[str(m) for m in extra.get("models") or []]]
    return args, names + [Path(m).name for m in extra.get("models") or []]


def lint(lib_dir: Path, top: str, extra: dict | None = None) -> dict:
    """verilator --lint-only of the library's RTL with `top` as the top module; `extra` (gatelevel.rtl_inputs): the
    gate-level netlists of schematic cells and the PDK's cell models it reads too, and the dependency RTL files the
    top needs (DepRtl, "dependencies")."""
    files = sources(lib_dir)
    if not find_file(lib_dir, top) and f"{top}.v" not in ((extra or {}).get("generated") or {}):
        raise KeyError(f"no RTL for {top}")
    dep: DepRtl = (extra or {}).get("dependencies")
    dep = DepRtl() if dep is None else dep        # one with no files can still list missing modules
    trust.check_rtl(lib_dir, full=False)        # a dependency's `include of a file outside it, unless trusted
    dep.check_trust(full=False)                 # the same for the dependency files the top takes
    with tempfile.TemporaryDirectory(prefix="undine-lint-") as tmp:
        more, names = _extra_args(extra, Path(tmp))
        cmd = [verilator(), "--lint-only", "-Wall", "-Wno-DECLFILENAME", "-Wno-UNUSEDSIGNAL", "-Wno-fatal",
               "--timing", "--top-module", top, *[f"-I{d}" for d in include_dirs(lib_dir)],
               *[str(f) for f in [*files, *dep.paths()]], *more]
        p = subprocess.run(cmd, cwd=lib_dir, env=tools.env(), capture_output=True, text=True, timeout=LINT_TIMEOUT)
    msgs = parse_messages(p.stdout + p.stderr)
    models = {Path(m).name for m in (extra or {}).get("models") or []}
    # the PDK's models warn of themselves (a module the RTL defines too: MODDUP), which is no finding of the design
    msgs = [m for m in msgs if not (m["file"] in models and m["level"] == "warning")] + dep.messages()
    msgs.extend({"level": "warning", "code": "YOSYSVERSION", "file": "", "line": None, "col": None, "message": w}
                for w in (extra or {}).get("model_warnings", []))
    return {"ok": p.returncode == 0 and not any(m["level"] == "error" for m in msgs), "top": top,
            "messages": msgs, "files": [f.name for f in files] + names + [d for _, d in dep.dests()],
            **({"dependencies": dep.public()} if dep else {}),
            **({"unresolved": [m["message"] for m in dep.missing]} if dep.missing else {}),
            **({"gate_level": {"from_schematic": sorted(extra.get("cells") or {}),
                               "models": [str(m) for m in extra.get("models") or []],
                               "defines": extra.get("defines") or [],
                               **({"functional_model": extra["functional_model"]} if "functional_model" in extra else {})}}
               if extra and (extra.get("generated") or extra.get("models") or extra.get("functional_verilog")) else {})}


_ERRORLINE = re.compile(r"^(%Error|%Fatal|Error|Fatal|\[\d+\] %Error)|Assertion failed|\$fatal|\bERROR\b")


def submit_sim(jobs: Jobs, project_path: Path, lib_dir: Path, top: str, title: str, meta: dict | None = None,
               extra: dict | None = None) -> Job:
    """A Verilator simulation job of testbench cell `top` (in a thread). Refused once the server is stopping
    (sim.STOPPING: it would end with the server, Jobs.close). `extra` (gatelevel.rtl_inputs): gate-level netlists of
    schematic cells (copied into src/ with the RTL), the PDK's cell models (read where they are) with their defines,
    and the dependency RTL files the testbench needs (copied into src/deps/<library>/)."""
    jobs.ensure_open()
    exe = verilator()
    if not find_file(lib_dir, top):
        raise KeyError(f"no RTL for {top}")
    dep: DepRtl = (extra or {}).get("dependencies")
    dep = DepRtl() if dep is None else dep        # one with no files can still list missing modules
    trust.check_rtl(lib_dir, full=True)         # a dependency's C++, shell or file access, unless trusted: before
    dep.check_trust(full=True)                  # anything is copied; also in the dependency files the top takes
    jid, d = new_run(jobs.runs_dir(project_path))
    (d / "src").mkdir()
    files = []
    for f in sources(lib_dir):                                  # a snapshot: the job keeps what it simulated
        shutil.copy2(f, d / "src" / f.name)
        files.append(f.name)
    for f, rel in dep.dests():                                  # src/deps/<library>/<file>: no name meets the own
        (d / "src" / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, d / "src" / rel)
        files.append(rel)
    more = []
    if extra:
        more, names = _extra_args({**extra, "generated": {}}, d / "src")
        for name, text in (extra.get("generated") or {}).items():
            (d / "src" / name).write_text(text)
            files.append(name)
    job = Job(d)
    job.set(id=jid, title=title, kind="rtl-sim", state="queued", created=time.time(), top=top, files=files, **jobs.here(),
            **({"dependencies": dep.public()} if dep else {}),
            **({"unresolved": [m["message"] for m in dep.missing]} if dep.missing else {}),
            **({"models": [str(m) for m in extra.get("models") or []], "defines": extra.get("defines") or [],
                "from_schematic": sorted(extra.get("cells") or {})} if extra and (extra.get("models") or extra.get("generated")) else {}),
            **({"functional_model": extra["functional_model"], "model_warnings": extra.get("model_warnings", []),
                "functional_model_file": "src/undine-models/functional.v"}
               if extra and extra.get("functional_model") else {}),
            **(meta or {}))
    try:
        jobs.track(job)                                         # refused once the server is stopping (sim.STOPPING)
    except RuntimeError:
        shutil.rmtree(d, ignore_errors=True)
        raise
    threading.Thread(target=_run, args=(jobs, job, exe, top, files, more), daemon=True).start()
    return job


def _run(jobs: Jobs, job: Job, exe: str, top: str, files: list[str], more: list[str] = ()) -> None:
    """Builds and runs the testbench, each a step of `jobs` (none starts after a cancel), and records how it ended
    unless it was cancelled (record)."""
    t0 = time.time()
    log = job.path / "log.txt"
    try:
        if not jobs.record(job, state="running", started=t0, phase="build"):
            return
        with log.open("w") as out:
            for warning in job.status().get("model_warnings", []):
                out.write(f"Warning: {warning}\n")
            build = [exe, "--binary", "--timing", "--trace", "-Wno-fatal", "-Wno-lint", "-Wno-style", "-j", "4",
                     "--top-module", top, "-Mdir", "obj", *[f"src/{f}" for f in files], *more]
            out.write("$ " + " ".join(build) + "\n")
            out.flush()
            proc = jobs.step(job, build, cwd=job.path, env=tools.env(), stdout=out, stderr=subprocess.STDOUT)
            if proc is None:
                return
            rc = proc.wait(timeout=BUILD_TIMEOUT)
            if job.cancelled:
                return
            if rc != 0:
                jobs.record(job, state="failed", phase="build", rc=rc,
                            error=_first_error(job.log(400)) or f"build failed (exit {rc})", finished=time.time(),
                            seconds=time.time() - t0, summary=summarize(job.log(4000)))
                return
            if not jobs.record(job, phase="run"):
                return
            out.write(f"\n$ ./obj/V{top}\n")
            out.flush()
            proc = jobs.step(job, [f"./obj/V{top}"], cwd=job.path, env=tools.env(), stdout=out, stderr=subprocess.STDOUT)
            if proc is None:
                return
            rc = proc.wait(timeout=RUN_TIMEOUT)
        if job.cancelled:
            return
        summary = summarize(job.log(20000))
        failed = rc != 0 or summary["errors"]
        jobs.record(job, state="failed" if failed else "done", rc=rc, finished=time.time(), seconds=time.time() - t0,
                    summary=summary, **({"error": summary["errors"][0] if summary["errors"] else f"exit code {rc}"} if failed else {}),
                    **({"vcd": "wave.vcd"} if (job.path / "wave.vcd").is_file() else {}), **provenance.outputs(job.path))
    except subprocess.TimeoutExpired:
        if job.proc:
            stop(job.proc)                      # with the compiler it started: nothing writes on once it has failed
        jobs.record(job, state="failed", error="timed out", timed_out=True, finished=time.time())
    except Exception as e:
        jobs.record(job, state="failed", error=str(e), finished=time.time())
    finally:
        jobs.untrack(job)


def _first_error(log: str) -> str:
    return next((l.strip() for l in log.splitlines() if l.startswith("%Error")), "")


def summarize(log: str) -> dict:
    """What a testbench reported: its printed lines, its errors, where it finished, and Verilator's messages."""
    run = log.split("\n$ ./obj/", 1)[1] if "\n$ ./obj/" in log else ""
    lines = run.splitlines()[1:]
    finish = next((l for l in lines if "$finish" in l or "Verilog $finish" in l), "")
    printed = [l for l in lines if l.strip() and not l.startswith("- ") and "S i m u l a t i o n" not in l
               and not l.startswith("%Warning")][:MAX_DISPLAY]
    errors = [l.strip() for l in lines if _ERRORLINE.search(l)]
    build_msgs = parse_messages(log.split("\n$ ./obj/", 1)[0])
    errors = [m["message"] for m in build_msgs if m["level"] == "error"] + errors
    t = re.search(r"\$finish at ([\d.]+\s*\w+)", run)
    return {"printed": printed, "errors": errors[:20], "finished_at": t.group(1) if t else None, "finish_line": finish.strip(),
            "warnings": [f"{m['code']}: {m['message']}" for m in build_msgs if m["level"] == "warning"][:20]}


# ------------------------------------------------------------------ VCD


_SCALE = {"s": 1.0, "ms": 1e-3, "us": 1e-6, "ns": 1e-9, "ps": 1e-12, "fs": 1e-15}


def read_vcd(path: Path, wanted: list[str] | None = None, max_signals: int = 64) -> dict:
    """{timescale_s, signals: [{name, width}], changes: {name: [(time_units, value or None)]}, end}.

    Names are hierarchical (tb.dut.q). A multi-bit value is an integer; x / z bits make it None."""
    text = path.read_text(errors="replace")
    head, _, body = text.partition("$enddefinitions")
    ts = re.search(r"\$timescale\s*([\d.]+)\s*([a-z]+)\s*\$end", head)
    scale = float(ts.group(1)) * _SCALE.get(ts.group(2), 1e-9) if ts else 1e-9
    scope, ids, signals = [], {}, []
    for tok in re.finditer(r"\$scope\s+\w+\s+(\S+)\s*\$end|\$upscope\s*\$end|\$var\s+\w+\s+(\d+)\s+(\S+)\s+(\S+)(?:\s+\[[^\]]*\])?\s*\$end", head):
        if tok.group(1):
            scope.append(tok.group(1))
        elif tok.group(2) is None:
            scope.pop() if scope else None
        else:
            name = ".".join([*scope, tok.group(4)])
            if wanted and name not in wanted:
                continue
            if not wanted and len(signals) >= max_signals:
                continue
            ids.setdefault(tok.group(3), []).append(name)
            signals.append({"name": name, "width": int(tok.group(2))})
    changes: dict[str, list] = {s["name"]: [] for s in signals}
    t = 0
    toks = iter(body.split())
    for tok in toks:
        if tok[0] == "#":
            t = int(tok[1:])
        elif tok[0] in "bBrR":                                 # a vector (or real) value, then the signal's id
            ident = next(toks, "")
            if ident in ids:
                value = tok[1:]
                if tok[0] in "rR":
                    v = float(value)
                else:
                    v = None if re.search(r"[xzXZ]", value) else int(value, 2)
                for n in ids[ident]:
                    changes[n].append((t, v))
        elif tok[0] in "01xzXZ" and tok[1:] in ids:            # a scalar value with its id
            for n in ids[tok[1:]]:
                changes[n].append((t, None if tok[0] in "xzXZ" else int(tok[0])))
    return {"timescale_s": scale, "signals": signals, "changes": changes, "end": t}


def waveform_json(path: Path, names: list[str] | None, max_points: int = 6000) -> dict:
    """The VCD in the shape of sim.waveform_json, drawn as steps: every change is a vertical edge."""
    v = read_vcd(path, names or None)
    sigs = v["signals"] if names else v["signals"][:8]
    times = sorted({t for s in sigs for t, _ in v["changes"][s["name"]]} | {v["end"]})
    xs: list[float] = []
    traces: dict[str, list] = {s["name"]: [] for s in sigs}
    cur = {s["name"]: None for s in sigs}
    pos = {s["name"]: 0 for s in sigs}
    for t in times:
        before = dict(cur)
        for s in sigs:
            ch = v["changes"][s["name"]]
            while pos[s["name"]] < len(ch) and ch[pos[s["name"]]][0] <= t:
                cur[s["name"]] = ch[pos[s["name"]]][1]
                pos[s["name"]] += 1
        if xs:                                                 # the edge: the old value up to t, then the new one
            xs.append(t * v["timescale_s"])
            for n in traces:
                traces[n].append(before[n])
        xs.append(t * v["timescale_s"])
        for n in traces:
            traces[n].append(cur[n])
        if len(xs) > max_points:
            break
    return {"plot": "rtl simulation", "title": path.parent.name, "complex": False,
            "x": {"name": "time", "unit": "s", "values": xs},
            "vectors": [{"name": s["name"], "type": f"{s['width']} bit"} for s in v["signals"]],
            "traces": {n: {"y": ys} for n, ys in traces.items()}, "points": len(xs)}
