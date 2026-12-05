"""Magic DRC, Magic-extraction + Netgen LVS and Magic's antenna check: the second opinion next to KLayout.

Shuttle prechecks use them (ChipFoundry's cf-precheck extracts with Magic and compares with Netgen; wafer.space runs
Magic DRC before KLayout DRC), so Undine runs the same tools on the same exported GDS with the PDK's own setup files.
Neither Magic DRC nor Tiny Tapeout's precheck checks the antenna rule, so the sky130 targets also run Magic's
antennacheck on the extracted layout.
"""
from __future__ import annotations

import re
import threading
import time
from pathlib import Path

import klayout.db as kdb

from undine.store import provenance
from undine import tools
from undine.checks import stdcells, verify
from undine.pdks.pdk import Pdk
from undine.simulation.sim import Job, Jobs, stop


def _env(pdk: Pdk) -> dict:
    e = tools.env()
    e.update({"PDK_ROOT": str(pdk.root.parent), "PDK": pdk.name, "PDKPATH": str(pdk.root)})
    return e


def _magic(pdk: Pdk) -> tuple[str, Path]:
    exe = tools.find("magic")
    name = pdk.profile.magic_file(pdk.name)
    rc = pdk.root / "libs.tech" / "magic" / (name or "")
    if not exe:
        raise RuntimeError("magic not found (set UNDINE_TOOLS or put it on PATH)")
    if not name or not rc.is_file():
        raise RuntimeError(f"no Magic setup for {pdk.name}")
    return exe, rc


def _run_seq(jobs: Jobs, job: Job, steps: list[tuple[list[str], dict]], summarize, result: str) -> None:
    """Runs commands one after the other (logs appended); `summarize(job)` makes the summary on success. Each step is
    `jobs`' (step: none starts after a cancel), what the job ends as is recorded unless it was cancelled (record), and
    the job is let go of at the end (verify._ended)."""
    import subprocess

    t0 = time.time()
    try:
        if not jobs.record(job, state="running", started=t0):
            return
        with open(job.path / "log.txt", "ab") as log:
            for argv, env in steps:
                log.write(("$ " + " ".join(argv) + "\n").encode())
                log.flush()
                proc = jobs.step(job, argv, cwd=job.path, env=env, stdout=log, stderr=subprocess.STDOUT)
                if proc is None:
                    return
                try:
                    rc = proc.wait(timeout=3 * 3600)
                except subprocess.TimeoutExpired:
                    stop(proc)                  # not left running once the job is reported failed
                    raise
                if job.cancelled:
                    return
                if rc != 0 and not (job.path / result).is_file():
                    jobs.record(job, state="failed", rc=rc, error=f"{Path(argv[0]).name} exited with {rc}",
                                finished=time.time(), seconds=time.time() - t0)
                    return
        jobs.record(job, state="done", finished=time.time(), seconds=time.time() - t0, **summarize(job),
                    **provenance.outputs(job.path))
    except Exception as e:
        jobs.record(job, state="failed", error=str(e), finished=time.time(),
                    **({"timed_out": True} if isinstance(e, subprocess.TimeoutExpired) else {}))
    finally:
        verify._ended(jobs, job)


# --------------------------------------------------------------------------------------- DRC

# drc check over the cell grown by a halo: Magic checks the top cell's own paint only where it is told to, and keeps no
# error outside the area checked (a wire too narrow at the cell's right edge has its error area beyond the edge). The
# profile's magic_maskhints layers are read as drawn (gds maskhints), not made again from Magic's devices
_DRC_TCL = """{maskhints}gds read input.gds
load {cell}
drc style drc(full)
select top cell
box grow c 10um
drc check
drc catchup
set fh [open result.tsv w]
set r [drc listall why]
foreach {{why boxes}} $r {{
  foreach b $boxes {{
    puts $fh "$why\\t[magic::i2u [lindex $b 0]]\\t[magic::i2u [lindex $b 1]]\\t[magic::i2u [lindex $b 2]]\\t[magic::i2u [lindex $b 3]]"
  }}
}}
close $fh
puts "DRC_TOTAL: [drc list count total]"
quit -noprompt
"""


def start_drc(jobs: Jobs, project_path: Path, pdk: Pdk, layout: kdb.Layout, cell: str, lib: str,
              meta: dict | None = None) -> Job:
    exe, rc = _magic(pdk)
    if layout.cell(cell) is None:  # before the job exists (no "queued" job left behind)
        raise KeyError(f"no layout cell {cell}")
    job = verify._new_job(jobs, project_path, "drc", f"Magic DRC {lib}/{cell}", {"cell": cell, "lib": lib, "tool": "magic",
                                                                              "deck": "magic drc(full)", **(meta or {})})
    with verify._launch_setup(jobs, job):
        verify._export(layout, cell, job.path / "input.gds")
        hints = pdk.profile.magic_maskhints
        (job.path / "run.tcl").write_text(_DRC_TCL.format(
            cell=cell, maskhints=f"gds maskhints {','.join(hints)}\n" if hints else ""))
        argv = [exe, "-dnull", "-noconsole", "-rcfile", str(rc), "run.tcl"]
        threading.Thread(target=_run_seq, args=(jobs, job, [(argv, _env(pdk))], lambda j: {"summary": drc_summary(j.path / "result.tsv")},
                                                "result.tsv"), daemon=True).start()
    return job


DBU = 0.0005                    # the grid the error tiles are merged on (um): finer than any PDK's


def _rule_id(why: str) -> str:
    m = re.search(r"\(([A-Za-z0-9_./-]+)\)\s*$", why)
    return m.group(1) if m else why[:40]


def _read_tsv(path: Path) -> list[tuple[str, list[float]]]:
    out = []
    for line in path.read_text().splitlines():
        p = line.split("\t")
        if len(p) == 5:
            out.append((p[0], [float(v) for v in p[1:]]))
    return out


def _markers(path: Path) -> dict[str, list[kdb.DPolygon]]:
    """Each rule's violations ({why: [marker]}, in the order Magic lists the rules), a marker for each area of touching
    error tiles: Magic lists a violation as the tiles of its area (a butted tap 24 um long is 138 boxes)."""
    tiles: dict[str, kdb.Region] = {}
    for why, b in _read_tsv(path):
        tiles.setdefault(why, kdb.Region()).insert(kdb.Box(*(round(v / DBU) for v in b)))
    out = {}
    for why, r in tiles.items():
        r.merged_semantics = True
        out[why] = sorted((p.to_dtype(DBU) for p in r.merged(False, 0).each()),
                          key=lambda p: (p.bbox().left, p.bbox().bottom))
    return out


def drc_summary(path: Path) -> dict:
    cats = [{"id": i, "name": _rule_id(why), "description": why, "count": len(ms)}
            for i, (why, ms) in enumerate(_markers(path).items())]
    items = sorted(cats, key=lambda c: (-c["count"], c["name"]))
    return {"total": sum(c["count"] for c in items), "categories": items, "rules": len(items)}


def drc_items(path: Path, category: int | None, limit: int = 500) -> dict:
    out = []
    for cid, (why, ms) in enumerate(_markers(path).items()):
        if category is not None and cid != category:
            continue
        for p in ms:
            b = p.bbox()
            bbox = [round(v, 4) for v in (b.left, b.bottom, b.right, b.top)]
            geom = {"t": "box", "bbox": bbox, "pts": [bbox[0], bbox[1], bbox[2], bbox[1], bbox[2], bbox[3], bbox[0], bbox[3]]} \
                if p.is_box() else {"t": "poly", "bbox": bbox, "pts": [round(c, 4) for pt in p.each_point_hull() for c in (pt.x, pt.y)]}
            out.append({"cat": _rule_id(why), "bbox": bbox, "cell": None, "geoms": [geom]})
            if len(out) >= limit:
                return {"items": out, "truncated": True}
    return {"items": out, "truncated": False}


def drc_report(path: Path, rules: list[str] | None = None, limit: int = 10) -> list[dict]:
    """The rules with violations in a Magic DRC result (result.tsv), as verify.drc_report gives KLayout's."""
    out = []
    for why, ms in _markers(path).items():
        if rules and _rule_id(why) not in rules:
            continue
        out.append({"rule": _rule_id(why), "description": why, "count": len(ms),
                    "markers": [verify.marker(p) for p in ms[:limit]],
                    **({"markers_more": len(ms) - limit} if len(ms) > limit else {})})
    return sorted(out, key=lambda r: (-r["count"], r["rule"]))


# --------------------------------------------------------------------------------------- LVS

_EXT_TCL = """gds read input.gds
load {cell}
select top cell
port makeall
extract do local
extract no capacitance
extract no coupling
extract no resistance
extract no adjust
extract unique
extract all
ext2spice lvs
ext2spice subcircuit top on
ext2spice hierarchy off
ext2spice format ngspice
ext2spice -o extracted.spice
quit -noprompt
"""


def start_lvs(jobs: Jobs, project_path: Path, pdk: Pdk, layout: kdb.Layout, cell: str, lib: str,
              schematic_netlist: str, source_label: str = "", meta: dict | None = None) -> Job:
    exe, rc = _magic(pdk)
    netgen = tools.find("netgen")
    name = pdk.profile.netgen_file(pdk.name)
    setup = pdk.root / "libs.tech" / "netgen" / (name or "")
    if not netgen or not name or not setup.is_file():
        raise RuntimeError(f"no Netgen setup for {pdk.name}")
    if layout.cell(cell) is None:
        raise KeyError(f"no layout cell {cell}")
    job = verify._new_job(jobs, project_path, "lvs", f"Magic+Netgen LVS {lib}/{cell}",
                          {"cell": cell, "lib": lib, "tool": "netgen", "deck": "magic extract + netgen", "schematic": source_label,
                           **(meta or {})})
    with verify._launch_setup(jobs, job):
        # the PDK's physical cells (decap, fill, tap, antenna diode) without their devices, as the reference leaves
        # them out (stdcells.netgen_reference): what KLayout LVS does with them
        verify._export(stdcells.layout_for_netgen(layout, cell, pdk) or layout, cell, job.path / "input.gds")
        (job.path / "schematic.spice").write_text(schematic_netlist)
        (job.path / "extract.tcl").write_text(_EXT_TCL.format(cell=cell))
        env = _env(pdk)
        steps = [([exe, "-dnull", "-noconsole", "-rcfile", str(rc), "extract.tcl"], env),
                 ([netgen, "-batch", "lvs", f"extracted.spice {cell}", f"schematic.spice {cell}", str(setup), "lvs.out"], env)]
        threading.Thread(target=_run_seq, args=(jobs, job, steps, lambda j: {"summary": lvs_summary(j.path / "lvs.out", cell)}, "lvs.out"),
                         daemon=True).start()
    return job


def lvs_summary(path: Path, cell: str) -> dict:
    text = path.read_text(errors="replace") if path.is_file() else ""
    final = re.findall(r"Final result:\s*(.*)", text)
    verdict = (final[-1].strip() if final else "").rstrip(".")
    if not verdict:  # netgen prints the verdict on the next line in some versions
        m = re.search(r"Final result:\s*\n?\s*([^\n]+)", text)
        verdict = m.group(1).strip().rstrip(".") if m else "no result"
    ok = "match uniquely" in verdict.lower() and "do not match" not in verdict.lower()
    warn = "property errors" in verdict.lower() or "match with" in verdict.lower()
    counts = re.findall(r"Circuit 1 contains (\d+) devices, Circuit 2 contains (\d+) devices", text)
    nets = re.findall(r"Circuit 1 contains (\d+) nets,\s+Circuit 2 contains (\d+) nets", text)
    return {"match": ok, "verdict": verdict, "warnings": warn,
            "devices": list(map(int, counts[-1])) if counts else None, "nets": list(map(int, nets[-1])) if nets else None,
            "circuits": [{"layout": cell, "schematic": cell, "status": "Match" if ok else ("MatchWithWarning" if warn else "Mismatch"),
                          "nets_ok": 0, "nets_bad": 0}]}


# --------------------------------------------------------------------------------------- antenna

ANTENNA_DECK = "magic antennacheck"      # the deck a Magic antenna job records: another check than Magic DRC's

# extract (connectivity only: antennacheck reads the gate and metal areas of each net from the .ext files), then the
# check with debug on, which prints each violation's gate rectangle and one rectangle of its antenna (stderr, in Magic's
# internal units)
_ANT_TCL = """{maskhints}gds read input.gds
load {cell}
select top cell
extract do local
extract no capacitance
extract no coupling
extract no resistance
extract no adjust
extract all
antennacheck debug
antennacheck
puts "ANTENNA_DONE"
quit -noprompt
"""

# a second Magic session names the violating nets and the gates' instances. Magic prints no net, so the node of the paint
# at the centre of each antenna rectangle (getnode; paint of the top cell only: a net drawn only inside a sub-cell stays
# unnamed). The "Cell:" line Magic prints is not always the gate's cell (it can be another device on the net, such as its
# antenna diode), so the instance is the top cell's child use under the centre of the gate rectangle (the smallest one
# where bounding boxes overlap; none when the gate is in the top cell itself)
_NETS_TCL = """{maskhints}gds read input.gds
load {cell}
select top cell
snap internal
set fh [open nets.tsv w]
puts $fh "unit\\t[magic::i2u 1]"
set f [open log.txt r]
set text [read $f]
close $f
set plane ""
foreach line [split $text "\\n"] {{
  regexp {{Antenna violation detected at plane (\\S+)}} $line -> plane
  if {{[regexp {{Gate rect \\((-?\\d+) (-?\\d+)\\) to \\((-?\\d+) (-?\\d+)\\)}} $line -> x1 y1 x2 y2]}} {{
    set cx [expr {{($x1 + $x2) / 2}}]
    set cy [expr {{($y1 + $y2) / 2}}]
    box values $cx $cy [expr {{$cx + 1}}] [expr {{$cy + 1}}]
    select clear
    select area
    set best ""
    set size ""
    foreach use [lindex [what -list] 2] {{
      select clear
      if {{[catch {{select cell [lindex $use 0]}}]}} continue
      lassign [box values] bx1 by1 bx2 by2
      set a [expr {{double($bx2 - $bx1) * ($by2 - $by1)}}]
      if {{$size eq "" || $a < $size}} {{ set best [lindex $use 0]; set size $a }}
    }}
    puts $fh "$x1 $y1 $x2 $y2\\tgate\\t$best"
  }}
  if {{[regexp {{Antenna rect \\((-?\\d+) (-?\\d+)\\) to \\((-?\\d+) (-?\\d+)\\)}} $line -> x1 y1 x2 y2]}} {{
    set cx [expr {{($x1 + $x2) / 2}}]
    set cy [expr {{($y1 + $y2) / 2}}]
    box values $cx $cy [expr {{$cx + 1}}] [expr {{$cy + 1}}]
    select clear
    catch {{select area $plane}}
    if {{[catch {{getnode}} node]}} {{ set node "" }}
    puts $fh "$x1 $y1 $x2 $y2\\t$plane\\t[lindex $node 0]"
  }}
}}
close $fh
quit -noprompt
"""


def start_antenna(jobs: Jobs, project_path: Path, pdk: Pdk, layout: kdb.Layout, cell: str, lib: str,
                  meta: dict | None = None) -> Job:
    """Magic's antennacheck on the extracted layout, with the antenna rules of the PDK's Magic tech file. A DRC job
    (tool magic, deck ANTENNA_DECK) whose result.tsv the DRC result browser reads: one marker per violation, on the
    gate the net charges."""
    exe, rc = _magic(pdk)
    if layout.cell(cell) is None:
        raise KeyError(f"no layout cell {cell}")
    job = verify._new_job(jobs, project_path, "drc", f"Magic antenna {lib}/{cell}",
                          {"cell": cell, "lib": lib, "tool": "magic", "deck": ANTENNA_DECK, **(meta or {})})
    with verify._launch_setup(jobs, job):
        verify._export(layout, cell, job.path / "input.gds")
        hints = pdk.profile.magic_maskhints
        mh = f"gds maskhints {','.join(hints)}\n" if hints else ""
        (job.path / "antenna.tcl").write_text(_ANT_TCL.format(cell=cell, maskhints=mh))
        (job.path / "nets.tcl").write_text(_NETS_TCL.format(cell=cell, maskhints=mh))
        argv = [exe, "-dnull", "-noconsole", "-rcfile", str(rc)]
        steps = [([*argv, "antenna.tcl"], _env(pdk)), ([*argv, "nets.tcl"], _env(pdk))]
        threading.Thread(target=_run_seq, args=(jobs, job, steps,
                                                lambda j: {"summary": antenna_summary(j.path, pdk.profile)},
                                                "nets.tsv"), daemon=True).start()
    return job


_VIOLATION = re.compile(r"Antenna violation detected at plane (\S+)")
_RATIO = re.compile(r"Effective antenna ratio ([-+0-9.eE]+) > limit ([-+0-9.eE]+)")
_RECT = re.compile(r"(Gate|Antenna) rect \((-?\d+) (-?\d+)\) to \((-?\d+) (-?\d+)\)")


def antenna_violations(log: str, nets: str) -> list[dict]:
    """The violations Magic's antennacheck printed (`log`), each with the net nets.tsv names for its antenna rectangle:
    {net, plane, ratio, limit, instance (the top cell's instance that holds the gate, from nets.tsv; None when the gate
    is in the top cell or the row is missing), gate, antenna: [x1, y1, x2, y2] um}. Magic's own "Cell:" line is not
    used: it can name another device on the net, such as the antenna diode."""
    rows = [ln.split("\t") for ln in nets.splitlines()]
    unit = next((float(r[1]) for r in rows if len(r) == 2 and r[0] == "unit"), None)
    names = {(r[1], r[0]): r[2] for r in rows if len(r) == 3}
    out: list[dict] = []
    for line in log.splitlines():
        if (m := _VIOLATION.search(line)):
            out.append({"net": None, "plane": m.group(1), "ratio": None, "limit": None, "instance": None,
                        "gate": None, "antenna": None, "_rect": None, "_gate": None})
        elif out and (m := _RATIO.search(line)):
            out[-1].update(ratio=round(float(m.group(1)), 2), limit=float(m.group(2)))
        elif out and (m := _RECT.search(line)) and unit:
            box = [round(int(v) * unit, 4) for v in m.groups()[1:]]
            out[-1]["gate" if m.group(1) == "Gate" else "antenna"] = box
            out[-1]["_rect" if m.group(1) == "Antenna" else "_gate"] = " ".join(m.groups()[1:])
    for v in out:
        v["net"] = names.get((v["plane"], v.pop("_rect"))) or None
        v["instance"] = names.get(("gate", v.pop("_gate"))) or None
    return out


def _num(v: float | None) -> str:
    return "?" if v is None else f"{v:g}"


# Magic's planes in an antenna violation -> the stack's conductor (profile layer name) etched at that step
_PLANES = {"poly": "poly", "locali": "li1", **{f"metal{i}": f"met{i}" for i in range(1, 10)}}
LATER_LAYER = ("not connected to the gate through {plane} and the layers below it: the reported metal reaches the gate "
               "only through a higher layer, so it is not on the gate while {plane} is etched; Magic counts it, a "
               "process-order check (OpenROAD's, which LibreLane's antenna step and repair follow) does not")


class _Stage:
    """The nets of `cell` at one step of the process: the stack's conductors up to `top` and the cuts between them only
    (a via to a higher layer does not exist yet), extracted hierarchically."""

    def __init__(self, layout: kdb.Layout, cell: kdb.Cell, profile, top: str):
        st = profile.stack
        order = [c.name for c in st.conductors]
        up = order[:order.index(top) + 1]
        cuts = [c for c in st.cuts if c.below in up and c.above in up]
        self.l2n = l2n = kdb.LayoutToNetlist(kdb.RecursiveShapeIterator(layout, cell, []))
        self.reg = {}
        for n in dict.fromkeys([*up, *(c.name for c in cuts)]):
            ld = profile.layers.get(n)
            li = layout.find_layer(*ld) if ld else None
            self.reg[n] = l2n.make_layer(li, n) if li is not None else l2n.make_layer(n)
            l2n.connect(self.reg[n])
        for c in cuts:
            l2n.connect(self.reg[c.name], self.reg[c.below])
            l2n.connect(self.reg[c.name], self.reg[c.above])
        l2n.extract_netlist()
        self.um = layout.dbu

    def net(self, layer: str, box: list[float]):
        """The net at the centre of `box` (um) on `layer`, lifted through its pins as far up as they reach, or None where
        there is no shape: (subcircuit path, net, whether the net is one of several outer nets joined only inside a
        sub-cell, which then compares unequal although it is connected)."""
        path: list = []
        net = self.l2n.probe_net(self.reg[layer], kdb.DPoint((box[0] + box[2]) / 2, (box[1] + box[3]) / 2), path)
        joined = False
        while net is not None and path:
            outers = [o for p in net.each_pin() if (o := path[-1].net_for_pin(p.pin_id())) is not None]
            if not outers:
                break
            joined |= len({(o.circuit().name, o.cluster_id) for o in outers}) > 1
            net, path = outers[0], path[:-1]
        return None if net is None else (tuple(sc.id() for sc in path), net, joined)

    @staticmethod
    def key(found) -> tuple | None:
        return None if found is None else (found[0], found[1].circuit().name, found[1].cluster_id)

    def length(self, found, layer: str) -> float:
        """The perimeter (um) of the net's shapes on `layer`, those of its subcircuits included."""
        return self.l2n.shapes_of_net(found[1], self.reg[layer], True).merged().perimeter() * self.um


def process_order(layout: kdb.Layout, cell: kdb.Cell, profile, violations: list[dict]) -> None:
    """For each violation (antenna_violations, in um), what of its plane's metal is on the gate while that plane is
    etched: the conductors up to it and the cuts between them only (a via to a higher layer does not exist yet). Sets
    v["process_order"] = {"antenna_rect": "connected" | "not_connected" (LATER_LAYER) | "unknown" (a net joined to
    others only inside a sub-cell, which a hierarchical comparison cannot settle), "on_gate_um": the perimeter of the
    plane's metal on the gate at that step, "on_net_um": that of the whole net's on the plane}; left out when it cannot
    tell (no stack, a plane or a point it cannot place). "connected" means only that the reported rectangle is on the
    gate: a small on_gate_um / on_net_um share still says most of the plane's metal is not. Magic's antennacheck counts metal that reaches the gate
    only through a higher layer (a router's layer change, an antenna jumper), so its ratio then includes metal that a
    process-order check leaves out. This does not compute the ratio again: a finding stays a finding."""
    st = profile.stack if profile is not None else None
    if st is None or not violations:
        return
    order = [c.name for c in st.conductors]
    plans: dict[str, list[dict]] = {}
    for v in violations:
        if v.get("gate") and v.get("antenna") and _PLANES.get(v.get("plane") or "") in order:
            plans.setdefault(_PLANES[v["plane"]], []).append(v)
    full = _Stage(layout, cell, profile, order[-1]) if plans else None
    for top, vs in plans.items():
        stage = _Stage(layout, cell, profile, top)
        for v in vs:
            g, a, n = stage.net(st.poly, v["gate"]), stage.net(top, v["antenna"]), full.net(top, v["antenna"])
            if g is None or a is None or n is None:
                continue
            same = stage.key(g) == stage.key(a)
            v["process_order"] = {"antenna_rect": "connected" if same else "unknown" if g[2] or a[2] else "not_connected",
                                  "on_gate_um": round(stage.length(g, top), 2), "on_net_um": round(full.length(n, top), 2)}


PROCESS_ORDER_MAX_BYTES = 1 << 30      # one KLayout extraction per violated plane, plus one: about a minute on a 110 MB
                                       # Caravel wrapper; a larger GDS gets the findings without the evidence


def antenna_summary(path: Path, profile=None) -> dict:
    """The summary of a Magic antenna job (its folder): the violations, worst ratio first, and the DRC
    summary of the result.tsv it writes (one rule per violation, its marker on the gate). Raises when antennacheck
    did not finish: no result is not a pass. With the PDK's `profile`, each violation says whether its antenna
    rectangle is on the gate in the process order (process_order)."""
    log = (path / "log.txt").read_text(errors="replace")
    if "ANTENNA_DONE" not in log or "antennacheck finished" not in log:
        raise RuntimeError("Magic's antennacheck did not finish (see the job's log)")
    found = antenna_violations(log, (path / "nets.tsv").read_text(errors="replace"))
    found.sort(key=lambda v: -(v["ratio"] or 0))
    extra: dict = {}
    gds = path / "input.gds"
    if found and profile is not None and gds.is_file() and gds.stat().st_size > PROCESS_ORDER_MAX_BYTES:
        extra["process_order_skipped"] = (f"input.gds is {gds.stat().st_size / 2**20:.0f} MiB, above "
                                          f"{PROCESS_ORDER_MAX_BYTES / 2**20:.0f} MiB: no process-order evidence")
    elif found and profile is not None and gds.is_file():
        try:
            ly = kdb.Layout()
            ly.read(str(path / "input.gds"))
            process_order(ly, ly.top_cell(), profile, found)
        except Exception as e:                     # the violations stand without it
            extra["process_order_error"] = f"{type(e).__name__}: {e}"
        if (later := sum((v.get("process_order") or {}).get("antenna_rect") == "not_connected" for v in found)):
            extra["process_order"] = {
                "not_connected": later, "checked": sum("process_order" in v for v in found),
                "why": LATER_LAYER.format(plane="its plane") + ". Each such finding still counts: confirm with "
                       "OpenROAD's antenna check of the same layout (a LibreLane run's antenna report) before you waive it "
                       "with that evidence, or route the wire so that no higher layer joins it to the gate"}
    with open(path / "result.tsv", "w") as f:
        for v in found:
            box = v["gate"] or v["antenna"] or [0, 0, 0, 0]
            why = (f"{v['net'] or 'unnamed net'} into {v['instance'] or 'a gate'}: antenna ratio {_num(v['ratio'])} "
                   f"> {_num(v['limit'])} on {v['plane']} (antenna.{v['plane']})")
            if (v.get("process_order") or {}).get("antenna_rect") == "not_connected":
                why += "; " + LATER_LAYER.format(plane=v["plane"])
            f.write("\t".join([why, *map(str, box)]) + "\n")
    return {**drc_summary(path / "result.tsv"), "total": len(found), "violations": found, **extra}
