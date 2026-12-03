"""The check report, undine-check.json (docs/design/packages.md, Publishing): what `pkg check` found for one package
version, bound to the commit and tree it ran on. `pkg publish` links it from the index line by URL and SHA-256, and
the index CI verifies it there.

    build(src, ..., runs=...)    the report: the checks that need no PDK (static), the runs (checks/pkgcheck.py: the
                                 symbol check, netlist, DRC with [checks], LVS and specs on the tag's tree) or, with
                                 runs None (--no-run), the runs marked not_run; then judge
    static(src, tag, commit)     licence, file sizes, LFS, dependencies (no git ones; solved from the index), the PDK
                                 commit, the local names the schematics place, internal cells placed, the code blocks
                                 and RTL listed with what the trust rule would refuse, testbenches, and specs of the
                                 library's intents that the tree lacks
    judge(r, cells, ran)         the passing rule, in one place: each cell's problems and warnings from its entries
    write(path, report)          the bytes written, and their SHA-256
    verify(data, line, sha256)   the problems publish and the index CI share: another SHA-256, another package,
                                 version, commit or tree than the line's, a format this Undine does not know, a report
                                 that does not pass
    summary(report, check, ...)  the Markdown `pkg publish` puts in the index pull request: the package, the link to
                                 the report with its SHA-256, per cell DRC / LVS / specs, waivers, semver, flagged code

Format 1, every path relative to the package (the report is published: no absolute path, no user name, no URL
user or password; build() replaces them, see _path_subs and public_url):

    {"format": 1, "kind": "undine-check", "created": "2026-11-22T10:00:00Z",
     "package": {name, version, repository, subdir, tag, commit, tree},
     "pdk": {family, variants, built_with, project},       project: the commit the checks ran on (the project's PDK)
     "tools": {...},                                        as the lock's tools (tools.tools_record)
     "publisher_project": {name, lib, jobs_dir},            jobs_dir: where the runs' jobs are, below the project
     "files": {count, bytes, limit, largest: {path, bytes}, over: [{path, bytes}]},
     "license": {expression, ok, ids},
     "dependencies": [{name, package, req, index, resolved, problem, checked_with?: {version, tree}}],
     "cells": {"<cell>": {exported, views: [...], testbench, generated, placed (both null when the layouts cannot be
               read; checked_inside: a PCell variant, a layout cell another cell places, checked inside its parents),
               symbol:  {state, applies, why?, passed, job, reused, problems: [{code, message}], warnings, error?},
               netlist: {state, applies, why?, passed, warnings, error?},
               drc:     {state, applies, why?, deck, options, passed, total, counted (not waived), job (KLayout's),
                         reused, waived: [{rule, reason, count, counts: {checker: n}, matched}],
                         violations: [{checker, rule, count}] (not waived, at most 20),
                         checkers: [{checker: klayout | magic, deck, state, job, reused, total, counted, passed,
                                     error?}], warnings, error?},
               lvs:     {state, applies, why?, deck, job, reused, match, passed, errors (at most 10), circuits_bad,
                         erc: {warnings, findings} | null, warnings, error?},
               specs:   {state, applies, why?, passed, results: [{id, measure, min, max, testbench, status, value,
                         margin, worst_at, points_met, runs: [job ids], substitute?, error?}], error?}}},
     "runs": {state: "done" | "not_run" | "incomplete", why?, started, seconds, jobs_dir, new, reused,
              parallel: {layout, simulations}, timeout_s, pdk: {id, commit, state}},
     "semver": {state: "done" | "first" | "error", why? (first, error), previous: {version, source: index | tag |
                option, commit, tree, tag, index} | null, renames: {old: new}, actual, required, next (the parts
                major | minor | patch: raised, needed; the smallest version needed), changes: [{cell, kind, view,
                detail, impact: fix | addition | breaking, needs, was}] (store/semverdiff.py), specs: {state: done |
                not_run | no_previous_report, report: option | local | null}, specs_changed: [{cell, id, before,
                after: {status, value, margin} | null}], passed},
     "code": {"blocks": [...], "rtl": [...]},               trust.listing
     "warnings": [{check, cell?, message}], "problems": [{check, cell?, message}], "passed": bool}

A check's `state` is "done", "not_run" or "error"; `passed` is true when it ran and passed, or when it does not apply
(`applies` false, `why` says why). The report passes exactly when `problems` is empty: judge's rules (problems: a
check that applies and did not run or failed, a symbol that does not match, DRC violations not waived on any checker,
an LVS mismatch, a spec not met at some point, not fully measured or not measured, an exported schematic without
symbol; warnings: a waiver that matched nothing, ERC findings, netlist warnings, pin sides other than the intent's, a
spec measured with stand-ins, a symbol without schematic, a layout-only export), plus the runs' own (not run,
incomplete, the PDK modified against the lock, a dependency that cannot be installed) and the semver report's (a
version raised less than the changes since the previous version need, a previous version that cannot be read,
layouts that cannot be compared). An exported cell whose spec is
not met or not measured is a problem (decided 2026-11-22); a waiver applies to the waived cell's own DRC run only, by
rule name on every checker of it (a KLayout category, a Magic rule id).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import time
from pathlib import Path

from undine.store import cas, gitsrc
from undine.store.pkgsource import PackageSourceError
from undine.store import manifest as mf

FORMAT = 1
KIND = "undine-check"
FILE = "undine-check.json"
FILE_MAX = 50 * 1024 * 1024
REPORT_MAX = 16 * 1024 * 1024  # a check report at most: publish, the index CI and a consumer each read up to it


def file_max() -> int:
    """The per-file size limit: UNDINE_PKG_FILE_MAX bytes, default 50 MB."""
    try:
        return int(os.environ.get("UNDINE_PKG_FILE_MAX", FILE_MAX))
    except ValueError:
        return FILE_MAX


def default_path(src, version=None) -> Path:
    """<project>/.undine/check/<name>-<version>/undine-check.json (`version`: another version's, default the
    manifest's): outside the package's directory, so writing it does not change the tree it describes."""
    m = src.manifest
    return src.prj.path / ".undine" / "check" / f"{m.name}-{version or m.version}" / FILE


class CheckDirError(PackageSourceError):
    """A directory pkg check writes in (.undine, .undine/check, <name>-<version>, work, runs) is a link or not a
    directory: nothing was changed."""


def real_dir(project_path: Path, *parts: str) -> Path:
    """project_path/<parts...> once each of its directories from project_path on is a real directory inside the
    project, or absent (then the rest is too). A clone can carry any as a symbolic link (git checks a link out as a
    link): followed, pkg check would empty and fill, and write its report and lock in, the directory it points to.
    Checked before anything there is made, listed, locked, removed or written (as deps._deps_root does .undine/deps).
    Raises CheckDirError."""
    project_path = Path(project_path)
    p = project_path
    for part in parts:
        p = p / part
        try:
            st = p.lstat()
        except FileNotFoundError:
            break
        if not stat.S_ISDIR(st.st_mode):
            raise CheckDirError(f"{p.relative_to(project_path).as_posix()} is a link or not a directory: remove it "
                                "(Undine makes it again) and run pkg check again; nothing was changed")
        want = os.path.join(os.path.realpath(project_path), *p.relative_to(project_path).parts)
        if os.path.realpath(p) != want:
            raise CheckDirError(f"{p.relative_to(project_path).as_posix()} is not inside the project "
                                f"({os.path.realpath(p)}): remove it and run pkg check again; nothing was changed")
    return project_path.joinpath(*parts)


def check_dir(src, version=None, *more: str) -> Path:
    """default_path's directory (or a directory `more` below it), refused when it, or a directory on the way to it from
    the project, is a link (real_dir)."""
    rel = default_path(src, version).parent.relative_to(src.prj.path)
    return real_dir(src.prj.path, *rel.parts, *more)


# ------------------------------------------------------------------ the static checks


class _Report:
    def __init__(self):
        self.warnings: list[dict] = []
        self.problems: list[dict] = []

    def problem(self, check: str, message: str, cell: str | None = None) -> None:
        self.problems.append({"check": check, **({"cell": cell} if cell else {}), "message": message})

    def warn(self, check: str, message: str, cell: str | None = None) -> None:
        self.warnings.append({"check": check, **({"cell": cell} if cell else {}), "message": message})


def _model_env(pdk) -> tuple[list[Path], dict]:
    """The roots a path may read and the variables the netlister substitutes for the project's PDK (as
    Server.model_env gives them), for the code listing; nothing without an installed PDK."""
    if pdk is None:
        return [], {}
    return pdk_env(Path(pdk.root), pdk.name, pdk.profile)


def pdk_env(root: Path, name: str, profile) -> tuple[list[Path], dict]:
    """The roots and variables of a PDK at `root` named `name` with `profile` (pdkprofile.Profile) for
    trust.listing: PDK_ROOT, PDK and the profile's model_vars. The index CI passes a root that does not exist: the
    trust rule only resolves paths, it reads none."""
    env = {"PDK_ROOT": str(root.parent), "PDK": name}
    for var, rel in getattr(profile, "model_vars", ()) or ():
        env[var] = str(root / rel)
    return [root], env


def _cells(files: dict) -> dict[str, list[str]]:
    """{cell: views} of the cell folders of a tree (cellpath.cells_of: '<cell>/<cell><suffix>')."""
    from undine.store import cellpath
    order = {".sch": "schematic", ".sym": "symbol", ".oas": "layout", ".sv": "rtl", ".v": "rtl"}
    out: dict[str, list[str]] = {}
    for c, sufs in cellpath.cells_of(files, tuple(order)).items():
        views = out.setdefault(c, [])
        for suf in sufs:
            if order[suf] not in views:
                views.append(order[suf])
    return {c: sorted(v, key=list(order.values()).index) for c, v in sorted(out.items())}


def _rel(cell: str, suffix: str) -> str:
    """A cell file's path in a tree: '<cell>/<cell><suffix>' (cellpath.cell_rel)."""
    from undine.store import cellpath
    return cellpath.cell_rel(cell, suffix)


def _dependencies(r: _Report, src, index_url: str, offline: bool, idx: dict | None = None,
                  unread: set | None = None) -> list[dict]:
    """The dependency rows, solved from their indexes. `idx` / `unread` (the caller's, so the semver report reads the
    copies updated here without a second fetch): {URL: index.Index} read in this run, and the URLs that could not be."""
    from undine.pdks import compat
    from undine.pdks.pdk import family_of
    from undine.store import index as ix
    from undine.store.semver import Req, SemverError
    m = src.manifest
    rows: list[dict] = []
    wants = []
    for local, d in m.dependencies.items():
        if isinstance(d, mf.GitDep):
            rows.append({"name": local, "package": d.package, "req": str(d.version or "*"), "index": None,
                         "git": d.git, "resolved": None})
            r.problem("dependencies", f"{local} is a git dependency: a published package depends only on packages "
                                      "from an index: publish it to one and name it by version")
            continue
        try:
            url = ix.url_of(d.index, src.prj.meta) if d.index else index_url
            req = Req.parse(d.version)
        except (ix.IndexReadError, SemverError) as e:
            rows.append({"name": local, "package": d.package, "req": d.version, "index": d.index, "resolved": None})
            r.problem("dependencies", f"{local}: {e}")
            continue
        rows.append({"name": local, "package": d.package, "req": d.version, "index": url, "resolved": None})
        wants.append(ix.Want(local, d.package, req, url, (f"{m.name} {m.version}",)))
    if not wants:
        return rows
    idx = {} if idx is None else idx
    unread = set() if unread is None else unread
    for w in wants:
        if w.index in idx:
            continue
        idx[w.index] = ix.Index(w.index)
        try:
            if not offline:
                idx[w.index].update()
            elif not idx[w.index].fetched():
                unread.add(w.index)
        except ix.IndexReadError as e:
            unread.add(w.index)
            r.problem("dependencies", f"index {w.index} cannot be read: {e}")
    for u in sorted(unread):
        if offline:
            r.problem("dependencies", f"index {u} has no local copy, and --offline fetches none: run "
                                      "`python -m undine pkg index update` first")

    def lines(url: str, name: str):
        return [] if url in unread else idx.setdefault(url, ix.Index(url)).versions(name)
    target = None
    if m.pdk is not None and m.pdk.variants:
        v = m.pdk.variants[0]
        target = compat.Target(family_of(v), v, m.pdk.built_with)

    def pdk_check(line) -> str | None:
        req = line.pdk_req()
        return None if req is None or target is None else compat.check(req, target)
    try:
        got = ix.solve(wants, lines, pdk_check=pdk_check)
    except ix.SolveError as e:
        for p in e.problems:
            r.problem("dependencies", p.message)
        return rows
    except ix.IndexReadError as e:
        r.problem("dependencies", str(e))
        return rows
    for row in rows:
        line = got.get((row["index"], row["package"]))
        if line is not None:
            row["resolved"] = str(line.vers)
    return rows


def _local_names(r: _Report, src, tmp: Path, libs: dict) -> None:
    """Every library a schematic places must be the package itself, a declared dependency, a PDK library or
    `devices`; placing an internal cell of a dependency is a warning (docs/design/packages.md, phase 2 decisions)."""
    from undine.store import pkgsource
    m, own = src.manifest, src.lib.name
    pdk_libs = {n for n, x in libs.items() if x.origin == "pdk"} | {"devices"}
    pdk_here = src.prj.pdk is not None
    for local, cells in sorted(pkgsource.placements(tmp).items()):
        where = "; ".join(f"{c} in {', '.join(s)}" for c, s in sorted(cells.items()))[:300]
        if local == m.name or local in pdk_libs:
            continue
        if local == "":
            r.warn("local_names", f"symbols placed with no library part ({where}): they resolve through the "
                                  "symbol path, which another project may not have")
            continue
        if local == own:
            r.problem("local_names", f"the schematics place the library's own cells as {own}/... ({where}): a "
                                     f"consumer installs the package as {m.name}, where {own}/<cell>/<cell>.sym "
                                     f"does not resolve: name the package {own} ([package] name), or rename the "
                                     f"library {m.name} in this project (its folder libs/{m.name} and its "
                                     "project.json entry) and its references with it")
            continue
        if local not in m.dependencies:
            r.problem("local_names", f"{local} is placed ({where}) but is neither the package, a declared dependency "
                                     "nor a PDK library: add it to [dependencies]"
                      + ("" if pdk_here else " (the project's PDK is not installed here, so its libraries are not "
                                             "known: install it if this is one of them)"))
            continue
        lib = libs.get(local)
        if lib is not None and lib.origin == "dep":
            inner = sorted(c for c in cells if lib.internal(c))
            if inner:
                r.warn("internal_cells", f"places internal cells of {local}: {', '.join(inner)} (not in its "
                                         "[exports]: a new version may change them without a major version)")


def static(r: _Report, src, tag: str, commit: str, *, index_url: str, offline: bool, idx: dict | None = None,
           unread: set | None = None) -> dict:
    """The parts of the report that need no PDK. Writes into the store only (the tree, as a fetch does). `idx` /
    `unread`: as _dependencies takes them."""
    from undine.store import pkgsource, spdx, trust
    m = src.manifest
    out: dict = {}
    # the repository serves the tag at this commit
    if not m.repository:
        r.problem("repository", "no package.repository: add the git URL consumers fetch from")
    elif offline:
        r.warn("repository", f"not checked (--offline) that {m.repository} serves {tag} at {commit[:12]}")
    else:
        try:
            got = pkgsource.served(m.repository, tag)
        except pkgsource.PackageSourceError as e:
            got = None
            r.problem("repository", str(e))
        else:
            if got != commit:
                r.problem("repository", f"{m.repository} does not serve {tag} at {commit[:12]}"
                          + (f" (it serves {got[:12]})" if got else " (no such tag there)")
                          + f": push the tag (`git push origin {tag}`)")
    # the tree, as a consumer reads it
    tree = None
    try:
        tree = pkgsource.tree(str(src.top), commit, src.subdir, tag)
    except (gitsrc.GitSourceError, mf.ManifestError, cas.StoreError) as e:
        r.problem("files", str(e))
    if tree is not None:
        try:
            mf.check_files(m, list(tree.files), src.where, strict=True)        # a waiver for a cell it lacks
        except mf.ManifestError as e:
            r.problem("checks", str(e))
    out["tree"] = tree
    limit = file_max()
    files = tree.files if tree else {}
    sizes = {p: cas.object_path(hx).stat().st_size for p, (_, hx) in files.items()}
    over = sorted(({"path": p, "bytes": n} for p, n in sizes.items() if n > limit), key=lambda x: -x["bytes"])
    largest = max(sizes.items(), key=lambda kv: kv[1]) if sizes else None
    out["files"] = {"count": len(files), "bytes": sum(sizes.values()), "limit": limit,
                    "largest": {"path": largest[0], "bytes": largest[1]} if largest else None, "over": over}
    for x in over:
        r.problem("files", f"{x['path']}: {x['bytes']} bytes, more than the {limit} a package file may have "
                           "(UNDINE_PKG_FILE_MAX)")
    # licence
    why = spdx.problem(m.license) if m.license else "no package.license: a licence (an SPDX expression) is required"
    out["license"] = {"expression": m.license, "ok": why is None,
                      "ids": spdx.ids(spdx.parse(m.license)) if why is None else []}
    if why:
        r.problem("license", why)
    # the PDK
    pp = pkgsource.project_pdk(src.prj)
    out["pdk"] = {"family": m.pdk.family if m.pdk else None, "variants": list(m.pdk.variants) if m.pdk else [],
                  "built_with": m.pdk.built_with if m.pdk else None, "project": pp["commit"] if pp else None}
    if m.pdk is None or not m.pdk.built_with:
        r.problem("pdk", "no pdk.built_with: name the PDK commit the layouts were drawn and checked on")
    elif pp is None or pp["commit"] is None:
        r.problem("pdk", "the project's PDK commit is not known here: `python -m undine pdk verify PROJECT --pin` "
                         "records it")
    elif pp["commit"] != m.pdk.built_with:
        r.problem("pdk", f"the project's PDK is {pp['commit'][:12]}, pdk.built_with is {m.pdk.built_with[:12]}: "
                         "check on the PDK the package names (set-pdk), or change built_with")
    elif pp["variant"] not in m.pdk.variants:
        r.problem("pdk", f"the project's PDK variant {pp['variant']} is not among pdk.variants")
    out["dependencies"] = _dependencies(r, src, index_url, offline, idx, unread)
    libs = src.prj.libraries()
    cells = _cells(files)
    benches = _testbenches(files, cells, {"", src.lib.name, m.name})
    out["cells"] = {c: _cell_entry(c, v, m, c in benches) for c, v in cells.items()}
    _unpublished_specs(r, src, files, out["cells"])
    out["code"] = {"blocks": [], "rtl": []}
    if tree is not None:
        tmp = Path(tempfile.mkdtemp(prefix="undine-check-"))
        try:
            cas.install(files, tmp / "pkg")
            _local_names(r, src, tmp / "pkg", libs)
            inside = _inside(tmp / "pkg", cells, m, lambda c: _rel(c, ".intent.yaml") in files)
            for c, e in out["cells"].items():
                if inside is not None:
                    e["generated"], e["placed"] = inside.get(c) == GENERATED_WHY, inside.get(c) == PLACED_WHY
                if c in (inside or {}):
                    mark_inside(e, m, inside[c])
            allowed, env = _model_env(src.prj.pdk)
            out["code"] = trust.listing(tmp / "pkg", allowed=allowed, env=env)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    refused = sum(1 for b in out["code"]["blocks"] if b["refused"]) + sum(1 for x in out["code"]["rtl"]
                                                                          if x["refused"])
    if refused:
        r.warn("code", f"{refused} code block(s) or RTL file(s) the trust rule refuses in a dependency until a "
                       "consumer trusts the package: listed under code")
    return out


GENERATED_WHY = "a PCell variant Undine generated: checked inside the cells that place it"
PLACED_WHY = "a layout cell another cell of the package places: checked inside the cells that place it"


def variant_candidate(cell: str, views, m: mf.Manifest, intent: bool) -> bool:
    """Whether a cell may be checked inside the cells that place it rather than alone (checked_inside): a layout and
    nothing else (no schematic, symbol, RTL or intent file) and not named in [exports]. Any other cell is checked as
    any."""
    return list(views) == ["layout"] and not intent and not (m.exports is not None and cell in m.exports)


def checked_inside(layout, cells: dict, m: mf.Manifest, intent) -> dict[str, str]:
    """The cells of the package checked inside the cells that place them, not alone, each with why (GENERATED_WHY,
    PLACED_WHY): of the cells variant_candidate takes (`cells`: {cell: views}; `intent(cell)`: whether it has an
    intent file), the generated PCell variants (sdl.generated_cells), and the layout cells another layout cell of the
    package places (a child in `layout`'s hierarchy: the standard cells a hardened macro places, held one per .oas).
    A parent counts only when it is checked itself, alone or inside its own parents: not a generated variant no
    checked cell of the package reaches (an unused one, sdl.unused_generated), else what only it places would be
    checked nowhere. A layout cell no checked cell of the package places (a top) is checked alone. The one rule of
    the static report and the runs (pkgcheck._Run.layouts)."""
    from undine.layouts import sdl
    gen = sdl.generated_cells(layout)
    ours = {c for c, v in cells.items() if "layout" in v}
    cand = {c for c, v in cells.items() if variant_candidate(c, v, m, intent(c))}

    def parents(c: str) -> list[str]:
        cell = layout.cell(c)
        if cell is None or cell.is_ghost_cell():
            return []
        return [p for i in cell.each_parent_cell() if (p := layout.cell(i).name) != c and p in ours]

    seen: dict[str, bool] = {}

    def checked(c: str) -> bool:
        """Whether a layout cell of the package is checked somewhere: any but a generated variant (alone, or inside
        a checked parent, else it is a top); a generated variant when a checked parent places it."""
        if c not in seen:
            seen[c] = False                                 # a layout's hierarchy has no cycles; this guards anyway
            seen[c] = not (c in cand and c in gen) or any(checked(p) for p in parents(c))
        return seen[c]

    out: dict[str, str] = {}
    for c in cells:
        if c not in cand:
            continue
        if c in gen:
            out[c] = GENERATED_WHY
        elif any(checked(p) for p in parents(c)):
            out[c] = PLACED_WHY
    return out


def mark_inside(e: dict, m: mf.Manifest, why: str) -> None:
    """A cell entry made one checked inside the cells that place it (checked_inside, `why`): no check applies, and not
    exported unless [exports] names it (variant_candidate: then it is not one)."""
    e["generated"], e["placed"] = why == GENERATED_WHY, why == PLACED_WHY
    for check in CHECKS:
        x = e.get(check) or {}
        e[check] = {**x, "state": "not_run", "applies": False, "why": why, "passed": True}
    if m.exports is None:
        e["exported"] = False


def _read_layout(lib_dir: Path):
    """A library's layouts as one klayout.db.Layout (layoutstore.read)."""
    import klayout.db as kdb

    from undine.layouts import layoutstore
    ly = kdb.Layout()
    layoutstore.read(lib_dir, ly)
    return ly


def _generated(lib_dir: Path) -> set[str] | None:
    """The generated cells of a library's layouts (sdl.generated_cells), None when they cannot be read."""
    try:
        from undine.layouts import sdl
        return sdl.generated_cells(_read_layout(lib_dir))
    except Exception:
        return None


def _inside(lib_dir: Path, cells: dict, m: mf.Manifest, intent) -> dict[str, str] | None:
    """checked_inside of a library's layouts, None when they cannot be read."""
    try:
        return checked_inside(_read_layout(lib_dir), cells, m, intent)
    except Exception:
        return None


def waivers(m: mf.Manifest, cell: str) -> list[dict]:
    """A cell's [checks.waive] rules as a DRC entry's `waived` before any run (no count): the static entry's, and the
    runs' for a cell checked inside the cells that place it, where the waiver does nothing (judge warns)."""
    return [{"rule": rule, "reason": w.reason, "count": None, "counts": {}, "matched": None}
            for w in (m.checks.waive if m.checks else ()) if w.cell == cell for rule in w.rules]


def _cell_entry(cell: str, views: list[str], m: mf.Manifest, testbench: bool = False) -> dict:
    """A cell's entry before any run: what applies to it (the runs' rows replace the check entries, pkgcheck.run) and
    `not_run` everywhere. `testbench`: a schematic without symbol or ports, or a spec's testbench (_testbenches)."""
    exported = m.exports is None or cell in m.exports
    layout, sch, sym = "layout" in views, "schematic" in views, "symbol" in views
    waived = waivers(m, cell)
    deck = m.checks.deck if m.checks else None
    options = dict(m.checks.options) if m.checks else {}

    def entry(applies: bool, why: str, **more) -> dict:
        return {"state": "not_run", "applies": applies, **({} if applies else {"why": why}), "passed": not applies,
                **more}
    sym_why = ("not exported" if not exported else "a testbench: no symbol needed" if testbench else
               "no symbol" if not sym else "no schematic: the symbol is checked against the schematic's ports")
    return {
        "exported": exported, "views": views, "testbench": testbench, "generated": None, "placed": None,
        "symbol": entry(exported and sym and sch and not testbench, sym_why, job=None, reused=False, problems=[],
                        warnings=[]),
        "netlist": entry(exported and sch and not testbench, "not exported" if not exported else "no schematic"
                         if not sch else "a testbench: its specs run it", warnings=[]),
        "drc": entry(layout, "no layout", deck=deck, options=options, job=None, reused=False, total=None,
                     counted=None, waived=waived, violations=[], checkers=[]),
        "lvs": entry(layout and sch, "no layout" if not layout else "no schematic", job=None, reused=False,
                     match=None),
        "specs": entry(exported and (sch or sym), "not exported" if not exported else "no schematic", results=[]),
    }


def _sch_ports(text: str) -> bool:
    """Whether a schematic places a port pin (ipin, opin, iopin): a cell without any is a testbench."""
    from undine.schematics import xschem
    try:
        comps = xschem.parse(text).comps
    except Exception:
        return True
    return any(c.sym.rsplit("/", 1)[-1] in ("ipin.sym", "opin.sym", "iopin.sym") for c in comps)


def _intent_specs(text: str) -> tuple[list[str], set[str]]:
    """(the spec ids, the testbenches they name as written: lib/cell or cell) of an intent file's text."""
    import yaml

    from undine.design import intent as intentmod
    try:
        model = intentmod.normalize(yaml.safe_load(text) or {})
    except Exception:
        return [], set()
    ids, tbs = [], set()
    for it in model.get("items") or []:
        if it.get("kind") == "spec":
            ids.append(str(it.get("id")))
            tb = str((it.get("spec") or {}).get("testbench") or "")
            if tb:
                tbs.add(tb)
    return ids, tbs


def _text(files: dict, path: str) -> str:
    return cas.object_path(files[path][1]).read_bytes().decode("utf-8", "replace") if path in files else ""


def _testbenches(files: dict, cells: dict[str, list[str]], own: set[str]) -> set[str]:
    """The cells that are testbenches: a schematic with no symbol and no port, or a cell without symbol that a spec
    of the tree names as its testbench in the package (`own`: the library parts that name it: none, the publisher's
    library, the package). A cell with a symbol, or one a spec names in another library, keeps its symbol and
    netlist checks."""
    from undine.design import intent as intentmod
    out = set()
    for c, views in cells.items():
        if "schematic" in views and "symbol" not in views and not _sch_ports(_text(files, _rel(c, ".sch"))):
            out.add(c)
        for ref in _intent_specs(_text(files, _rel(c, intentmod.SUFFIX)))[1]:
            lib, _, tb = ref.rpartition("/")
            if lib in own and tb in cells and "symbol" not in cells[tb]:
                out.add(tb)
    return out


def _unpublished_specs(r: _Report, src, files: dict, cells: dict) -> None:
    """A problem for each exported cell whose intent in the library has specs that the tree at the tag lacks (its
    .intent.yaml outside [files].include): the specs are the contract, and a check of the tree would pass without
    them."""
    from undine.design import intent as intentmod
    for c, e in cells.items():
        if not e["exported"]:
            continue
        name = _rel(c, intentmod.SUFFIX)
        p = src.lib.cell_path(c, intentmod.SUFFIX)
        try:
            here = _intent_specs(p.read_text(errors="replace"))[0] if p.is_file() else []
        except OSError:
            here = []
        missing = sorted(set(here) - set(_intent_specs(_text(files, name))[0]))
        if missing:
            r.problem("specs", f"its intent has specs ({', '.join(missing[:8])}) the published files lack"
                      + (f": {name} is not in [files].include; add */*.intent.yaml to it (a spec is the contract)"
                         if name not in files else f": {name} at the tag differs from the library's"), c)


# ------------------------------------------------------------------ the report


# a user or password in a URL, dropped from what is published; the `git` user without a password (ssh://git@host/...)
# is everyone's, as publish._userinfo has it, and stays (the line's git and the report's repository then agree)
_USERINFO = re.compile(r"(\b[A-Za-z][A-Za-z0-9+.-]*://)(?!git@)[^/\s@'\"]+@")
_ANY_USERINFO = re.compile(r"(\b[A-Za-z][A-Za-z0-9+.-]*://)[^/\s@'\"]+@")   # the git user too: to compare URLs
_PATH_END = r"(?=$|[/\s'\"():,;\]}>])"          # a path ends at a separator, never inside a longer name


def public_url(url, local: str = "<local index>"):
    """A URL fit for the published report: user and password dropped (https://user:token@host/... -> https://host/...;
    the `git` user alone kept), a local path (or file:// URL) replaced by `local`. Anything else as it is."""
    if not isinstance(url, str):
        return url
    if url.startswith(("/", "~", ".", "file:")) or re.match(r"^[A-Za-z]:[\\/]", url):
        return local
    return _USERINFO.sub(r"\1", url)


def _path_subs(src) -> list[tuple[re.Pattern, str]]:
    """(pattern, placeholder) for the machine's paths a report must not hold: the repository, the project, Undine's
    home, the store, the PDK's root (job errors and Magic logs quote them), the Python environment Undine runs in
    (where its tools are; not a system directory such as /usr) and the user's home, each as an absolute path (as given and resolved), never a relative one, and matched
    only as a whole path or a path's leading part, so a name that happens to equal a directory is left alone."""
    import sys

    from undine.home import home, store_root
    out: dict[str, str] = {}
    pdk = src.prj.pdk
    prefix = Path(sys.prefix)
    places = [(src.top, "<repository>"), (src.prj.path, "<project>"), (home(), "<undine home>"),
              (store_root(), "<store>"), (pdk.root.parent if pdk is not None else None, "<pdk root>"),
              (prefix if len(prefix.parts) > 2 else None, "<undine env>"), (Path.home(), "~")]
    for p, label in places:
        if not p:
            continue
        for q in (Path(p).absolute(), Path(p).resolve()):
            s = str(q)
            if q.is_absolute() and len(s) > 1 and s not in out:
                out[s] = label
    return [(re.compile(re.escape(s) + _PATH_END), label) for s, label in sorted(out.items(), key=lambda x: -len(x[0]))]


def _private(raw: str) -> bool:
    """Whether a dependency's index or git value as written must not appear anywhere in a report: an absolute path,
    a file: URL, or a URL with a user or password. A short relative value ("." or "~") is not one: it names no machine
    path, and replacing it in other strings would rewrite versions, requirements and names."""
    return raw.startswith(("/", "file:")) or bool(re.match(r"^[A-Za-z]:[\\/]", raw)) or bool(_USERINFO.search(raw))


def _scrub(obj, subs: list[tuple[re.Pattern, str]]):
    """Every string with the machine's paths and private values (`subs`, each matched only as a whole path or URL)
    replaced by a placeholder, and a user and password dropped from any URL: the report is published."""
    if isinstance(obj, str):
        for rx, b in subs:
            obj = rx.sub(lambda _: b, obj)
        return _USERINFO.sub(r"\1", obj)
    if isinstance(obj, list):
        return [_scrub(x, subs) for x in obj]
    if isinstance(obj, dict):
        return {k: _scrub(v, subs) for k, v in obj.items()}
    return obj


RUN_KEYS = ("state", "why", "started", "seconds", "jobs_dir", "new", "reused", "parallel", "timeout_s", "pdk")
CHECKS = ("symbol", "netlist", "drc", "lvs", "specs")


def _merge(cells: dict, got: dict) -> None:
    """The runs' rows (pkgcheck.run's `cells`) into the static entries: each check entry the runs give replaces the
    static one, and `generated` / `placed` / `exported` are the runs' when they say."""
    for c, rows in (got or {}).items():
        if c in cells:
            cells[c].update({k: v for k, v in rows.items() if k in (*CHECKS, "generated", "placed", "exported")})


def judge(r: _Report, cells: dict, ran: bool) -> None:
    """The passing rule, in one place: the problems and warnings of each cell from its entries (docs/design/
    packages.md, Publishing). Whatever ran or not, from the views: an exported cell with a schematic and no symbol
    (not a testbench) is a problem; one with a symbol and no schematic, or a layout only, a warning. When the runs ran
    (`ran`), per check that applies: not run, an error, a symbol that does not match its schematic, unwaived DRC
    violations, an LVS mismatch, a spec not met (at any corner), not fully measured or not measured are problems; a
    waiver that matched nothing, ERC findings, netlist warnings, pin sides other than the intent's and a spec
    measured with stand-ins are warnings. A check that does not apply adds nothing. Ran or not, a waiver of a cell
    checked inside the cells that place it (generated, placed) is a warning: it does nothing."""
    for c, e in cells.items():
        views = set(e["views"])
        if e.get("generated") or e.get("placed"):
            for w in (e.get("drc") or {}).get("waived") or []:
                r.warn("drc", f"checks.waive: {c}: {w['rule']}: {e['drc'].get('why')}; a waiver applies to the "
                              "cell's own DRC run only, so it does nothing here: remove it", c)
        if e["exported"] and not (e.get("generated") or e.get("placed")):
            if "schematic" in views and "symbol" not in views and not e.get("testbench"):
                r.problem("symbol", "exported with a schematic but no symbol: a consumer cannot place it: draw its "
                                    "symbol (sync_symbol makes one from the ports), or leave it out of [exports]", c)
            elif "symbol" in views and "schematic" not in views:
                r.warn("symbol", "exported with a symbol but no schematic: it cannot be netlisted or LVS-checked "
                                 "here", c)
            elif "layout" in views and not views & {"schematic", "symbol"}:
                r.warn("symbol", "no symbol: consumers can place it in a layout only", c)
        if not ran:
            continue
        for check in CHECKS:
            x = e[check]
            if not x.get("applies"):
                continue
            for w in x.get("warnings") or []:
                r.warn(check, w, c)
            if check == "drc" and x.get("checkers"):
                for k in x["checkers"]:
                    if k.get("state") != "done":
                        r.problem("drc", f"{k['checker']} ({k.get('deck')}): {k.get('error') or 'not run'}", c)
                if x.get("state") == "done" and x.get("counted"):
                    shown = ", ".join(f"{v['checker']} {v['rule']} x{v['count']}" for v in x["violations"][:8])
                    r.problem("drc", f"{x['counted']} violation(s) not waived: {shown}"
                              + (" ..." if len(x["violations"]) > 8 else ""), c)
                continue
            if x.get("state") != "done" and not (check == "specs" and x.get("results")):
                r.problem(check, x.get("error") or ("not run: " + (x.get("why") or "the runs did not reach it")), c)
                continue
            if check == "symbol" and not x.get("passed"):
                r.problem("symbol", "the symbol does not match the schematic: "
                          + "; ".join(i["message"] for i in x.get("problems", [])[:5]), c)
            elif check == "lvs" and not x.get("match"):
                why = x.get("errors") or ([f"{x['circuits_bad']} circuit(s) do not match"] if x.get("circuits_bad")
                                          else [])
                r.problem("lvs", "the layout does not match the schematic" + (": " + "; ".join(why[:3]) if why else "")
                          + (f" (job {x['job']})" if x.get("job") else ""), c)
            elif check == "specs":
                for s in x.get("results") or []:
                    if s.get("substitute"):
                        r.warn("specs", f"spec {s['id']} was measured with stand-ins: "
                               + ", ".join(f"{k} -> {v}" for k, v in sorted(s["substitute"].items())), c)
                    if s["status"] == "met":
                        continue
                    if s["status"] == "error":
                        r.problem("specs", f"spec {s['id']}: {s.get('error')}", c)
                        continue
                    where = ", ".join(f"{k} {v}" for k, v in (s.get("worst_at") or {}).items())
                    r.problem("specs", f"spec {s['id']} ({s.get('measure')}) is {s['status']}"
                              + (f": worst {s['value']:g}" if isinstance(s.get("value"), (int, float)) else "")
                              + (f" at {where}" if where else "")
                              + (f", {s['points_met']} points met" if s.get("points_met") else "")
                              + (f" ({s['error']})" if s.get("error") else ""), c)


def build(src, tag: str, commit: str, *, index_url: str, offline: bool = False, runs=None, previous=None,
          previous_report: Path | None = None) -> dict:
    """The report for the package `src` at its release `tag` / `commit`. `runs` (pkgcheck.run with its options,
    called as runs(src, tree, cells, problems)) makes the runs; None (`pkg check --no-run`): the symbol and netlist
    checks, DRC, LVS and the specs are not run, so runs.state is not_run and the report does not pass. The problems
    and warnings of the cells come from judge, after the runs' rows are merged. The semver field (semvercheck.py,
    with `previous` as --previous gives it and `previous_report`) is made before the runs, so a --previous no
    version has is refused (semvercheck.PreviousError) before anything runs; its spec part after them."""
    from undine import tools
    from undine.store import semvercheck
    r = _Report()
    m = src.manifest
    want = semvercheck.given(previous, m.version)
    idx: dict = {}
    unread: set = set()
    s = static(r, src, tag, commit, index_url=index_url, offline=offline, idx=idx, unread=unread)
    tree = s.pop("tree")
    sv = semvercheck.report(r, src, m.version, tree, want=want, index_url=index_url, indexes=idx, unread=unread,
                            offline=offline)
    if runs is None:
        r.problem("runs", "DRC, LVS, the symbol and netlist checks and the specs were not run (--no-run): a "
                          "report passes only with them")
        got = {"state": "not_run", "why": "--no-run"}
    else:
        got = runs(src, tree, s["cells"], list(r.problems))
        _merge(s["cells"], got.get("cells"))
        r.problems += got.get("problems") or []
        r.warnings += got.get("warnings") or []
        if got.get("state") == "incomplete":
            r.problem("runs", f"the runs did not all finish ({got.get('why')}): run pkg check again (finished runs "
                              "are reused)")
        checked = {d["name"]: d for d in got.get("deps") or []}
        for row in s["dependencies"]:
            w = checked.get(row["name"])
            if w is None:
                continue
            row["checked_with"] = {"version": w.get("version"), "tree": w.get("tree")}
            if row.get("resolved") and w.get("version") and w["version"] != row["resolved"]:
                r.warn("dependencies", f"{row['name']}: checked with {row['package']} {w['version']}, the index's "
                                       f"newest accepted is {row['resolved']}: a consumer may get {row['resolved']}")
    ran = got.get("state") in ("done", "incomplete")
    judge(r, s["cells"], ran)
    sv = semvercheck.add_specs(sv, r, src, s["cells"], ran=ran, previous_report=previous_report)
    report = {
        "format": FORMAT, "kind": KIND, "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "package": {"name": m.name, "version": str(m.version), "repository": m.repository, "subdir": src.subdir,
                    "tag": tag, "commit": commit, "tree": tree.hash if tree else None},
        "pdk": s["pdk"], "tools": tools.tools_record(),
        "publisher_project": {"name": src.prj.name, "lib": src.lib.name,
                              "jobs_dir": f".undine/check/{m.name}-{m.version}/work/runs"},
        "files": s["files"], "license": s["license"], "dependencies": s["dependencies"], "cells": s["cells"],
        "runs": {k: got[k] for k in RUN_KEYS if k in got},
        "semver": sv,
        "code": s["code"], "warnings": r.warnings, "problems": r.problems, "passed": not r.problems,
    }
    private: dict[str, str] = {}                     # an index or git value as written -> as published
    for row in report["dependencies"]:
        for key, local in (("index", "<local index>"), ("git", "<local repository>")):
            raw = row.get(key)
            if isinstance(raw, str) and (pub := public_url(raw, local)) != raw:
                row[key] = pub                       # the row itself: always the public form
                if _private(raw):                    # elsewhere (a message quoting it): only a path or secret URL
                    private[raw] = pub
    subs = [(re.compile(r"(?<![\w.~/-])" + re.escape(raw) + _PATH_END), pub)
            for raw, pub in sorted(private.items(), key=lambda x: -len(x[0]))]
    return _scrub(report, subs + _path_subs(src))


def dumps(report: dict) -> bytes:
    return (json.dumps(report, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def write(path: Path, report: dict) -> str:
    """Writes the report (through a temporary file beside it); returns the SHA-256 of the bytes written."""
    data = dumps(report)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".new")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return hashlib.sha256(data).hexdigest()


def verify(data: bytes, line, sha256: str | None) -> list[str]:
    """The problems with a report for the index line `line` (store.index.Line), [] when there are none: the bytes'
    SHA-256 is not `sha256` (when given), the report is not format 1 of kind undine-check, it names another package,
    version, commit or tree than the line, or it does not pass."""
    out = []
    got = hashlib.sha256(data).hexdigest()
    if sha256 is not None and got != sha256:
        out.append(f"the report's SHA-256 is {got}, the line says {sha256}")
    try:
        rep = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        return out + [f"the report is not JSON ({e})"]
    except RecursionError:
        return out + ["the report is not JSON (nested too deeply)"]
    if not isinstance(rep, dict):
        return out + ["the report is not a JSON object"]
    if rep.get("kind") != KIND:
        out.append(f"the report's kind is {rep.get('kind')!r}, not {KIND!r}")
    if rep.get("format") != FORMAT:
        out.append(f"the report's format is {rep.get('format')!r}; this Undine reads format {FORMAT}"
                   + (" (made by a newer Undine?)" if isinstance(rep.get("format"), int)
                      and rep["format"] > FORMAT else ""))
        return out
    pkg = rep.get("package") if isinstance(rep.get("package"), dict) else {}
    for key, want in (("name", line.name), ("version", str(line.vers)), ("commit", line.commit),
                      ("tree", line.tree)):
        if pkg.get(key) != want:
            out.append(f"the report is for {key} {pkg.get(key)!r}, the line names {want!r}")
    problems = rep.get("problems")
    if rep.get("passed") is not True:
        out.append("the report does not pass" + (f": {len(problems)} problem(s), the first: "
                                                  f"{_message(problems[0])}" if isinstance(problems, list)
                                                  and problems else ""))
    elif problems:
        out.append("the report says it passes but lists problems")
    return out


def _message(p) -> str:
    return p.get("message", str(p)) if isinstance(p, dict) else str(p)


# ------------------------------------------------------------------ the pull request's summary

SUMMARY_MAX = 60_000                     # GitHub takes a pull request body of at most 65 536 characters
_CELL_MAX = 200
_STATES = ("not_run", "error", "incomplete", "queued", "running")     # a check's states besides done


def _code(value, table: bool = False, limit: int = _CELL_MAX) -> str:
    """A value of the report as an inline code span: the publisher wrote it, so nothing in it may act as Markdown (a
    link, an image, an @mention, HTML); backticks become ', line breaks spaces, the text is cut at `limit`
    characters, and in a table cell | is escaped. '-' for nothing."""
    if value is None or value == "" or value == []:
        return "-"
    text = " ".join(str(value).replace("`", "'").split())
    if len(text) > limit:
        text = text[: limit - 3] + "..."
    if table:
        text = text.replace("|", "\\|")
    return f"`{text}`"


def _state(x: dict | None) -> str:
    """One check's entry in a word: passed / failed once it ran, - when it does not apply, else its state, one of
    _STATES ('other' for any other: the word is the publisher's, so only a known one is shown)."""
    if not isinstance(x, dict) or not x.get("applies"):
        return "-"
    if x.get("state") == "done":
        return "passed" if x.get("passed") else "failed"
    state = x.get("state") or "not_run"
    return state if state in _STATES else "other"


def _num(value) -> str:
    """A count of the report: a plain integer, else '-' (nothing the publisher wrote reaches Markdown as text)."""
    return str(value) if isinstance(value, int) and not isinstance(value, bool) else "-"


def _link(url) -> str:
    """`url` as a Markdown link destination that cannot end the link early or start another: <, >, (, ), [, ], \\,
    backticks and white space percent-encoded."""
    return "".join(f"%{ord(c):02X}" if c in "<>()[]\\` " or c.isspace() else c for c in str(url))


def _drc_cell(x: dict) -> str:
    s = _state(x)
    if s in ("passed", "failed"):
        s += f" ({_num(x.get('counted'))} of {_num(x.get('total'))} counted)"
    return s + (f", deck {_code(x.get('deck'), True, 60)}" if x.get("deck") else "")


def _lvs_cell(x: dict) -> str:
    s = _state(x)
    if s == "failed":
        why = (x.get("errors") or [None])[0]
        s += f": {_code(why, True, 80)}" if why else ""
    return s


def _specs_cell(x: dict) -> str:
    res = x.get("results") or [] if isinstance(x, dict) else []
    if res:
        return f"{sum(1 for r in res if r.get('status') == 'met')}/{len(res)} met"
    return _state(x)


def _cut(lines: list[str], budget: int, what: str = "lines") -> list[str]:
    """`lines` while they fit in `budget` characters, then `- ... and N more: see the report`."""
    out, used = [], 0
    for i, x in enumerate(lines):
        if used + len(x) + 1 > budget:
            out.append(f"- ... and {len(lines) - i} more {what}: see the report")
            break
        out.append(x)
        used += len(x) + 1
    return out


def summary(report: dict, check: dict, line=None, *, warnings: list[str] = (), limit: int = SUMMARY_MAX) -> str:
    """The pull request body of `pkg publish`: what the report says, in Markdown, every value the publisher wrote set
    as an inline code span (_code) so that nothing in it links, loads an image or mentions anyone. The package and its
    link (`check`: {url, sha256}) come first and are never cut; past `limit` characters the later sections are cut
    with `... and N more: see the report`. `warnings`: publish's own (the name rule's), after the report's."""
    pkg = report.get("package") or {}
    pdk = report.get("pdk") or {}
    lic = report.get("license") or {}
    files = report.get("files") or {}
    name, vers = pkg.get("name"), pkg.get("version")
    head = [f"## {_code(name)} {_code(vers)}", "", "| | |", "|---|---|",
            f"| repository | {_code(line.git if line is not None else pkg.get('repository'), True)}"
            + (f" subdir {_code(pkg.get('subdir'), True)}" if pkg.get("subdir") else "") + " |",
            f"| tag | {_code(pkg.get('tag'), True)} at {_code(pkg.get('commit'), True)} |",
            f"| tree | {_code(pkg.get('tree'), True)} |",
            f"| licence | {_code(lic.get('expression'), True)} |",
            f"| PDK | {_code(pdk.get('family'), True)} {_code(', '.join(pdk.get('variants') or []), True)}, built "
            f"with {_code(pdk.get('built_with'), True)} |",
            f"| files | {_num(files.get('count'))} files, {_num(files.get('bytes'))} bytes |"]
    for d in report.get("dependencies") or []:
        head.append(f"| needs | {_code(d.get('package'), True)} {_code(d.get('req'), True)} -> "
                    f"{_code(d.get('resolved'), True)} |")
    head += ["", f"Check report: [{FILE}]({_link(check['url'])}), SHA-256 {_code(check['sha256'])}.", "",
             "The evidence is the publisher's own run of `undine pkg check` in their project "
             f"({_code((report.get('publisher_project') or {}).get('name'))}/"
             f"{_code((report.get('publisher_project') or {}).get('lib'))}; the job ids are in the report). The index "
             "CI checks the fetch, the tree, the name rules, the code listing, and that the linked report is this one "
             "and passes; it does not run DRC or LVS.", ""]
    sections: list[tuple[str, list[str]]] = []
    cells = report.get("cells") or {}
    rows = ["| cell | exported | symbol | netlist | DRC | LVS | specs |", "|---|---|---|---|---|---|---|"]
    for c, e in cells.items():
        if e.get("generated"):
            rows.append(f"| {_code(c, True)} | - | a generated PCell variant: checked where it is placed | | | | |")
            continue
        if e.get("placed"):
            rows.append(f"| {_code(c, True)} | - | a layout cell another cell places: checked where it is placed "
                        "| | | | |")
            continue
        rows.append(f"| {_code(c, True)} | {'yes' if e.get('exported') else 'no'} | {_state(e.get('symbol'))} | "
                    f"{_state(e.get('netlist'))} | {_drc_cell(e.get('drc') or {})} | {_lvs_cell(e.get('lvs') or {})} | "
                    f"{_specs_cell(e.get('specs') or {})} |")
    sections.append(("### Cells", rows))
    waivers = [f"- {_code(c)}: {_code(w.get('rule'))} ({_num(w.get('count'))}): "
               f"{_code(w.get('reason'))}" for c, e in cells.items() for w in (e.get("drc") or {}).get("waived") or []]
    sections.append(("### Waivers", waivers or ["none"]))
    specs = []
    for c, e in cells.items():
        for r in (e.get("specs") or {}).get("results") or []:
            specs.append(f"- {_code(c)} {_code(r.get('id'))}: {_code(r.get('status'))} value {_code(r.get('value'))} "
                         f"(margin {_code(r.get('margin'))})")
    sections.append(("### Specs", specs or ["none"]))
    sv = report.get("semver") or {}
    prev = sv.get("previous") or {}
    sem = [f"- state {_code(sv.get('state'))}, previous {_code(prev.get('version'))}, raises {_code(sv.get('actual'))}"
           f", needs {_code(sv.get('required'))}" + (f": {_code(sv.get('why'))}" if sv.get("why") else "")]
    sem += [f"- {_code(x.get('cell'))}: {_code(x.get('kind'))} {_code(x.get('detail'))} (needs {_code(x.get('needs'))})"
            for x in sv.get("changes") or []]
    sem += [f"- spec {_code(x.get('cell'))} {_code(x.get('id'))} changed: {_code(x.get('before'))} -> "
            f"{_code(x.get('after'))}" for x in sv.get("specs_changed") or []]
    sections.append(("### Semver", sem))
    code = report.get("code") or {}
    blocks, rtl = code.get("blocks") or [], code.get("rtl") or []
    flagged = [f"- {_code(b.get('cell'))} {_code(b.get('where') or b.get('file'))} line {_num(b.get('line'))} "
               f"({_code(b.get('kind'))}): {_code(b.get('path') or b.get('text'), limit=120)}: {_code(b.get('why'))}"
               for b in blocks if b.get("refused")]
    for x in rtl:
        if x.get("refused"):
            flagged += [f"- {_code(x.get('path'))} line {_num(f.get('line'))} ({_code(f.get('kind'))}): "
                        f"{_code(f.get('path') or f.get('text'), limit=120)}" for f in x.get("findings") or []]
    n = sum(1 for b in blocks if b.get("refused")) + sum(1 for x in rtl if x.get("refused"))
    sections.append(("### Code blocks and RTL", [
        f"{len(blocks)} code block(s) and {len(rtl)} RTL file(s); {n} the trust rule refuses until a consumer trusts "
        "the package" + (":" if n else "."), *flagged]))
    warned = [f"- {_code(w.get('check'))}: " + (f"{_code(w.get('cell'))}: " if w.get("cell") else "")
              + _code(w.get("message")) for w in report.get("warnings") or []]
    warned += [f"- publish: {_code(w)}" for w in warnings]
    sections.append(("### Warnings", warned or ["none"]))
    out = "\n".join(head)
    for title, lines in sections:
        budget = limit - len(out) - len(title) - 4
        if budget < 200:
            out += f"\n{title}\n\n- cut: see the report\n"
            continue
        out += f"\n{title}\n\n" + "\n".join(_cut(lines, budget - 60)) + "\n"
    return out


# ------------------------------------------------------------------ a consumer's copy (phase 5, the update report)
#
# A consumer sees a dependency's spec results from the check report its index line links ({url, sha256}). The
# review of an update never fetches: it reads the report from the store, where it is an ordinary object named by its
# SHA-256 (keep), put there by the command line (`pkg update` fetches it, best effort, `--no-reports` not). `store gc`
# removes such objects (no tree names them): a review after one says not_in_store.


class FetchError(Exception):
    """A check report that could not be fetched, or not the one the line names."""


def fetch(check: dict, *, timeout: float = 30, max_bytes: int = REPORT_MAX) -> bytes:
    """The bytes of the report an index line's `check` links: an https GET of check["url"] (redirects followed to https
    only, to any host: GitHub serves a release asset from another host, and the SHA-256 names the content; at most
    `max_bytes`), refused unless their SHA-256 is check["sha256"]. Raises FetchError. The index CI and publish read
    the same way (publish.fetch_url)."""
    import urllib.error
    import urllib.parse
    import urllib.request
    url, want = (check or {}).get("url"), (check or {}).get("sha256")
    if not isinstance(url, str) or not isinstance(want, str):
        raise FetchError("the index line links no check report")
    first = urllib.parse.urlsplit(url)
    if first.scheme != "https" or not first.hostname:
        raise FetchError(f"a check report is fetched over https only, not {data_url(url)}")
    if os.environ.get("UNDINE_OFFLINE") == "1":
        raise FetchError("offline (UNDINE_OFFLINE=1): nothing is fetched")

    class _HttpsOnly(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            to = urllib.parse.urlsplit(newurl)
            if to.scheme != "https" or not to.hostname:
                raise FetchError(f"the report's URL redirects to another scheme ({data_url(newurl)})")
            return super().redirect_request(req, fp, code, msg, headers, newurl)
    opener = urllib.request.build_opener(_HttpsOnly)
    try:
        with opener.open(urllib.request.Request(url, headers={"user-agent": "undine"}), timeout=timeout) as r:
            body = r.read(max_bytes + 1)
    except FetchError:
        raise
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise FetchError(f"cannot fetch {data_url(url)}: {e}") from None
    if len(body) > max_bytes:
        raise FetchError(f"the report at {data_url(url)} is larger than {max_bytes} bytes")
    got = hashlib.sha256(body).hexdigest()
    if got != want:
        raise FetchError(f"the report at {data_url(url)} has SHA-256 {got}, the index line says {want}")
    return body


def data_url(url) -> str:
    """A URL as a message shows it: its user and password left out, cut."""
    v = public_url(url) if isinstance(url, str) else str(url)
    return v if len(v) <= 200 else v[:199] + "…"


def keep(data: bytes, check: dict) -> str:
    """Puts a report's bytes into the store (an object named by its SHA-256), under the store's shared lock as every
    writer there; returns the SHA-256. ValueError when it is not check["sha256"]."""
    got = hashlib.sha256(data).hexdigest()
    if got != (check or {}).get("sha256"):
        raise ValueError(f"the report's SHA-256 is {got}, the index line says {(check or {}).get('sha256')}")
    with cas.store_lock(shared=True):
        return cas.put_bytes(data)


def in_store(check: dict | None) -> bool:
    """Whether the store holds the report a line's `check` names."""
    h = (check or {}).get("sha256") if isinstance(check, dict) else None
    try:
        return isinstance(h, str) and cas.object_path(h).is_file()
    except cas.StoreError:
        return False


class _Bound:
    """What verify reads of an index line, from a lock entry: the package, version, commit and tree it locks."""

    def __init__(self, entry: dict):
        self.name, self.vers = entry.get("package"), entry.get("version")
        self.commit, self.tree = entry.get("commit"), entry.get("tree")


def stored(check: dict | None, entry: dict) -> tuple[dict | None, str]:
    """(report, state) of the check report an index line links, as the store holds it; nothing is fetched. state:
    "stored"; "no_link" (no line, or a line linking no report); "not_in_store"; "invalid: <the first problem>" (a
    damaged object, or verify's problems for the lock entry's package, version, commit and tree)."""
    h = (check or {}).get("sha256") if isinstance(check, dict) else None
    if not isinstance(h, str):
        return None, "no_link"
    try:
        p = cas.object_path(h)
    except cas.StoreError:
        return None, "invalid: the line's SHA-256 is not one"
    if not p.is_file():
        return None, "not_in_store"
    try:
        st = p.lstat()                              # the size first: the line's hash may name any object (a GDS)
    except OSError as e:
        return None, f"invalid: cannot read it ({e})"
    if not stat.S_ISREG(st.st_mode):
        return None, "invalid: the store's copy is damaged"
    if st.st_size > REPORT_MAX:
        return None, "invalid: larger than a report may be"
    if not cas.check_object(h, size=st.st_size, repair_mode=True):
        return None, "invalid: the store's copy is damaged"
    try:
        raw = p.read_bytes()
    except OSError as e:
        return None, f"invalid: cannot read it ({e})"
    problems = verify(raw, _Bound(entry), h)
    if problems:
        return None, f"invalid: {problems[0]}"
    return json.loads(raw.decode("utf-8")), "stored"


def spec_results(report: dict | None, cell: str) -> dict[str, dict]:
    """{spec id: {status, value, margin}} of report.cells[cell].specs.results; {} when absent or not run."""
    c = ((report or {}).get("cells") or {}).get(cell) if isinstance((report or {}).get("cells"), dict) else None
    specs = c.get("specs") if isinstance(c, dict) else None
    res = specs.get("results") if isinstance(specs, dict) else None
    out: dict[str, dict] = {}
    for r in res if isinstance(res, list) else []:
        if isinstance(r, dict) and isinstance(r.get("id"), str):
            out[r["id"]] = {k: r.get(k) for k in ("status", "value", "margin")}
    return out
