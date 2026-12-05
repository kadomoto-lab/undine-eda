"""The caravel_user_project repository tree of a ChipFoundry export (docs/guide/tapeout.md, "The repository tree").

The ChipFoundry bundle holds the wrapper's GDS; cf-precheck and `cf push` read a whole caravel_user_project repository.
Given a checkout of chipfoundry/caravel_user_project (the template a wrapper flow hardens with) and the wrapper's
LibreLane run, `write_tree` writes `caravel_user_project/` into the bundle:

    template files              as git tracks them, without what belongs to the template's example design
                                (user_proj_example: its RTL, views, OpenLane configuration; its tests verilog/dv/io_ports,
                                la_test1, la_test2, mprj_stimulus, wb_port and dv/cocotb/user_proj_tests, which
                                cocotb_tests.py no longer imports; the CI workflow that hardens and verifies them)
    gds/<wrapper>.gds           the exported layout (the bundle's GDS)
    lef/ def/ sdc/ verilog/gl/  the wrapper's and the macros' views from the run (powered netlists in verilog/gl)
    spef/ lib/                  their parasitics and timing views, per corner (multicorner/) and nominal
    verilog/rtl/                the wrapper's RTL (src/ of the run), each macro's sources (src/ of the macro's run, found
                                by its powered netlist; dependency RTL included; listed in the order of the macro run's
                                VERILOG_FILES, a file two macros share once), user_defines.v when given,
                                uprj_netlists.v and verilog/includes/ listing them
    openlane/user_project_wrapper/config.json   the run's LibreLane configuration, paths rewritten to the tree
    lvs/<wrapper>/lvs_config.json               the netlists cf-precheck's LVS reads
    signoff/<wrapper>/          the run's metrics, resolved configuration, STA summary, LVS / DRC / antenna reports,
                                OPENLANE_VERSION and PDK_SOURCES
    verilog/dv/<test>/          tests of your own (a hook: directories given as `dv`), run by verilog/dv/Makefile

Every file is a copy (report.json records its sha256). The SDF and the per-corner timing reports stay in the run
(hundreds of MB). What is design-specific (a testbench, the GPIO modes in user_defines.v) comes from the caller.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

WRAPPER = "user_project_wrapper"
EXAMPLE = re.compile(r"user_proj_example")
VIEWS = re.compile(r"^(gds|lef|def|mag|spef|lib|sdc|spi|signoff|verilog/gl)/")
EXAMPLE_TESTS = re.compile(r"^(verilog/dv/(io_ports|la_test1|la_test2|mprj_stimulus|wb_port)/|"
                           r"verilog/dv/cocotb/user_proj_tests/|\.github/workflows/user_project_ci\.yml$)")
REPLACED = {"verilog/rtl/user_project_wrapper.v", "verilog/rtl/uprj_netlists.v", "README.md",
            "openlane/user_project_wrapper/config.json", "lvs/user_project_wrapper/lvs_config.json",
            "verilog/includes/includes.rtl.caravel_user_project", "verilog/includes/includes.gl.caravel_user_project",
            "verilog/includes/includes.gl+sdf.caravel_user_project"}
RTL_SUFFIXES = (".v", ".sv", ".vh", ".svh")


def template_pins(template: Path) -> dict:
    """What the template's Makefile pins: the open_pdks commits of the precheck (OPEN_PDKS_COMMIT) and of its LVS
    (OPEN_PDKS_COMMIT_LVS), the MPW tag; the first value of each (the sky130 branch of the Makefile)."""
    mk = template / "Makefile"
    text = mk.read_text(errors="replace") if mk.is_file() else ""
    out = {}
    for key in ("OPEN_PDKS_COMMIT", "OPEN_PDKS_COMMIT_LVS", "MPW_TAG"):
        m = re.search(rf"^\s*(?:export\s+)?{key}\s*\??=\s*(\S+)", text, re.M)
        if m:
            out[key] = m.group(1)
    return out


def _template_files(template: Path) -> list[str]:
    if (template / ".git").exists():
        r = subprocess.run(["git", "-C", str(template), "ls-files", "-z"], capture_output=True, text=True)
        if r.returncode == 0:
            return [f for f in r.stdout.split("\0") if f]
    return sorted(str(p.relative_to(template)) for p in template.rglob("*")
                  if p.is_file() and ".git" not in p.relative_to(template).parts)


def _rev(template: Path) -> str | None:
    r = subprocess.run(["git", "-C", str(template), "rev-parse", "HEAD"], capture_output=True, text=True)
    return r.stdout.strip() or None if r.returncode == 0 else None


def _put(src: Path, dst: Path) -> None:
    """A copy: never a link, so that editing the tree or hardening from it leaves the run and the bundle's GDS (whose
    hash report.json records) as they are."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)


def file_shas(tree: Path) -> dict[str, str]:
    """{path under the tree: sha256} of every file (read in blocks: the views reach hundreds of MB)."""
    import hashlib
    out = {}
    for p in sorted(tree.rglob("*")):
        if p.is_file() and not p.is_symlink():
            h = hashlib.sha256()
            with p.open("rb") as f:
                for block in iter(lambda: f.read(1 << 20), b""):
                    h.update(block)
            out[p.relative_to(tree).as_posix()] = h.hexdigest()
    return out


def _sources(mrun: Path) -> list[Path]:
    """A macro run's Verilog sources under src/, in the order of its VERILOG_FILES (dir::src/...; SystemVerilog
    packages come before their users); else every .v / .sv there, sorted."""
    try:
        listed = json.loads((mrun / "config.json").read_text()).get("VERILOG_FILES") or []
    except (OSError, ValueError):
        listed = []
    out = []
    for v in [listed] if isinstance(listed, str) else listed:
        if isinstance(v, str) and v.startswith("dir::src/") and (f := mrun / v[len("dir::"):]).is_file() \
                and f.suffix in (".v", ".sv") and f not in out:
            out.append(f)
    return out or [f for f in sorted((mrun / "src").rglob("*")) if f.is_file() and f.suffix in (".v", ".sv")]


def _macro_run(project_path: Path, pnl: Path, flow: str) -> Path | None:
    """The run of flow `flow` that made the macro view `pnl` a wrapper run copied (the same powered netlist)."""
    runs = project_path / "runs"
    size = pnl.stat().st_size
    for d in sorted(runs.iterdir(), reverse=True) if runs.is_dir() else []:
        try:
            st = json.loads((d / "status.json").read_text())
        except (OSError, ValueError):
            continue
        if st.get("kind") != "librelane" or st.get("flow") != flow:
            continue
        mine = d / "runs" / "undine" / "final" / "pnl" / pnl.name
        if mine.is_file() and mine.stat().st_size == size and mine.read_bytes() == pnl.read_bytes():
            return d
    return None


def write_tree(bundle: Path, gds: Path, template: Path, run: Path, project_path: Path,
               user_defines: Path | None = None, dv: list[Path] | None = None) -> dict:
    """Writes bundle/caravel_user_project/ (module docstring) and returns what it holds: {"dir", "run", "template":
    {"rev", pins}, "macros", "rtl", "dv", "files": {path: sha256}, "warnings"}."""
    out = bundle / "caravel_user_project"
    final = run / "runs" / "undine" / "final"
    W = WRAPPER
    warnings: list[str] = []
    cfg = json.loads((run / "config.json").read_text())

    # 1. the template without its example and the files this tree writes
    keep_defines = user_defines is None
    for f in _template_files(template):
        if EXAMPLE.search(f) or VIEWS.match(f) or EXAMPLE_TESTS.match(f) or f in REPLACED \
                or (f == "verilog/rtl/user_defines.v" and not keep_defines):
            continue
        if (template / f).is_file():
            out.joinpath(f).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(template / f, out / f)
    if keep_defines:
        warnings.append("verilog/rtl/user_defines.v is the template's: give your GPIO power-on modes (user_defines) "
                        "before the precheck")
    ct = out / "verilog" / "dv" / "cocotb" / "cocotb_tests.py"
    if ct.is_file():
        ct.write_text("".join(ln for ln in ct.read_text().splitlines(True) if "user_proj_tests" not in ln))
    period = cfg.get("CLOCK_PERIOD")
    di = out / "verilog" / "dv" / "cocotb" / "design_info.yaml"
    if di.is_file() and isinstance(period, (int, float)):
        di.write_text(re.sub(r"(?m)^clk: *\S+", f"clk: {period:g}", di.read_text()))

    # 2. the wrapper's views: the exported GDS, the rest from the run
    _put(gds, out / "gds" / f"{W}.gds")
    for sub, pat, dst in (("lef", f"{W}.lef", f"lef/{W}.lef"), ("def", f"{W}.def", f"def/{W}.def"),
                          ("pnl", f"{W}.pnl.v", f"verilog/gl/{W}.v"), ("sdc", f"{W}.sdc", f"sdc/{W}.sdc")):
        if (final / sub / pat).is_file():
            _put(final / sub / pat, out / dst)
        else:
            warnings.append(f"the run has no {sub}/{pat}")
    for c in ("min", "nom", "max"):
        for f in sorted((final / "spef" / c).glob("*.spef"))[:1]:
            _put(f, out / "spef" / "multicorner" / f"{W}.{c}.spef")
            if c == "nom":
                _put(f, out / "spef" / f"{W}.spef")
    for f in sorted((final / "lib").glob("*/*.lib")):
        _put(f, out / "lib" / "multicorner" / f.name)
        if f.parent.name.startswith("nom_tt"):
            _put(f, out / "lib" / f"{W}.lib")

    # 3. the macros, as the run used them (macros/<flow>/), and their sources
    macros: dict[str, str] = {}                        # cell -> flow
    rtl_files: list[str] = []
    listed: dict[bytes, str] = {}                      # content -> the file listed with it: a dependency two macros share
    for d in sorted((run / "macros").iterdir()) if (run / "macros").is_dir() else []:
        pnl = sorted(d.glob("*.pnl.v"))
        if not pnl:
            continue
        cell = pnl[0].name.removesuffix(".pnl.v")
        macros[cell] = d.name
        for suffix, dst in ((".gds", f"gds/{cell}.gds"), (".lef", f"lef/{cell}.lef"), (".pnl.v", f"verilog/gl/{cell}.v")):
            if (d / f"{cell}{suffix}").is_file():
                _put(d / f"{cell}{suffix}", out / dst)
        for f in sorted(d.glob("spef_*")):
            c = f.name.split("_")[1]
            _put(f, out / "spef" / "multicorner" / f"{cell}.{c}.spef")
            if c == "nom":
                _put(f, out / "spef" / f"{cell}.spef")
        for f in sorted(d.glob("lib_*.lib")):
            corner = f.name[4:].split(f"_{cell}")[0]
            _put(f, out / "lib" / "multicorner" / f"{cell}__{corner}.lib")
            if corner.startswith("nom_tt"):
                _put(f, out / "lib" / f"{cell}.lib")
        mrun = _macro_run(project_path, pnl[0], d.name)
        if mrun is None:
            warnings.append(f"no run of flow {d.name} made the {cell} the wrapper placed: its RTL is not in verilog/rtl")
            continue
        for f in sorted((mrun / "src").rglob("*")):
            if f.is_file() and f.suffix in RTL_SUFFIXES:
                _put(f, out / "verilog" / "rtl" / cell / f.relative_to(mrun / "src"))
        for f in _sources(mrun):                       # listed once: a module declared twice breaks caravel's testbench
            rel = f"{cell}/{f.relative_to(mrun / 'src').as_posix()}"
            if listed.setdefault(f.read_bytes(), rel) == rel:
                rtl_files.append(rel)

    # 4. the wrapper's RTL, user_defines.v, the file lists caravel's testbenches read
    rtl = out / "verilog" / "rtl"
    for f in sorted((run / "src").glob("*")):
        if f.is_file() and f.suffix in RTL_SUFFIXES:
            _put(f, rtl / f.name)
    if user_defines is not None:
        shutil.copyfile(user_defines, rtl / "user_defines.v")
    gl = [f"gl/{c}.v" for c in macros] + [f"gl/{W}.v"]
    (rtl / "uprj_netlists.v").write_text(
        "// The user project's netlists for caravel's testbenches (written by Undine's ChipFoundry export)\n"
        '`include "defines.v"\n`define USE_POWER_PINS\n\n`ifdef GL\n    `default_nettype wire\n'
        + "".join(f'    `include "{f}"\n' for f in gl) + "`else\n"
        + "".join(f'    `include "{f}"\n' for f in rtl_files) + f'    `include "{W}.v"\n`endif\n')
    inc = out / "verilog" / "includes"
    inc.mkdir(parents=True, exist_ok=True)
    head = "# Caravel user project includes (written by Undine's ChipFoundry export)\n"
    (inc / "includes.rtl.caravel_user_project").write_text(
        head + "".join(f"-v $(USER_PROJECT_VERILOG)/rtl/{f}\n" for f in rtl_files)
        + f"-v $(USER_PROJECT_VERILOG)/rtl/{W}.v\n")
    gl_lines = head + "".join(f"-v $(USER_PROJECT_VERILOG)/{f}\n" for f in gl)
    (inc / "includes.gl.caravel_user_project").write_text(gl_lines)
    (inc / "includes.gl+sdf.caravel_user_project").write_text(gl_lines)

    # 5. cf-precheck's LVS configuration: the template's, with this design's netlists
    tpl_lvs = template / "lvs" / W / "lvs_config.json"
    lvs = json.loads(tpl_lvs.read_text()) if tpl_lvs.is_file() else {"TOP_SOURCE": W, "TOP_LAYOUT": "$TOP_SOURCE",
                                                                       "LAYOUT_FILE": "$UPRJ_ROOT/gds/$TOP_LAYOUT.gds"}
    lvs["LVS_VERILOG_FILES"] = [f"$UPRJ_ROOT/verilog/gl/{c}.v" for c in macros] + ["$UPRJ_ROOT/verilog/gl/$TOP_SOURCE.v"]
    (out / "lvs" / W).mkdir(parents=True, exist_ok=True)
    (out / "lvs" / W / "lvs_config.json").write_text(json.dumps(lvs, indent=1) + "\n")

    # 6. the run's LibreLane configuration on the tree's files
    oc = out / "openlane" / W
    tpl_prefix = str(template.resolve()) + "/"

    def tree_path(v):
        if isinstance(v, str):
            if v.startswith(tpl_prefix):                 # the template's files as the run read them
                rel = v[len(tpl_prefix):]
                return f"dir::{os.path.relpath(rel, f'openlane/{W}')}" if rel.startswith(("openlane/", "verilog/")) else v
            if v.startswith("dir::src/"):
                return f"dir::../../verilog/rtl/{v[len('dir::src/'):]}"
            return v
        if isinstance(v, list):
            return [tree_path(x) for x in v]
        if isinstance(v, dict):
            return {k: tree_path(x) for k, x in v.items()}
        return v
    new = {"//": f"The LibreLane configuration of Undine run {run.name}, its paths rewritten to this tree"}
    for k, v in cfg.items():
        new[k] = tree_path(v)
    for cell, m in (new.get("MACROS") or {}).items():
        m["gds"] = [f"dir::../../gds/{cell}.gds"]
        m["lef"] = [f"dir::../../lef/{cell}.lef"]
        m["nl"] = [f"dir::../../verilog/gl/{cell}.v"]
        m.pop("pnl", None)
        m["spef"] = {f"{c}_*": [f"dir::../../spef/multicorner/{cell}.{c}.spef"] for c in ("min", "nom", "max")
                     if (out / "spef" / "multicorner" / f"{cell}.{c}.spef").is_file()}
        libs = sorted((out / "lib" / "multicorner").glob(f"{cell}__*.lib"))
        if libs:
            m["lib"] = {f.stem.split("__", 1)[1]: f"dir::../../lib/multicorner/{f.name}" for f in libs}
    left = sorted(k for k, v in new.items() if re.search(r'"(dir::(macros|src)/|/)', json.dumps(v))
                  and k != "//" and not k.startswith("PDK"))
    if left:
        warnings.append("config.json keeps paths outside the tree in " + ", ".join(left) + ": check them before "
                        "hardening from the tree")
    oc.mkdir(parents=True, exist_ok=True)
    (oc / "config.json").write_text(json.dumps(new, indent=4) + "\n")

    # 7. sign-off evidence of the run (not the SDF and the per-corner reports: hundreds of MB)
    so = out / "signoff" / W
    for src, name in ((final / "metrics.csv", "metrics.csv"), (run / "runs" / "undine" / "resolved.json", "resolved.json")):
        if src.is_file():
            _put(src, so / name)
    (so / "UNDINE_RUN").write_text(f"{run.name}\n")
    try:                                               # what the template's flow writes next to its sign-off reports
        res = json.loads((run / "runs" / "undine" / "resolved.json").read_text())
    except (OSError, ValueError):
        res = {}
    if ver := (res.get("meta") or {}).get("librelane_version"):
        (so / "OPENLANE_VERSION").write_text(f"LibreLane {ver}, through Undine\n")
    if res.get("PDK"):
        commit = Path(str(res.get("PDK_ROOT") or "")).name
        (so / "PDK_SOURCES").write_text(f"{res['PDK']}" + (f" open_pdks {commit}" if re.fullmatch(r"[0-9a-f]{40}", commit)
                                                           else "") + "\n")
    tag = run / "runs" / "undine"
    for pat, name in (("*-openroad-stapostpnr/summary.rpt", "sta_summary.rpt"), ("*-netgen-lvs/lvs.rpt", "lvs.rpt"),
                      ("*-magic-drc/reports/drc_violations.magic.rpt", "drc.magic.rpt"),
                      ("*-openroad-checkantennas*/reports/antenna_summary.rpt", "antenna_summary.rpt")):
        hits = sorted(tag.glob(pat))
        if hits:
            _put(hits[-1], so / name)

    # 8. tests of your own: the hook for what the template's example tests did
    names = []
    for src in dv or []:
        dst = out / "verilog" / "dv" / src.name
        shutil.copytree(src, dst, symlinks=True, dirs_exist_ok=True)   # links stay links: nothing from outside
        names.append(src.name)
    mk = out / "verilog" / "dv" / "Makefile"
    if mk.is_file():
        mk.write_text(re.sub(r"(?m)^PATTERNS\s*=.*$", f"PATTERNS = {' '.join(names)}", mk.read_text()))

    pins = template_pins(template)
    rev = _rev(template)
    (out / "README.md").write_text(
        f"# {W}\n\nThe caravel_user_project tree of this design, written by Undine's ChipFoundry export from the "
        f"LibreLane run {run.name}" + (f" on chipfoundry/caravel_user_project {rev[:10]}" if rev else "") + ".\n\n"
        f"- Macros: {', '.join(f'`{c}` (flow {f})' for c, f in macros.items()) or 'none'}.\n"
        f"- `openlane/{W}/config.json` is the run's configuration on this tree's views.\n"
        "- `verilog/rtl/user_defines.v` sets the GPIO power-on modes; `verilog/dv/` holds the design's tests"
        + (f" ({', '.join(names)})" if names else "") + ".\n"
        + (f"- The template pins open_pdks {pins['OPEN_PDKS_COMMIT'][:10]} for the precheck"
           + (f" and {pins['OPEN_PDKS_COMMIT_LVS'][:10]} for its LVS" if pins.get("OPEN_PDKS_COMMIT_LVS") else "")
           + ".\n" if pins.get("OPEN_PDKS_COMMIT") else ""))
    return {"dir": out.name, "run": run.name, "template": {"rev": rev, **pins}, "macros": macros,
            "rtl": len(rtl_files), "dv": names, "files": file_shas(out), "warnings": warnings}
