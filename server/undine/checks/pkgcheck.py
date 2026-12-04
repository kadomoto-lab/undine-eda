"""The runs of `pkg check` (docs/design/packages.md, Publishing): the symbol check, the netlist, DRC with the manifest's
[checks], LVS and the exported cells' specs, on the package's tree at its tag, never on the working copy.

    exclusive(check_dir, label)   one `pkg check` of a name and version at a time (PkgCheckBusy for the second)
    scratch(src, tree, ...)       <project>/.undine/check/<name>-<version>/work/: a project made of the tree, its library
                                  named as the package, the publisher's PDK and the dependency versions it locks
    run(src, tree, cells, ...)    the runs, as data for checkreport.build: per cell the rows of its checks, the run's
                                  state, its own problems and warnings (checkreport.judge turns the rows into problems)
    waive(results, waivers, ...)  the [checks] waivers applied by rule name to every DRC checker of a cell

Where: the runs are jobs of a server that owns no job root (Server(job_root=False)): it takes no lock of the projects
root, so it runs whether `undine serve` runs or not, and its jobs end with it. The jobs stay in the scratch project's
runs/, kept across checks: a run on exactly the inputs of an earlier one (provenance key) is reused unless --fresh.

What runs, in three phases (so the load is predictable): the symbol check and the netlist of each exported cell; DRC
(the [checks] deck, default the PDK's first KLayout deck, with its options, plus Magic's drc(full) where the profile
says magic_drc, as changesets call a layout DRC clean) and KLayout LVS of each layout cell that is not checked inside
the cells that place it (a PCell variant Undine generated, or a layout-only cell another cell of the package places,
such as a macro's standard cells: checkreport.checked_inside), at most `jobs` at once; then the specs of each
exported cell, their simulations queued as any (UNDINE_SIM_JOBS, specs.PARALLEL). Limits: each KLayout or Magic
process 3 h (checks/verify.py), each ngspice run UNDINE_SIM_TIMEOUT, and the whole run `timeout_s`
(UNDINE_PKG_CHECK_TIMEOUT, default 6 h): past it what still runs is cancelled and the run is incomplete.
"""
from __future__ import annotations

import contextlib
import contextvars
import copy
import json
import os
import shutil
import stat
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from undine.store import cellpath
from undine.store.pkgsource import PackageSourceError

JOBS_ENV, TIMEOUT_ENV = "UNDINE_PKG_CHECK_JOBS", "UNDINE_PKG_CHECK_TIMEOUT"
TIMEOUT_S = 6 * 3600.0
WORK = "work"
LIBS = "libs"                   # the scratch project's library is work/libs/<package>/: no name clashes with runs/
POLL_S = 0.5
LOCKFILE = ".lock"
MAX_VIOLATIONS = 20
MAX_TEXT = 200


class PkgCheckBusy(PackageSourceError):
    """Another `pkg check` of this package version runs (it holds the check directory's lock)."""


class ScratchError(Exception):
    """The scratch project cannot be made: `check` names the report check the problem is under."""

    def __init__(self, check: str, message: str):
        super().__init__(message)
        self.check = check


def default_jobs() -> int:
    """DRC / LVS jobs at once: UNDINE_PKG_CHECK_JOBS, else half the cores, at most 4 (each KLayout run uses 2
    threads)."""
    try:
        n = int(os.environ.get(JOBS_ENV, ""))
        if n >= 1:
            return n
    except ValueError:
        pass
    return max(1, min(4, (os.cpu_count() or 2) // 2))


def default_timeout() -> float:
    """The whole run's wall time in seconds: UNDINE_PKG_CHECK_TIMEOUT, else 6 h (a value that is no positive number
    is ignored)."""
    try:
        t = float(os.environ.get(TIMEOUT_ENV, ""))
        if t > 0:
            return t
    except ValueError:
        pass
    return TIMEOUT_S


@dataclass
class Options:
    offline: bool = False
    fresh: bool = False                                   # no reuse of runs on the same inputs
    jobs: int = field(default_factory=default_jobs)       # DRC / LVS jobs at once
    timeout_s: float = field(default_factory=default_timeout)
    index_url: str | None = None                          # the index the package is for (default: the default index)
    progress: Callable[[str], None] = lambda s: None      # pkgcli prints to stderr


@dataclass
class Scratch:
    root: Path              # the check directory: the headless server's projects root
    name: str               # the project's name in it (WORK)
    path: Path              # root / name
    lib: str                # the library: the package's name
    deps: list[dict]        # [{name, package, version, tree}] as the scratch lock pins them

    @property
    def lib_path(self) -> Path:
        return self.path / LIBS / self.lib


def check_dir_of(src) -> Path:
    """<project>/.undine/check/<name>-<version>/: the report's directory, the scratch project's root."""
    from undine.store import checkreport
    return checkreport.check_dir(src)                    # refused when it, or the way to it, is a link


def jobs_dir_of(src) -> str:
    """Where the runs' jobs are, relative to the publisher's project (the report names them by id)."""
    m = src.manifest
    return f".undine/check/{m.name}-{m.version}/{WORK}/runs"


@contextlib.contextmanager
def exclusive(check_dir: Path, label: str):
    """Holds <check dir>/.lock: a second `pkg check` of the same name and version is refused at once (PkgCheckBusy),
    not queued behind the first (which may run for hours)."""
    import fcntl
    check_dir = Path(check_dir)
    check_dir.mkdir(parents=True, exist_ok=True)
    try:                                                 # a link there is not followed (ELOOP)
        fd = os.open(check_dir / LOCKFILE, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0),
                     0o644)
    except OSError as e:
        raise PkgCheckBusy(f"{check_dir / LOCKFILE} cannot be opened ({e.strerror}): remove it if it is a link, and "
                           "run pkg check again") from None
    f = os.fdopen(fd, "a")
    try:
        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise PkgCheckBusy(f"another pkg check of {label} is running ({check_dir}): wait for it to end") from None
        yield
    finally:
        f.close()


# ------------------------------------------------------------------ the scratch project


def _wipe(p: Path) -> None:
    """Removes a file or a directory tree, read-only directories (an installed dependency's) included."""
    def onerror(fn, path, _exc):
        with contextlib.suppress(OSError):
            os.chmod(os.path.dirname(path), stat.S_IRWXU)
            os.chmod(path, stat.S_IRWXU)
            fn(path)
    if p.is_symlink() or p.is_file():
        p.unlink()
    elif p.is_dir():
        shutil.rmtree(p, onerror=onerror)


def _copy_tree(files: dict, dest: Path) -> None:
    """The tree's files copied (never linked: no write in the scratch reaches the store) into `dest`, each object
    re-hashed first (cas.install's check)."""
    from undine.store import cas
    cas._check_files(files)
    bad = sorted(p for p, (_, hx) in files.items() if not cas.check_object(hx, repair_mode=True))
    if bad:
        raise cas.StoreError(f"{len(bad)} file(s) are missing or damaged in the store: {', '.join(bad[:5])}", bad)
    for path, (mode, hx) in files.items():
        dst = dest.joinpath(*path.split("/"))
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(cas.object_path(hx), dst)
        os.chmod(dst, 0o755 if mode == "100755" else 0o644)


def _dep_specs(src, lock: dict | None, index_url: str) -> tuple[dict, dict, list[str]]:
    """({local: project.json spec}, {local: lock entry}, [locals the lock cannot serve]) for the manifest's index
    dependencies: the publisher project's own spec and lock entry, verbatim, when its locked version is of the
    manifest's package and index and its requirement accepts it (what the layouts were drawn with; sync then installs
    it as locked, from the store); else a spec made from the manifest, which a resolution has to lock."""
    from undine.store import deps
    from undine.store import index as ix
    from undine.store import manifest as mf
    from undine.store.semver import Req, SemverError, Version
    m = src.manifest
    meta_libs = src.prj.library_specs()
    locked = (lock or {}).get("libraries") or {}
    specs, entries, unserved = {}, {}, []
    for local, d in m.dependencies.items():
        if not isinstance(d, mf.IndexDep):
            continue                                       # a git dependency: static's problem already
        try:
            url = ix.url_of(d.index, src.prj.meta) if d.index else index_url
            req = Req.parse(d.version)
        except (ix.IndexReadError, SemverError) as e:
            raise ScratchError("dependencies", f"{local}: {e}") from e
        spec, entry = meta_libs.get(local), locked.get(local)
        ok = isinstance(spec, dict) and deps.is_index_spec(spec) and isinstance(entry, dict) \
            and entry.get("package") == d.package and entry.get("index") == url
        if ok:
            try:
                ok = req.matches(Version.parse(entry.get("version")))
            except SemverError:
                ok = False
        if ok:
            specs[local], entries[local] = dict(spec), copy.deepcopy(entry)
        else:
            specs[local] = {"package": d.package, "version": d.version, "index": url}
            unserved.append(local)
    return specs, entries, unserved


def _closure(lock: dict, entries: dict) -> dict:
    """The `packages` table of the scratch lock: every entry of the publisher's lock (`lock`) that the direct entries
    `entries` reach through `deps`. One the publisher declares directly (its `libraries` table) becomes a packages
    entry installed under the names its requirers place it by and its package name, as lib remove leaves it."""
    from undine.store import resolve
    g = resolve.lock_graph(lock)
    direct = {g.direct[n] for n in entries if n in g.direct}
    seen, todo = set(), list(direct)
    while todo:
        id = todo.pop()
        if id not in seen:
            seen.add(id)
            todo += g.deps.get(id, {}).values()
    out: dict = {}
    for id in sorted(seen - direct):
        table, key = g.keys[id]
        e = copy.deepcopy(g.entries[id])
        if table == "packages":
            out[key] = e
            continue
        pkg = e.get("package")
        if not isinstance(pkg, str):
            continue
        placed = {n for r in seen for n, t in g.deps.get(r, {}).items() if t == id and r != id}
        out[pkg] = e | {"names": [n for n in g.names_of(id) if n == pkg or n in placed] or [pkg]}
    return out


def scratch(src, tree, check_dir: Path, *, offline: bool, index_url: str | None = None,
            progress: Callable[[str], None] = lambda s: None) -> Scratch:
    """<check dir>/work, made anew from `tree` (pkgsource.Tree) but for its runs/ (kept, for reuse): the library
    libs/<package name>/ (the names the schematics place), project.json with the publisher project's PDK, index
    nicknames and trust, and the manifest's dependencies at the versions the publisher project locks, with what they
    need in turn (_closure), installed from the store (no fetch). A dependency the lock cannot serve is resolved from the index and fetched, but not with `offline`:
    ScratchError then, as for a dependency that cannot be installed."""
    from undine.store import deps, gitsrc
    from undine.store import index as ix
    from undine.store.project import FORMAT, Project
    from undine.store import checkreport
    m = src.manifest
    try:                                                 # a link at work/ or runs/: refused before anything is listed
        checkreport.check_dir(src, None, WORK, "runs")
    except checkreport.CheckDirError as e:
        raise ScratchError("runs", str(e)) from None
    if Path(check_dir) != check_dir_of(src):
        raise ScratchError("runs", f"{check_dir} is not the check directory of {m.name} {m.version}")
    work = Path(check_dir) / WORK
    work.mkdir(parents=True, exist_ok=True)
    for p in work.iterdir():
        if p.name != "runs":
            _wipe(p)
    _copy_tree(tree.files, work / LIBS / m.name)
    url = index_url or ix.url_of(None, src.prj.meta)
    pub_lock = deps.read_lock(src.prj.path)
    specs, entries, unserved = _dep_specs(src, pub_lock, url)
    meta = {"name": WORK, "format": FORMAT, "pdk": src.prj.pdk.id if src.prj.pdk else src.prj.meta.get("pdk"),
            "libraries": {m.name: f"{LIBS}/{m.name}", **specs}}
    for key in ("indexes", "trusted"):
        if src.prj.meta.get(key):
            meta[key] = copy.deepcopy(src.prj.meta[key])
    (work / "project.json").write_text(json.dumps(meta, indent=2) + "\n")
    if pub_lock is not None:
        lock = copy.deepcopy(pub_lock)
        lock["libraries"] = entries
        lock.pop("packages", None)
        if entries and (pkgs := _closure(pub_lock, entries)):
            lock["packages"] = pkgs
        deps.write_lock(work, lock)
    prj = Project(work, src.prj.pdks)
    if specs:
        try:
            if unserved:
                if offline:
                    raise ScratchError("dependencies", f"{', '.join(unserved)}: the project locks no version that the "
                                       "manifest's requirement accepts from its index, and --offline fetches none: run "
                                       f"`python -m undine pkg update {src.prj.name}` in the project, or drop --offline")
                progress(f"dependencies: resolving {', '.join(unserved)} from the index")
                deps.relock(prj)
            deps.sync(prj, offline=offline or not unserved)
        except (deps.DepError, ix.IndexReadError, gitsrc.GitSourceError, OSError) as e:
            raise ScratchError("dependencies", f"the dependencies cannot be installed for the runs: {e}") from e
    lock = deps.read_lock(work) or {}
    got = [{"name": local, "package": e.get("package"), "version": e.get("version"), "tree": e.get("tree")}
           for local, e in sorted((lock.get("libraries") or {}).items()) if local in specs and isinstance(e, dict)]
    return Scratch(Path(check_dir), WORK, work, m.name, got)


# ------------------------------------------------------------------ waivers and rows (pure)


def waive(results: list[dict], waivers, cell: str, known: dict[str, set[str]] | None = None) -> dict:
    """The waivers of `cell` (manifest Waiver: cell, rules, reason) applied to its DRC `results` ([{checker,
    categories: {rule: count}}]) by exact rule name on every checker: a KLayout category name (m1.1) or a Magic rule id
    (met1.1), so a waiver lists the name of each. `known`: {checker: every rule it has} (KLayout's deck; Magic reports
    only the rules it hit). Returns {total, counted (not waived), waived: [{rule, reason, count, counts: {checker: n},
    matched}], violations: [{checker, rule, count}] (not waived, most first, at most MAX_VIOLATIONS), unmatched: [rule],
    unmatched_why: {rule: why}}."""
    known = known or {}
    rules: dict[str, str] = {}
    for w in waivers:
        if w.cell == cell:
            for rule in w.rules:
                rules.setdefault(rule, w.reason)
    total = counted = 0
    counts: dict[str, dict[str, int]] = {rule: {} for rule in rules}
    violations = []
    for res in results:
        for rule, n in (res.get("categories") or {}).items():
            total += n
            if rule in rules:
                if n:
                    counts[rule][res["checker"]] = counts[rule].get(res["checker"], 0) + n
            elif n:
                counted += n
                violations.append({"checker": res["checker"], "rule": rule, "count": n})
    violations.sort(key=lambda v: (-v["count"], v["checker"], v["rule"]))
    waived, unmatched, why = [], [], {}
    for rule, reason in rules.items():
        n = sum(counts[rule].values())
        waived.append({"rule": rule, "reason": reason, "count": n, "counts": counts[rule], "matched": n > 0})
        if not n:
            unmatched.append(rule)
            parts = []
            for res in results:
                c = res["checker"]
                if c == "magic":
                    parts.append("magic: not reported (0 hits or no such rule)")
                elif c in known and rule not in known[c]:
                    parts.append(f"{c}: no such rule in {res.get('deck') or 'its deck'}")
                else:
                    parts.append(f"{c}: 0")
            why[rule] = "; ".join(parts) or "no DRC ran"
    return {"total": total, "counted": counted, "waived": waived, "violations": violations[:MAX_VIOLATIONS],
            "unmatched": unmatched, "unmatched_why": why}


def spec_entry(probes: list[dict], summary: list[dict], res: dict, errors: dict[str, str] | None = None) -> dict:
    """The specs entry of a cell from specs.summarize's rows and specs.run's result: per spec its status, worst value
    and margin, where (worst_at), how many points met it, its jobs and stand-ins; `errors` ({spec id: why}) for specs
    that could not run. Passed when every spec is met."""
    errors = errors or {}
    runs: dict[str, list[str]] = {}
    for row in res.get("rows") or []:
        for sid, r in (row.get("results") or {}).items():
            if r.get("job") and r["job"] not in runs.setdefault(sid, []):
                runs[sid].append(r["job"])
    by_id = {s["id"]: s for s in summary}
    results = []
    for p in probes:
        s = by_id.get(p["id"])
        row = {"id": p["id"], "measure": p.get("measure"), "min": p.get("min"), "max": p.get("max"),
               "testbench": f"{p['lib']}/{p['testbench']}" if p.get("testbench") else None}
        if p["id"] in errors or s is None:
            row.update({"status": "error", "value": None, "margin": None, "worst_at": None, "points_met": None,
                        "runs": [], "error": errors.get(p["id"], "not run")})
        else:
            row.update({"status": s["status"], "value": s.get("worst"), "margin": s.get("margin"),
                        "worst_at": s.get("worst_at"), "points_met": s.get("points_met"),
                        "runs": runs.get(p["id"], [])})
            if s.get("why"):
                row["error"] = _short(s["why"])
            if s.get("substitute"):
                row["substitute"] = s["substitute"]
            if s.get("not_measured_at"):
                row["not_measured_at"] = s["not_measured_at"]
        results.append(row)
    done = all(r["status"] != "error" for r in results)
    return {"state": "done" if done else "error", "applies": True,
            "passed": done and all(r["status"] == "met" for r in results), "results": results,
            **({} if done else {"error": _short("; ".join(f"spec {r['id']}: {r['error']}" for r in results
                                                          if r["status"] == "error"), MAX_TEXT * 2)})}


_SUBS: contextvars.ContextVar[list] = contextvars.ContextVar("pkgcheck_subs", default=[])


def _short(s, limit: int = MAX_TEXT) -> str:
    """A message cut to `limit` characters, the machine's paths replaced first (checkreport._path_subs, as run()
    sets them): a cut inside a path would leave a part the report's own scrub no longer matches."""
    from undine.store import checkreport
    s = checkreport._scrub(str(s), _SUBS.get())
    return s if len(s) <= limit else s[: limit - 3] + "..."


def _na(why: str, **more) -> dict:
    return {"state": "not_run", "applies": False, "why": why, "passed": True, **more}


# ------------------------------------------------------------------ the runs


class _Run:
    """One `pkg check` run: the headless server on the scratch project, the deadline, what it found."""

    def __init__(self, src, sc: Scratch, cells: dict, opts: Options):
        from undine.server.api import Server
        self.src, self.sc, self.cells, self.opts = src, sc, cells, opts
        self.m = src.manifest
        self.srv = Server(sc.root, src.prj.pdks, [], llm_policy="none", job_root=False)
        self.prj = self.srv.project(sc.name)
        self.pdk = self.prj.pdk
        self.deadline = time.time() + opts.timeout_s
        self.problems: list[dict] = []
        self.warnings: list[dict] = []
        self.new = self.reused = 0
        self.late: list[str] = []                       # what the deadline cut
        self.out: dict[str, dict] = {c: {} for c in cells}

    def problem(self, check: str, message: str, cell: str | None = None) -> None:
        self.problems.append({"check": check, **({"cell": cell} if cell else {}), "message": message})

    def warn(self, check: str, message: str, cell: str | None = None) -> None:
        self.warnings.append({"check": check, **({"cell": cell} if cell else {}), "message": message})

    def left(self) -> float:
        return self.deadline - time.time()

    def wait(self, job, what: str) -> dict:
        """The job's status once it is no longer queued or running, or at the deadline (then cancelled)."""
        while True:
            st = job.status()
            if st.get("state") not in ("queued", "running"):
                return st
            if self.left() <= 0:
                self.cancel(job, what)
                return job.status()
            time.sleep(POLL_S)

    def cancel(self, job, what: str) -> None:
        """Stops a job the deadline cut (`what`: the check, for the run's why)."""
        why = f"pkg check --timeout: the run took longer than {self.opts.timeout_s:g} s"
        with contextlib.suppress(Exception):
            self.srv.jobs.cancel(job, why, state="cancelled")
        self.late.append(what)

    # -------------------------------------------------------------- phase A: symbol and netlist

    def symbol(self, cell: str, e: dict) -> dict:
        from undine.design import intent as intentmod
        from undine.schematics import symbolcheck, symedit, xschem
        views = e["views"]
        if not e["exported"]:
            return _na("not exported")
        if e.get("testbench"):
            return _na("a testbench: no symbol needed")
        if "symbol" not in views:
            return _na("no symbol" if "schematic" in views else "no schematic or symbol")
        if "schematic" not in views:
            return _na("no schematic: the symbol is checked against the schematic's ports")
        lib = self.sc.lib
        job, reused = None, False
        try:
            snap = symbolcheck.capture(self.prj, lib, cell)
            job = None if self.opts.fresh else self.srv.reusable(self.sc.name, snap["inputs"])
            if job is not None and (job.status().get("state") != "done"
                                    or job.status().get("kind") != "symbol-check"):
                job = None
            reused = job is not None
            job = job or self.srv.start_symbol_check(self.sc.name, lib, cell)
            st = self.wait(job, f"symbol {cell}")
            if st.get("state") != "done":
                raise RuntimeError(st.get("error") or f"the symbol check ended {st.get('state')}")
            res = symbolcheck.result(job)
        except Exception as ex:
            return {"state": "error", "applies": True, "passed": False, "job": getattr(job, "id", None),
                    "reused": reused, "problems": [], "warnings": [], "error": _short(ex)}
        self.count(reused)
        warnings = []
        d = self.sc.lib_path
        try:
            have = symedit.pin_sides(xschem.parse(cellpath.cell_file(d, cell, ".sym").read_text(errors="replace")))
            ports = intentmod.load(intentmod.path_of(d, cell)).get("ports") or {}
            for n, p in sorted(ports.items()):
                want = p.get("side") if isinstance(p, dict) else None
                if want in xschem.SIDES and have.get(n) and have[n] != want:
                    warnings.append(f"pin {n} is on side {have[n]} of the symbol, the intent says {want}")
        except Exception:
            pass
        return {"state": "done", "applies": True, "passed": bool(res.get("match")), "job": job.id, "reused": reused,
                "problems": [{"code": i.get("code"), "message": _short(i.get("message"))} for i in res.get("issues", [])],
                "warnings": warnings}

    def netlist(self, cell: str, e: dict) -> dict:
        from undine.schematics import schematic, xschem
        if not e["exported"]:
            return _na("not exported")
        if "schematic" not in e["views"]:
            return _na("no schematic")
        if e.get("testbench"):
            return _na("a testbench: its specs run it")
        lib = self.sc.lib
        try:
            res = schematic.spice(self.prj.library(lib).cell_path(cell, ".sch"),
                                  xschem.SymbolResolver(self.prj.symbol_paths()),
                                  self.srv.model_env(self.prj), top_subckt=True, top_name=cell)
            more = self.srv.netlist_view(self.sc.name, lib, cell).get("warnings") or []
        except Exception as ex:
            return {"state": "error", "applies": True, "passed": False, "warnings": [], "error": _short(ex)}
        warnings = list(dict.fromkeys(_short(w) for w in [*res.warnings, *more]))
        return {"state": "done", "applies": True, "passed": True, "warnings": warnings}

    # -------------------------------------------------------------- phase B: DRC and LVS

    def layouts(self) -> tuple[list[str], dict[str, str]]:
        """(the layout cells to check alone, those checked inside the cells that place them with why: the generated
        PCell variants and the layout-only cells another cell places, checkreport.checked_inside), and a warning for
        the unused generated cells."""
        from undine.layouts import sdl
        cells = [c for c, e in self.cells.items() if "layout" in e["views"]]
        if not cells:
            return [], {}
        from undine.design import intent as intentmod
        from undine.store import checkreport
        db = self.srv.db(self.sc.name, self.sc.lib)
        with db.lock:
            inside = checkreport.checked_inside(
                db.layout, {c: e["views"] for c, e in self.cells.items()}, self.m,
                lambda c: intentmod.path_of(self.sc.lib_path, c).is_file())
            unused = sdl.unused_generated(db.layout)
            here = {c for c in cells if db.layout.cell(c) is not None}
        if unused:
            self.warn("layout", f"unused generated cells {', '.join(unused[:10])}"
                                + (f" and {len(unused) - 10} more" if len(unused) > 10 else "")
                                + ": delete_unused_cells takes them out")
        return [c for c in cells if c in here and c not in inside], inside

    def deck(self) -> tuple[str | None, dict, str | None]:
        """(the DRC deck, its options, why DRC cannot run) of [checks], and a warning per switch turned off."""
        from undine.checks import verify
        from undine.pdks import pdkprofile
        decks = verify.decks(self.pdk)
        ch = self.m.checks
        options = dict(ch.options) if ch else {}
        if not decks["drc"]:
            return None, options, f"the PDK {self.pdk.id} has no KLayout DRC deck"
        deck = (ch.deck if ch else None) or decks["drc"][0]
        if deck not in decks["drc"]:
            extra = " (an extra, chip-level deck: a package's DRC is a main deck)" if deck in decks["extra"] else ""
            return deck, options, (f"checks.drc.deck: {deck} is not a main DRC deck of {self.pdk.id}{extra}; it has "
                                   f"{', '.join(decks['drc'])}")
        for k in pdkprofile.SWITCHES:
            if options.get(k) is False:
                self.warn("drc", f"DRC ran with {k} off ([checks] drc.options): those rules were not checked")
        return deck, options, None

    def layout_checks(self, todo: list[str]) -> None:
        from undine import tools
        from undine.checks import verify
        decks = verify.decks(self.pdk)
        deck, options, bad_deck = self.deck()
        klayout = bool(tools.find("klayout"))
        magic_needed = bool(self.pdk.profile.magic_drc)
        slots: list[dict] = []
        for cell in todo:
            sch = "schematic" in self.cells[cell]["views"]
            ks = {"cell": cell, "kind": "drc", "checker": "klayout", "deck": deck}
            if bad_deck or not klayout:
                ks["error"] = bad_deck or "KLayout is not installed (`pixi install` installs it)"
            else:
                ks["prepare"] = lambda c=cell: self.srv.prepare_drc(self.sc.name, self.sc.lib, c, deck, options)
            slots.append(ks)
            if magic_needed:
                ms = {"cell": cell, "kind": "drc", "checker": "magic", "deck": "magic drc(full)"}
                if not decks["magic"]:
                    ms["error"] = ("Magic is not installed (sign-off needs Magic DRC on this PDK: `pixi install` "
                                   "installs it)")
                else:
                    ms["prepare"] = lambda c=cell: self.srv.prepare_magic_drc(self.sc.name, self.sc.lib, c)
                slots.append(ms)
            if sch:
                ls = {"cell": cell, "kind": "lvs", "checker": "klayout", "deck": (decks["lvs"] or [None])[0]}
                if not decks["lvs"] or not klayout:
                    ls["error"] = (f"the PDK {self.pdk.id} has no KLayout LVS deck" if not decks["lvs"]
                                   else "KLayout is not installed (`pixi install` installs it)")
                else:
                    ls["prepare"] = lambda c=cell: self.srv.prepare_lvs(self.sc.name, self.sc.lib, c)
                slots.append(ls)
        self.pool(slots)
        for cell in todo:
            mine = [s for s in slots if s["cell"] == cell]
            self.out[cell]["drc"] = self.drc_row(cell, [s for s in mine if s["kind"] == "drc"], deck, options)
            lv = [s for s in mine if s["kind"] == "lvs"]
            self.out[cell]["lvs"] = self.lvs_row(lv[0]) if lv else _na("no schematic", deck=None, job=None,
                                                                         match=None)

    def launch(self, s: dict) -> None:
        """Prepares and launches one slot (or takes the job that ran on the same inputs), as a changeset's checks
        do; a refusal (a trust gate, a missing cell, a tool) is the slot's error."""
        try:
            run = s.pop("prepare")()
            job = None if self.opts.fresh else self.srv.reusable(self.sc.name, run.inputs)
            if job is not None and (job.status().get("inputs") != run.inputs
                                    or job.status().get("state") not in ("done", "queued", "running")):
                job = None
            s["reused"] = job is not None
            s["job"] = job or run.launch()
        except Exception as ex:
            s["error"] = self.refusal(ex)
            return
        self.count(s["reused"])
        label = f"{s['checker']} {s['deck']}" if s["checker"] == "klayout" else "magic"
        self.opts.progress(f"{s['kind']} {s['cell']} ({label}): job {s['job'].id}" + " (reused)" * s["reused"])

    def refusal(self, ex: Exception) -> str:
        """A run's error: the exception's text, and for the trust gate's refusal how to trust the dependency."""
        from undine.store import trust
        msg = _short(str(ex).strip("'\""))
        if isinstance(ex, trust.UntrustedContent):
            msg += (f" (trust it in the project with `python -m undine lib trust {self.src.prj.name} "
                    f"{ex.name}`, or drop the dependency)")
        return msg

    def pool(self, slots: list[dict]) -> None:
        """Runs the slots, at most opts.jobs queued or running at once, until each ended or the deadline cut it."""
        todo = [s for s in slots if "prepare" in s]
        active: list[dict] = []
        while todo or active:
            for s in list(active):
                if s["job"].status().get("state") not in ("queued", "running"):
                    active.remove(s)
            while todo and len(active) < max(1, self.opts.jobs) and self.left() > 0:
                s = todo.pop(0)
                self.launch(s)
                if "job" in s and s["job"].status().get("state") in ("queued", "running"):
                    active.append(s)
            if self.left() <= 0:
                for s in active:
                    self.cancel(s["job"], f"{s['kind']} {s['cell']} ({s['checker']})")
                for s in todo:
                    s.pop("prepare", None)
                    s["error"] = f"not started: pkg check --timeout ({self.opts.timeout_s:g} s) was reached"
                    self.late.append(f"{s['kind']} {s['cell']} ({s['checker']})")
                return
            if active:
                time.sleep(POLL_S)

    def drc_row(self, cell: str, slots: list[dict], deck, options: dict) -> dict:
        from undine.checks import verify
        checkers, results, known = [], [], {}
        for s in slots:
            row = {"checker": s["checker"], "deck": s["deck"], "job": None, "reused": bool(s.get("reused")),
                   "total": None, "counted": None, "passed": False}
            if "job" in s:
                st = s["job"].status()
                row["job"] = s["job"].id
                row["state"] = "done" if st.get("state") == "done" else "error"
                if st.get("state") != "done":
                    row["error"] = _short(st.get("error") or f"the run ended {st.get('state')} (job {s['job'].id})")
                else:
                    try:
                        if s["checker"] == "klayout":
                            cats = verify.drc_counts(s["job"].path / "result.lyrdb")
                            known["klayout"] = set(cats)
                        else:
                            cats = {}
                            for c in (st.get("summary") or {}).get("categories") or []:
                                cats[c["name"]] = cats.get(c["name"], 0) + int(c["count"])
                        results.append({"checker": s["checker"], "deck": s["deck"], "categories": cats})
                    except Exception as ex:
                        row.update({"state": "error", "error": _short(f"its report cannot be read: {ex}")})
            else:
                row.update({"state": "error", "error": s.get("error", "not run")})
            checkers.append(row)
        w = waive(results, self.m.checks.waive if self.m.checks else (), cell, known)
        for row in checkers:
            mine = next((x for x in results if x["checker"] == row["checker"]), None)
            if row["state"] == "done" and mine is not None:
                one = waive([mine], self.m.checks.waive if self.m.checks else (), cell, known)
                row.update({"total": one["total"], "counted": one["counted"], "passed": one["counted"] == 0})
        done = all(r["state"] == "done" for r in checkers)
        warnings = [f"checks.waive: {cell}: {rule} matched no violation ({w['unmatched_why'][rule]}): remove it"
                    for rule in w["unmatched"]] if done else []
        kl = next((r for r in checkers if r["checker"] == "klayout"), {})
        return {"state": "done" if done else "error", "applies": True, "deck": deck, "options": options,
                "passed": done and w["counted"] == 0, "total": w["total"] if done else None,
                "counted": w["counted"] if done else None,
                "waived": [{k: x[k] for k in ("rule", "reason", "count", "counts", "matched")} for x in w["waived"]],
                "violations": w["violations"], "checkers": checkers, "job": kl.get("job"),
                "reused": kl.get("reused", False), "warnings": warnings,
                **({} if done else {"error": "; ".join(f"{r['checker']}: {r['error']}" for r in checkers
                                                       if r.get("error"))})}

    def lvs_row(self, s: dict) -> dict:
        from undine.checks import verify
        row = {"state": "error", "applies": True, "deck": s["deck"], "job": None, "reused": bool(s.get("reused")),
               "match": None, "passed": False, "errors": [], "circuits_bad": 0, "erc": None, "warnings": []}
        if "job" not in s:
            return {**row, "error": s.get("error", "not run")}
        job = s["job"]
        st = job.status()
        row["job"] = job.id
        if st.get("state") != "done":
            return {**row, "error": _short(st.get("error") or f"the run ended {st.get('state')} (job {job.id})")}
        summ = st.get("summary") or {}
        errors = [_short(x) for x in [*(summ.get("pin_errors") or []), *(summ.get("param_errors") or [])]][:10]
        if summ.get("error"):
            errors.insert(0, _short(summ["error"]))
        erc = st.get("erc")
        if erc is None:                                    # an LVS run made before its ERC was (changeset._erc)
            taps = verify.tap_layers(self.pdk.profile)
            if taps and (job.path / "result.lvsdb").is_file():
                erc = job.set(erc=verify.erc(job.path, taps)).get("erc")
        e = None
        if isinstance(erc, dict) and not erc.get("error"):
            found = erc.get("findings") or []
            n = len(found) + int(erc.get("more", 0) or 0)
            e = {"warnings": n, "findings": [_short(f"{f.get('instance')} {f.get('terminal')} ({f.get('net')}) "
                                                    f"against the {f.get('tap_net')} tap") for f in found[:10]]}
            if n:
                row["warnings"].append(f"ERC: {n} body tap{'s' * (n != 1)} abut a source / drain of another net: "
                                       + "; ".join(e["findings"][:4]))
        match = bool(summ.get("match"))
        return {**row, "state": "done", "match": match, "passed": match, "errors": errors, "erc": e,
                "circuits_bad": sum(1 for c in summ.get("circuits") or [] if c.get("status") != "Match")}

    # -------------------------------------------------------------- phase C: specs

    def specs(self, cell: str, e: dict) -> dict:
        from undine.simulation import specs as specsmod
        if not e["exported"]:
            return _na("not exported", results=[])
        if "schematic" not in e["views"] and "symbol" not in e["views"]:
            return _na("no schematic", results=[])
        try:
            probes = specsmod.cell_probes(self.srv, self.sc.name, self.sc.lib, cell)
        except (specsmod.SpecError, KeyError, ValueError) as ex:
            return {"state": "error", "applies": True, "passed": False, "results": [],
                    "error": _short(str(ex).strip("'\""))}
        if not probes:
            return _na("no specs in its intent", results=[])
        errors: dict[str, str] = {}
        for p in probes:
            if p["lib"] == self.src.lib.name:              # the publisher's library name: the package's here
                p["lib"] = self.sc.lib
            if p["testbench"] and p["lib"] != self.sc.lib:
                errors[p["id"]] = (f"its testbench {p['lib']}/{p['testbench']} is not in the package: a spec is the "
                                   f"contract and runs from the published files (name it {self.sc.lib}/"
                                   f"{p['testbench']} and include it)")
            elif p["testbench"] and p["testbench"] not in self.cells:
                errors[p["id"]] = (f"its testbench {self.sc.lib}/{p['testbench']} is not in the package's files: "
                                   "add it to [files].include")
        runnable = [p for p in probes if p["id"] not in errors]
        summary: list[dict] = []
        res: dict = {"rows": []}
        todo = self.batches(runnable, errors)
        while todo:
            batch = todo.pop(0)
            if self.left() <= 0:
                for p in batch:
                    errors[p["id"]] = f"not run: pkg check --timeout ({self.opts.timeout_s:g} s) was reached"
                self.late.append(f"specs {cell}")
                continue
            try:
                plan = specsmod.plan(batch, None, None, None, cell)
                got = specsmod.run(self.srv, self.sc.name, batch, plan["points"], max(0.0, self.left()),
                                   at=plan["at"], fresh=self.opts.fresh)
            except PermissionError as ex:                  # trust.UntrustedContent: one testbench refused
                groups: dict[tuple, list[dict]] = {}
                for p in batch:
                    groups.setdefault(specsmod._gkey(p), []).append(p)
                if len(groups) > 1:                        # each testbench on its own: only the refused one fails
                    todo[:0] = list(groups.values())
                    continue
                for p in batch:
                    errors[p["id"]] = self.refusal(ex)
                continue
            except (specsmod.SpecError, ValueError, KeyError, RuntimeError) as ex:
                for p in batch:
                    errors[p["id"]] = _short(str(ex).strip("'\""))
                continue
            for pend in got.get("pending") or []:
                if pend.get("job"):
                    with contextlib.suppress(KeyError):
                        self.cancel(self.srv.jobs.get(self.prj.path, pend["job"]), f"specs {cell}")
                else:
                    self.late.append(f"specs {cell}")
            runs = specsmod.runs_summary(got)
            self.new += runs["new"]
            self.reused += runs["reused"]
            summary += specsmod.summarize(batch, got)
            res["rows"] += got["rows"]
            self.opts.progress(f"specs {cell}: {len(batch)} spec(s), {runs['new']} run(s) new, {runs['reused']} "
                               "reused")
        return spec_entry(probes, summary, res, errors)

    @staticmethod
    def batches(probes: list[dict], errors: dict[str, str]) -> list[list[dict]]:
        """The specs in one specs.run call when their simulations fit in MAX_JOBS, else one call per testbench group;
        a group still too large is an error of its specs."""
        from undine.simulation import specs as specsmod
        if not probes:
            return []

        def size(ps: list[dict]) -> int:
            plan = specsmod.plan(ps, None, None, None, "")
            return len(specsmod._tasks(ps, plan["points"], plan["at"]))
        try:
            if size(probes) <= specsmod.MAX_JOBS:
                return [probes]
        except specsmod.SpecError:
            pass
        groups: dict[tuple, list[dict]] = {}
        for p in probes:
            groups.setdefault(specsmod._gkey(p), []).append(p)
        out = []
        for ps in groups.values():
            try:
                n = size(ps)
            except specsmod.SpecError as ex:
                for p in ps:
                    errors[p["id"]] = _short(ex)
                continue
            if n > specsmod.MAX_JOBS:
                for p in ps:
                    errors[p["id"]] = (f"{n} simulations, more than the {specsmod.MAX_JOBS} one check runs: split the "
                                       "spec's corners or temps")
                continue
            out.append(ps)
        return out

    def count(self, reused: bool) -> None:
        if reused:
            self.reused += 1
        else:
            self.new += 1

    # -------------------------------------------------------------- all of it

    def go(self) -> None:
        from undine.store import checkreport
        layout_cells, inside = self.layouts()
        for cell, e in self.cells.items():
            o = self.out[cell]
            if cell in inside:
                why = inside[cell]
                o.update({"generated": why == checkreport.GENERATED_WHY, "placed": why == checkreport.PLACED_WHY,
                          "symbol": _na(why), "netlist": _na(why),
                          "drc": _na(why, deck=None, job=None, waived=checkreport.waivers(self.m, cell)), "lvs": _na(why, deck=None, job=None, match=None),
                          "specs": _na(why, results=[])})
                if self.m.exports is None:
                    o["exported"] = False
                continue
            o["generated"] = o["placed"] = False
            o["symbol"] = self.symbol(cell, e)
            o["netlist"] = self.netlist(cell, e)
            if "layout" not in e["views"]:
                o["drc"] = _na("no layout", deck=None, job=None)
                o["lvs"] = _na("no layout", deck=None, job=None, match=None)
        self.opts.progress(f"symbols and netlists checked; DRC and LVS of {len(layout_cells)} layout cell(s)")
        if layout_cells:
            self.layout_checks(layout_cells)
        for cell, e in self.cells.items():
            o = self.out[cell]
            if "drc" not in o:                             # a .oas whose cell the library's layout does not have
                why = (f"the library's layout has no cell {cell} (its {cellpath.cell_rel(cell, '.oas')} holds "
                       "another top cell?)")
                o["drc"] = {"state": "error", "applies": True, "passed": False, "deck": None, "job": None,
                            "checkers": [], "waived": [], "violations": [], "total": None, "counted": None,
                            "error": why}
                o["lvs"] = {"state": "error", "applies": True, "passed": False, "deck": None, "job": None,
                            "match": None, "errors": [], "error": why} if "schematic" in e["views"] else \
                    _na("no schematic", deck=None, job=None, match=None)
        for cell, e in self.cells.items():
            if cell not in inside:
                self.out[cell]["specs"] = self.specs(cell, e)


def _pdk_state(src, pdk, problems: list[dict], warnings: list[dict], progress) -> str:
    """Checks the installed PDK's tree against the publisher's lock (pin.verify): modified or another version is a
    problem, a lock that pins no tree (format 1) a warning."""
    from undine.pdks import pin
    from undine.store import deps
    try:
        lp = deps.lock_pdk(deps.read_lock(src.prj.path) or {})
    except deps.DepError as e:
        warnings.append({"check": "pdk", "message": f"the PDK's tree is not checked against undine.lock: {e}"})
        return "unchecked"
    try:
        if isinstance(lp, dict) and isinstance(lp.get("tree"), dict):
            progress(f"pdk: hashing {pdk.id} against undine.lock (a minute the first time)")
        v = pin.verify(pdk, lp)
    except pin.PinError as e:
        warnings.append({"check": "pdk", "message": f"the PDK's tree is not checked against undine.lock: {e}"})
        return "unchecked"
    if v["state"] == "modified":
        parts = ", ".join(c["part"] for c in v["changed"][:5])
        problems.append({"check": "pdk", "message": f"the installed PDK differs from undine.lock in {parts}: the runs "
                                                    "would not be on built_with: reinstall it (`python -m undine pdk "
                                                    f"fetch {src.prj.name}`)"})
    elif v["state"] == "other version":
        problems.append({"check": "pdk", "message": f"the installed PDK {pdk.id} is not the one undine.lock pins "
                                                    f"({lp.get('id')}): set the project's PDK to it"})
    return v["state"]


def run(src, tree, cells: dict, static_problems: list[dict], opts: Options) -> dict:
    """The runs of `pkg check` on the package `src` at `tree` (pkgsource.Tree), for checkreport.build. `cells`: the
    static per-cell entries (views, exported, testbench); `static_problems`: the report's problems so far (a PDK
    problem means nothing runs). Returns {state: done | incomplete | not_run, why?, started, seconds, jobs_dir, new,
    reused, parallel, timeout_s, pdk, deps, cells: {cell: its rows}, problems, warnings, scratch}. Ctrl-C
    (KeyboardInterrupt) goes through, after the jobs are stopped."""
    from undine.store import checkreport
    t0 = time.time()
    token = _SUBS.set(checkreport._path_subs(src))
    try:
        return _run(src, tree, cells, static_problems, opts, t0)
    finally:
        _SUBS.reset(token)


def _halted(jobs) -> None:
    """Returns once every process a cancel is stopping (Jobs.halting: each in a thread of its own, SIGTERM, then
    SIGKILL) is gone, so that no KLayout, Magic or ngspice of the run outlives pkg check's return; at most three
    sim.STOP_GRACE_S (stop's own bound, twice, and a margin)."""
    from undine.simulation import sim
    end = time.monotonic() + 3 * sim.STOP_GRACE_S
    while time.monotonic() < end:
        with jobs.lock:
            if not jobs.halting:
                return
        time.sleep(0.05)


def _run(src, tree, cells: dict, static_problems: list[dict], opts: Options, t0: float) -> dict:
    m = src.manifest
    base = {"started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t0)), "jobs_dir": jobs_dir_of(src),
            "new": 0, "reused": 0, "parallel": {"layout": opts.jobs, "simulations": None},
            "timeout_s": opts.timeout_s, "deps": [], "cells": {}, "problems": [], "warnings": [], "scratch": None}

    def not_run(check: str, why: str, **more) -> dict:
        return {**base, **more, "state": "not_run", "why": why, "seconds": round(time.time() - t0, 1),
                "problems": [*more.get("problems", []), {"check": check, "message": why}]}
    pdk = src.prj.pdk
    pid = (m.pdk.variants[0] + "@" + m.pdk.built_with[:12]) if m.pdk and m.pdk.variants and m.pdk.built_with \
        else (src.prj.meta.get("pdk") or "of the project")
    base["pdk"] = {"id": pdk.id if pdk else pid, "commit": getattr(pdk, "commit", None), "state": None}
    if tree is None:
        return not_run("runs", "the runs need the package's tree, which could not be read (see the files problem)")
    if pdk is None:
        return not_run("runs", f"the PDK {pid} is not installed here: `python -m undine pdk fetch {src.prj.name}` "
                               "installs it (or give --no-run for the checks that need none)")
    if any(p["check"] == "pdk" for p in static_problems):
        return not_run("runs", "the project's PDK is not the one the package names (see the pdk problem): the runs "
                               "would not be on built_with")
    problems: list[dict] = []
    warnings: list[dict] = []
    base["pdk"]["state"] = _pdk_state(src, pdk, problems, warnings, opts.progress)
    if problems:
        return not_run("runs", "the runs would not be on the PDK undine.lock pins (see the pdk problem)",
                       problems=problems, warnings=warnings)
    try:
        sc = scratch(src, tree, check_dir_of(src), offline=opts.offline, index_url=opts.index_url,
                     progress=opts.progress)
    except ScratchError as e:
        return not_run("runs", "the check's project could not be made (see the problem before)",
                       problems=[*problems, {"check": e.check, "message": str(e)}], warnings=warnings)
    except Exception as e:                       # the store, the disk: the report says it rather than nothing
        return not_run("runs", f"the check's project could not be made: {_short(e)}", warnings=warnings)
    from undine.simulation import sim
    base.update({"scratch": sc, "deps": sc.deps})
    base["parallel"]["simulations"] = sim.job_limit()
    r = None
    try:
        r = _Run(src, sc, cells, opts)
        r.go()
    finally:
        if r is not None:
            r.srv.jobs.shutdown(stop_jobs=True)
            _halted(r.srv.jobs)
    state = "incomplete" if r.late else "done"
    return {**base, "state": state,
            **({"why": f"pkg check --timeout ({opts.timeout_s:g} s) was reached: "
                       f"{', '.join(dict.fromkeys(r.late))[:MAX_TEXT]}"} if r.late else {}),
            "seconds": round(time.time() - t0, 1), "new": r.new, "reused": r.reused, "cells": r.out,
            "problems": [*problems, *r.problems], "warnings": [*warnings, *r.warnings]}
