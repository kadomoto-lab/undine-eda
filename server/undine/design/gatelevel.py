"""A schematic of standard cells as a gate-level (structural) Verilog netlist (docs/guide/rtl.md, "From a schematic").

A cell drawn from the PDK's standard cells (sky130_stdcells/nand2_1.sym and the like, with their supply pins as the
VPWR / VGND / VPB / VNB parameters) is written as one Verilog module of the same name: its ports in the schematic's
order, one wire per inner net, one instance per standard cell with every pin connected by name. The power pins are
inside `ifdef USE_POWER_PINS`, as in the PDK's own powered netlists: LibreLane reads the module without them and
connects the supplies itself, Verilator with -DUSE_POWER_PINS and the PDK's models sees them.

    module sar_logic (
    `ifdef USE_POWER_PINS
        inout vdd,
        inout vss,
    `endif
        input clk,
        output clkc
    );
        wire op;
        sky130_fd_sc_hd__buf_2 xbop (
    `ifdef USE_POWER_PINS
            .VGND(vss), .VNB(vss), .VPB(vdd), .VPWR(vdd),
    `endif
            .A(outp), .X(op));
    endmodule

The netlist is the schematic's, not a synthesis of it: nothing is added, removed or resized here. A run that takes
it as its input (librelane.py, flow source "schematic") keeps it so. What cannot be written is refused with the reason
(an instance that is not a standard cell of the PDK, a symbol that is missing); what can but may not be meant is a
warning: an input pin on a supply (a constant the schematic should take from a tie cell; written as 1'b1 / 1'b0), a
pin alone on its net (an output left open is written unconnected), an inner net with no output on it. A LibreLane run
from the schematic refuses the first and the last (librelane.requirements): it only elaborates the netlist, inserts no
tie cell, and the layout would leave those inputs unconnected.
"""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

from undine.pdks.pdkprofile import PHYSICAL_CELLS
from undine.schematics import netlist as netlistmod, schematic, xschem
from undine.store import cellpath

POWER_DEFINE = "USE_POWER_PINS"
# the supply pins of a standard cell that carry the supply (1) or the ground (0)
HIGH_PINS = {"VPWR", "VPB", "VDD", "VNW"}
LOW_PINS = {"VGND", "VNB", "VSS", "VPW"}
PORT_DIRS = {"ipin": "input", "opin": "output", "iopin": "inout"}
_SIMPLE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")
KEYWORDS = set("""
always and assign automatic begin buf bufif0 bufif1 case casex casez cell cmos config deassign default defparam design
disable edge else end endcase endconfig endfunction endgenerate endmodule endprimitive endspecify endtable endtask event
for force forever fork function generate genvar highz0 highz1 if ifnone incdir include initial inout input instance
integer join large liblist library localparam macromodule medium module nand negedge nmos nor noshowcancelled not
notif0 notif1 or output parameter pmos posedge primitive pull0 pull1 pulldown pullup pulsestyle_onevent
pulsestyle_ondetect rcmos real realtime reg release repeat rnmos rpmos rtran rtranif0 rtranif1 scalared
showcancelled signed small specify specparam strong0 strong1 supply0 supply1 table task time tran tranif0 tranif1 tri
tri0 tri1 triand trior trireg unsigned use uwire vectored wait wand weak0 weak1 while wire wor xnor xor
logic bit byte int shortint longint var type typedef struct union enum interface endinterface package endpackage
import export class endclass program endprogram property endproperty sequence endsequence assert assume cover
always_comb always_ff always_latch unique priority final alias bind chandle const context extern forkjoin global
iff inside intersect join_any join_none local matches modport new null packed protected pure rand randc randcase
randsequence ref return shortreal solve static string super tagged this throughout timeprecision timeunit
virtual void wait_order wildcard with within do foreach break continue clocking endclocking
""".split())


def ident(name: str) -> str:
    """A net, port or instance name as a Verilog identifier: as it is when it is a simple one, else escaped."""
    return name if _SIMPLE.match(name) and name not in KEYWORDS else f"\\{name} "


def cell_name(dev: schematic.Device, props: dict) -> str | None:
    """The cell an instance netlists as, if it may be a standard cell (layouts.sdl's reading of the PDK's symbols)."""
    from undine.layouts.sdl import _stdcell_name
    return _stdcell_name(dev, props)


def export(sch: Path, resolver: xschem.SymbolResolver, cell: str, is_stdcell, supplies: dict[str, str] | None = None) -> dict:
    """The gate-level Verilog of schematic `sch` (module `cell`).

    `is_stdcell(name)`: whether a cell name is one of the PDK's standard cells (Profile.stdcell). `supplies`: the cell
    intent's {net: supply | ground}; a net that only supply parameters name is a supply too, its role from the pins.
    Returns {"module", "text", "cells": {cell: count}, "instances", "ports": [(name, direction)], "power_ports",
    "supplies": {net: supply | ground}, "supply_nets": [the nets on the cells' supply pins], "constants": [{pin, net,
    value}: an input on a supply], "undriven": [{net, pins}: an inner net only inputs are on], "warnings"};
    ValueError lists what keeps the schematic from being written."""
    conn = netlistmod.connectivity(sch, resolver, cell, write=False)
    problems = [w for w in conn.warnings if w.startswith("missing symbol")]
    insts = []                          # (name, cell, {pin: net}, {power pin: net})
    power_role: dict[str, str] = dict(supplies or {})
    for dev in conn.devices:
        props = schematic.inst_props(dev.comp, dev.sym)
        name = cell_name(dev, props)
        if not name or not is_stdcell(name):
            problems.append(f"{dev.name} ({dev.comp.sym}) is not a standard cell of the PDK")
            continue
        power = netlistmod.supply_params(dev.sym, dev.comp.props)
        for pin, net in power.items():
            if net not in power_role and pin.upper() in HIGH_PINS | LOW_PINS:
                power_role[net] = "supply" if pin.upper() in HIGH_PINS else "ground"
        insts.append((dev.name, name, dict(dev.nets), power))
    if problems:
        raise ValueError(f"{cell} cannot be written as a gate-level netlist: " + "; ".join(problems))
    if not insts:
        raise ValueError(f"{cell} has no standard cells")

    warnings: list[str] = []
    ports = [(n, PORT_DIRS.get(t, "inout")) for n, t in conn.ports]
    port_names = {n for n, _ in ports}
    power_nets = set(power_role)
    signal_ports = [(n, d) for n, d in ports if n not in power_nets]
    power_ports = [n for n, _ in ports if n in power_nets]
    pins_on: Counter = Counter(net for _, _, pins, _ in insts for net in pins.values())
    sym_dirs = {}
    for dev in conn.devices:
        if dev.sym is not None:
            sym_dirs[dev.name] = {p.name: p.dir for p in schematic.sym_pins(dev.sym)}

    wires = sorted({net for _, _, pins, _ in insts for net in pins.values()
                    if net not in port_names and net not in power_nets and pins_on[net] > 1}, key=_natural)
    # an inner net is driven when a pin on it is an output (or a pin of no known direction)
    readers: dict[str, list[str]] = {}
    driven: set[str] = set()
    for name, _, pins, _ in insts:
        for pin, net in pins.items():
            if (sym_dirs.get(name) or {}).get(pin) == "in":
                readers.setdefault(net, []).append(f"{name}.{pin}")
            else:
                driven.add(net)
    undriven = [{"net": n, "pins": readers[n]} for n in sorted(readers, key=_natural)
                if n not in driven and n not in port_names and n not in power_nets]
    constants = []
    body = []
    for name, cname, pins, power in insts:
        conns = []
        for pin, net in pins.items():
            if net in power_nets:
                const = "1'b1" if power_role[net] == "supply" else "1'b0"
                warnings.append(f"{name}.{pin} is on the {power_role[net]} {net}: written as {const} (a tie cell "
                                "gives a constant input its own driver)")
                constants.append({"pin": f"{name}.{pin}", "net": net, "value": const})
                conns.append(f".{pin}({const})")
            elif net not in port_names and pins_on[net] <= 1:
                if (sym_dirs.get(name) or {}).get(pin) == "out":
                    conns.append(f".{pin}()")          # an output nothing reads: left open
                else:
                    warnings.append(f"{name}.{pin} is the only pin on net {net}")
                    conns.append(f".{pin}({ident(net)})")
                    wires.append(net)
            else:
                conns.append(f".{pin}({ident(net)})")
        pwr = [f".{p}({ident(n)})" for p, n in sorted(power.items())]
        lines = [f"    {cname} {ident(name)} ("]
        if pwr:                                        # a cell of supply pins alone (decap, tap): no comma after them
            lines += [f"`ifdef {POWER_DEFINE}", "        " + ", ".join(pwr) + ("," if conns else ""), "`endif"]
        lines.append("        " + ", ".join(conns) + ");")
        body.append("\n".join(lines))
    for u in undriven:
        if len(u["pins"]) > 1:
            warnings.append(f"net {u['net']} has no driver (only inputs: {', '.join(u['pins'])})")
    if ident(cell) != cell:
        warnings.append(f"the cell's name {cell} is no plain Verilog identifier (a keyword?): the module is \\{cell}, "
                        "which a flow's DESIGN_NAME does not match")
    unused_ports = [n for n, _ in signal_ports if pins_on[n] == 0]
    if unused_ports:
        warnings.append(f"ports on no standard cell: {', '.join(unused_ports)}")

    head = [f"// {cell}: the gate-level netlist of its schematic, written by Undine; every standard cell as drawn",
            "`timescale 1ns / 1ps", f"module {ident(cell)} ("]
    if power_ports:
        head.append(f"`ifdef {POWER_DEFINE}")
        decl = [f"    inout {ident(n)}" for n in power_ports]
        head += [d + "," for d in decl[:-1]] + [decl[-1] + ("," if signal_ports else "")]
        head.append("`endif")
    decl = [f"    {d} {ident(n)}" for n, d in signal_ports]
    head += [d + "," for d in decl[:-1]] + decl[-1:]
    head.append(");")
    text = "\n".join(head + [f"    wire {ident(w)};" for w in dict.fromkeys(wires)] + body + ["endmodule", ""])
    return {"module": cell, "text": text, "cells": dict(sorted(Counter(c for _, c, _, _ in insts).items())),
            "instances": len(insts), "ports": signal_ports, "power_ports": power_ports,
            "supplies": {n: power_role[n] for n in sorted(power_nets)},
            "supply_nets": sorted({n for _, _, _, power in insts for n in power.values()}, key=_natural),
            "constants": constants, "undriven": undriven, "warnings": list(dict.fromkeys(warnings))}


def _natural(s: str):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s)]


# ------------------------------------------------------------------ the netlist a run came back with


_INST = re.compile(r"^\s*([A-Za-z_][\w$]*)\s+(?:#\s*\(.*?\)\s*)?(\\\S+|[A-Za-z_][\w$\[\].]*)\s*\(", re.M | re.S)
# the cells a place-and-route run adds that do nothing logical: wells / rails / fill / spare capacitance, antenna diodes
PHYSICAL = re.compile(PHYSICAL_CELLS, re.I)


def instances(text: str) -> dict[str, str]:
    """{instance: cell} of the standard cells in a Verilog netlist (a run's final .nl.v)."""
    src = re.sub(r"//[^\n]*|/\*.*?\*/", " ", text, flags=re.S)
    out = {}
    for m in _INST.finditer(src):
        cell, inst = m.group(1), m.group(2).strip()
        if cell in ("module", "assign", "wire", "input", "output", "inout", "reg") or "__" not in cell:
            continue
        out[inst.lstrip("\\")] = cell
    return out


def physical(cell: str) -> bool:
    """A cell a run adds for the layout alone (fill, tap, decap, antenna diode)."""
    return bool(PHYSICAL.search(cell))


def compare(drawn: dict[str, str], built: dict[str, str]) -> dict:
    """What a run did to a schematic's netlist: the logical cells it added, removed or changed (the physical ones it
    adds are counted apart; those the schematic draws, an antenna diode or a decap, are compared as the others). {"kept": bool, "added", "removed", "changed", "physical": {cell: count}}."""
    logical = {i: c for i, c in built.items() if not physical(c) or i in drawn}   # a diode the schematic draws is its
    added = sorted(i for i in logical if i not in drawn)
    removed = sorted(i for i in drawn if i not in logical)
    changed = sorted(i for i in drawn if i in logical and logical[i] != drawn[i])
    return {"kept": not (added or removed or changed),
            "added": [f"{i} ({logical[i]})" for i in added][:50], "removed": [f"{i} ({drawn[i]})" for i in removed][:50],
            "changed": [f"{i}: {drawn[i]} -> {logical[i]}" for i in changed][:50],
            "counts": {"drawn": len(drawn), "logical": len(logical), "added": len(added), "removed": len(removed),
                       "changed": len(changed)},
            "physical": dict(sorted(Counter(c for i, c in built.items() if i not in logical).items()))}


def of_cell(prj, lib: str, cell: str, supplies: dict[str, str] | None = None) -> dict:
    """export() of a project cell's schematic with the project's PDK, or {"error": why not}."""
    try:
        sch = prj.library(lib).cell_path(cell, ".sch")
    except KeyError as e:
        return {"error": str(e).strip("'\"")}
    if not sch.is_file():
        return {"error": f"{lib}/{cell} has no schematic"}
    if prj.pdk is None or not prj.pdk.profile.stdcells:
        return {"error": "the project's PDK has no standard cells"}
    try:
        out = export(sch, xschem.SymbolResolver(prj.symbol_paths()), cell,
                     lambda n: prj.pdk.profile.stdcell(n) is not None, supplies)
    except (ValueError, KeyError) as e:
        return {"error": str(e).strip("'\"")}
    return {**out, "tie_cell": prj.pdk.profile.stdcell_tie}


# ------------------------------------------------------------------ Verilator: a gate-level netlist with the cells' models


_CALL = re.compile(r"\b([A-Za-z_][\w$]*)\s+(?:#\s*\(.*?\)\s*)?\\?[A-Za-z_][\w$\[\].]*\s*\(", re.S)


# Only the generated-model path needs module-level reachability. Keep the installed-model path below intact.
_RTL_UNIT = re.compile(
    r"\b(?P<kind>module|macromodule|interface|program|primitive|checker)\s+"
    r"(?:(?:automatic|static)\s+)?(?P<name>[A-Za-z_]\w*)\b(?P<body>.*?)"
    r"\bend(?:module|(?P=kind))\b", re.S)


def _functional_inputs(prj, lib, top, schematics, files, profile) -> dict:
    from undine.design import functional_models, intent, rtl

    lib_dir = prj.library(lib).path
    deps = rtl.dependency_libs(prj, lib)
    modules, source_defs, source_texts = {}, {}, {}
    dependency_sources = {}
    for owner, directory in deps.items():
        try:
            dependency_sources[owner] = rtl.sources(directory)
        except cellpath.FlatLayoutError:
            continue
    for owner, paths in [(None, files), *dependency_sources.items()]:
        for file in paths:
            text = rtl._bare(file.read_text(errors="replace"))
            source_texts[file] = text
            source_defs[file] = rtl.definitions(text)
            always = set(rtl.definitions(rtl._unconditional(text)))
            for unit in _RTL_UNIT.finditer(text):
                name = unit["name"]
                if name in source_defs[file]:
                    modules.setdefault(name, []).append((owner, file, unit["body"], name in always))

    generated, schem, taken, used = {}, {}, {}, set()
    seen, reached, absent, todo = set(), set(), {}, [(None, top, None)]
    standard_cells = prj.pdk.profile.stdcell
    saw_standard_cell = False
    conflicts = []
    while todo:
        at, name, caller = todo.pop()
        if (at, name) in seen:
            continue
        seen.add((at, name))
        standard = standard_cells(name) is not None
        saw_standard_cell |= standard
        candidates = modules.get(name, [])
        local = [entry for entry in candidates if entry[0] is None]
        same_dep = [entry for entry in candidates if at is not None and entry[0] == at]
        if same_dep and not standard:
            # Like rtl.resolve: a dependency's internal helpers belong to that library.
            candidates = same_dep
        elif local:
            candidates = local
        elif name in schematics:
            if name not in schem:
                res = of_cell(prj, lib, name, intent.load(intent.path_of(lib_dir, name))["supplies"])
                if res.get("error"):
                    raise ValueError(f"Cannot netlist schematic {name}: {res['error']}")
                generated[f"{name}.v"] = res["text"]
                schem[name] = "schematic"
                todo.extend((None, c, None) for c in res["cells"])
            continue
        if candidates:
            owner, file, _, _ = candidates[0]
            if (standard and len(candidates) > 1) or len({entry[0] for entry in candidates}) > 1:
                places = ", ".join(f"{n or lib}/{f.name}" for n, f, _, _ in candidates)
                conflicts.append(f"module {name} is defined more than once: {places}")
            if standard and not candidates[0][3]:
                conflicts.append(f"Standard-cell module {name} has only a conditional RTL definition")
            reached.add(file)
            if owner is not None:
                taken[file] = owner
            # Multiple alternative definitions in one ordinary RTL file can be valid after preprocessing.
            # Follow all branches in that file; Verilator decides which definition to compile.
            for _, candidate_file, body, _ in candidates:
                if candidate_file == file:
                    todo.extend((owner, m, file) for m in rtl.instantiated(body))
        elif standard:
            used.add(name)
        elif caller is not None:
            absent.setdefault(name, caller)

    if not saw_standard_cell and not generated:
        # Preserve ordinary RTL's whole-file dependency traversal and diagnostics exactly.
        dep = rtl.resolve(lib_dir, top, deps, own=files, name=lib)
        return {"generated": {}, "models": [], "defines": [], "cells": {}, "dependencies": dep}
    if conflicts:
        raise rtl.SourceError(conflicts[0])
    # A partially used dependency file is still passed whole, so it must not redefine another source.
    compiled_defs = {m for f in files for m in source_defs[f]} | set(schem)
    for file, owner in taken.items():
        conflict = sorted(compiled_defs.intersection(source_defs[file]))
        if conflict:
            raise rtl.SourceError(f"{owner}/{file.name} duplicates module(s) {', '.join(conflict)}")
        compiled_defs.update(source_defs[file])
    overlap = sorted(used & compiled_defs)
    if overlap:
        raise rtl.SourceError(f"Cannot generate model(s) for already defined module(s) {', '.join(overlap)}")
    missing = rtl.missing_modules(lib_dir, lib, deps, dependency_sources, source_texts, reached, absent)
    dep = rtl.DepRtl([(owner, f) for f, owner in taken.items()], {n: deps[n] for n in dict.fromkeys(taken.values())},
                     missing)
    out = {"generated": generated, "models": [], "defines": [], "cells": schem, "dependencies": dep}
    if used:
        compiled = [source_texts[f] for f in [*files, *taken]]
        if any(re.search(r"(?m)^\s*`define\s+USE_POWER_PINS\b", text) for text in compiled):
            raise ValueError("Generated standard-cell models have no power ports; turn off USE_POWER_PINS")
        if any(rtl._INCLUDE.search(text) for text in compiled):
            raise ValueError("Automatic standard-cell models require explicit RTL sources without includes; "
                             "use project RTL models for " + ", ".join(sorted(used)))
        model, meta, warnings = functional_models.models(prj.pdk, profile, used)
        out.update(functional_verilog=model, functional_model=meta, model_warnings=warnings, stdcells=len(used))
    return out


def rtl_inputs(prj, lib: str, top: str) -> dict:
    """What a Verilator lint or simulation of `top` in library `lib` reads besides the library's RTL files: the
    gate-level netlists of the library's cells that have a schematic and no RTL and that the RTL instantiates (`top`
    itself when it is one), and the PDK's Verilog models of the standard cells any of them instantiates, with the
    defines they are read with (Profile.stdcell_verilog). A standard cell the RTL defines itself (a stub) is read from
    the RTL: no models for it, and none at all when the RTL defines every one it uses. The modules the top needs
    that the library does not define come from the project's dependency libraries (rtl.resolve: only the files of
    the modules it instantiates, transitively). {"generated": {file: text}, "models": [Path], "defines": [...],
    "cells": {cell: from}, "dependencies": rtl.DepRtl}; ValueError when a netlist that is needed cannot be written,
    or the PDK has no models of a standard cell that is instantiated; rtl.SourceError (a ValueError) when a module
    the top needs is defined in two dependency libraries (one defined in none is listed in DepRtl.missing, and
    Verilator reports it)."""
    from undine.design import intent, rtl
    lib_dir = prj.library(lib).path
    files = rtl.sources(lib_dir)
    pdk = prj.pdk
    schematics = {c for c, views in cellpath.cells_in(lib_dir).items() if ".sch" in views}
    if pdk is not None and pdk.profile.stdcell_functional is not None:
        return _functional_inputs(prj, lib, top, schematics, files, pdk.profile.stdcell_functional)
    dep = rtl.resolve(lib_dir, top, rtl.dependency_libs(prj, lib), own=files, name=lib,
                      known=lambda m: m in schematics or (pdk is not None and pdk.profile.stdcell(m) is not None))
    files = [*files, *dep.paths()]
    texts = [re.sub(r"//[^\n]*|/\*.*?\*/", " ", f.read_text(errors="replace"), flags=re.S) for f in files]
    defined = {m for t in texts for m in rtl.modules(t)}
    out: dict = {"generated": {}, "models": [], "defines": [], "cells": {}, "dependencies": dep}
    wanted = [] if top in defined or rtl.find_file(lib_dir, top) else [top]
    for cell in sorted(schematics):
        if cell in defined or cell in wanted:
            continue
        if any(re.search(rf"\b{re.escape(cell)}\s*(#\s*\(.*?\)\s*)?[A-Za-z_]\w*\s*\(", t, re.S) for t in texts):
            wanted.append(cell)
    for cell in wanted:
        if not cellpath.cell_file(lib_dir, cell, ".sch").is_file():
            continue
        res = of_cell(prj, lib, cell, intent.load(intent.path_of(lib_dir, cell))["supplies"])
        if res.get("error") and cell == top:
            raise KeyError(f"no RTL for {top}, and its schematic is no gate-level netlist: {res['error']}")
        if res.get("error"):
            raise ValueError(res["error"])
        out["generated"][f"{cell}.v"] = res["text"]
        out["cells"][cell] = "schematic"
        texts.append(res["text"])
    used = sorted({m.group(1) for t in texts for m in _CALL.finditer(t)
                   if m.group(1) not in defined and pdk.profile.stdcell(m.group(1))}) if pdk is not None else []
    if used:
        if not pdk.profile.stdcell_verilog:
            raise ValueError(f"{pdk.name} has no Verilog models of its standard cells here ({', '.join(used[:5])} ...)")
        for lib_name in sorted({pdk.profile.stdcell(c)[0] for c in used}):
            for rel in pdk.profile.stdcell_verilog:
                f = pdk.root / rel.format(lib=lib_name)
                if not f.is_file():
                    raise ValueError(f"the PDK has no {f.name} ({f})")
                if f not in out["models"]:
                    out["models"].append(f)
        out["defines"] = list(pdk.profile.stdcell_verilog_defines)
        out["stdcells"] = len(used)
    return out


# ------------------------------------------------------------------ a run's powered netlist as an LVS reference

_VTOK = re.compile(r"\\\S+|[A-Za-z_][\w$]*|\d+'[sS]?[bBhHdDoO][0-9a-fA-FxXzZ_?]+|\d+|\S")
_DECL = {"input", "output", "inout", "wire", "reg", "tri", "supply0", "supply1", "logic"}


class _Module:
    def __init__(self, name: str):
        self.name, self.ports, self.ranges, self.insts, self.assigns = name, [], {}, [], []
        self.consts = 0                                  # constants read (each bit its own net: _vbits)

    def bits(self, name: str) -> list[str]:
        r = self.ranges.get(name)
        if r is None:
            return [name]
        hi, lo = r
        step = -1 if hi >= lo else 1
        return [f"{name}[{i}]" for i in range(hi, lo + step, step)]


def _vident(t: str) -> str:
    return t[1:] if t.startswith("\\") else t


def _vparse(text: str) -> dict[str, _Module]:
    """The modules of a structural Verilog netlist (what LibreLane writes as <top>.pnl.v): ports with their ranges,
    instances with their named connections, assigns. Directives are dropped (an `ifdef'd block is read)."""
    text = re.sub(r"//[^\n]*|/\*.*?\*/|\(\*.*?\*\)", " ", text, flags=re.S)
    text = re.sub(r"(?m)^\s*`.*$", " ", text)
    t = _VTOK.findall(text)
    mods: dict[str, _Module] = {}
    i, n = 0, len(t)

    def rng(k: int) -> tuple[tuple[int, int], int]:
        if not (t[k + 1].isdigit() and t[k + 2] == ":" and t[k + 3].isdigit() and t[k + 4] == "]"):
            raise ValueError(f"cannot read the range {' '.join(t[k:k + 5])}: a netlist with numeric ranges only")
        return (int(t[k + 1]), int(t[k + 3])), k + 5

    while i < n:
        if t[i] != "module":
            i += 1
            continue
        m = _Module(_vident(t[i + 1]))
        i += 2
        if t[i] == "#":                                  # module parameters: not in a netlist, skipped
            depth, i = 0, i + 1
            while True:
                depth += {"(": 1, ")": -1}.get(t[i], 0)
                i += 1
                if depth == 0:
                    break
        if t[i] == "(":                                  # the header: names, or ANSI declarations with ranges
            cur = None
            i += 1
            while t[i] != ")":
                if t[i] in _DECL or t[i] == "signed":
                    if t[i] in ("input", "output", "inout"):
                        cur = None
                    i += 1
                elif t[i] == "[":
                    cur, i = rng(i)
                elif t[i] == ",":
                    i += 1
                else:
                    m.ports.append(_vident(t[i]))
                    if cur:
                        m.ranges[_vident(t[i])] = cur
                    i += 1
            i += 1
        i += 1                                           # ;
        while t[i] != "endmodule":
            kw = t[i]
            if kw in _DECL:
                i += 1
                cur = None
                while t[i] != ";":
                    if t[i] == "[":
                        cur, i = rng(i)
                        continue
                    if t[i] not in (",", "signed") and t[i] not in _DECL:
                        if cur:
                            m.ranges[_vident(t[i])] = cur
                        if t[i] == "=":                  # wire a = b;
                            raise ValueError(f"{m.name}: a declaration with an assignment is not read; use assign")
                    i += 1
                i += 1
            elif kw == "assign":
                j = t.index(";", i)
                eq = t.index("=", i)
                m.assigns.append((t[i + 1:eq], t[eq + 1:j]))
                i = j + 1
            else:                                        # CELL [#(...)] NAME ( .PIN(expr), ... );
                cell = _vident(kw)
                i += 1
                if t[i] == "#":
                    depth, i = 0, i + 1
                    while True:
                        depth += {"(": 1, ")": -1}.get(t[i], 0)
                        i += 1
                        if depth == 0:
                            break
                name = _vident(t[i])
                i += 1
                if t[i] != "(":
                    raise ValueError(f"{m.name}: cannot read the statement at {cell} {name} {t[i]}")
                conns: dict[str, list[str]] = {}
                k = i + 1
                while t[k] != ")":
                    if t[k] == ".":
                        pin = _vident(t[k + 1])
                        if t[k + 2] != "(":
                            raise ValueError(f"{m.name}/{name}: pin {pin} without a connection")
                        d, e = 1, k + 3
                        while d:
                            d += {"(": 1, ")": -1}.get(t[e], 0)
                            e += 1
                        conns[pin] = t[k + 3:e - 1]
                        k = e
                    elif t[k] == ",":
                        k += 1
                    else:
                        raise ValueError(f"{m.name}/{name} ({cell}): connections by position are not read, only by name")
                m.insts.append((cell, name, conns))
                i = k + 2                                # ) ;
        mods[m.name] = m
        i += 1
    return mods


def _vbits(m: _Module, toks: list[str]) -> list[str]:
    """The nets of a connection expression, MSB first."""
    if not toks:
        return []
    if toks[0] == "{":
        out, cur, depth = [], [], 0
        for x in toks[1:-1]:
            if x == "," and depth == 0:
                out += _vbits(m, cur)
                cur = []
                continue
            depth += {"{": 1, "}": -1}.get(x, 0)
            cur.append(x)
        return out + _vbits(m, cur)
    if re.match(r"\d+'", toks[0]) or toks[0].isdigit():
        # a constant no tie cell drives (assign io_oeb[3] = 1'b0): nothing connects it in the layout, so each bit is
        # a net of its own
        width = int(toks[0].split("'")[0]) if "'" in toks[0] else 1
        m.consts += width
        return [f"undine_const_{m.consts - width + k}" for k in range(width)]
    name = _vident(toks[0])
    if len(toks) == 1:
        return m.bits(name)
    if toks[1] == "[" and len(toks) == 4 and toks[2].isdigit():
        return [f"{name}[{toks[2]}]"]
    if toks[1] == "[" and len(toks) == 6 and toks[3] == ":":
        hi, lo = int(toks[2]), int(toks[4])
        step = -1 if hi >= lo else 1
        return [f"{name}[{x}]" for x in range(hi, lo + step, step)]
    raise ValueError(f"{m.name}: cannot read the connection {' '.join(toks)}")


def powered_spice(texts: list[str], top: str, pins_of) -> tuple[str, dict]:
    """A SPICE netlist of the structural Verilog `texts` (a LibreLane run's powered netlists: the top's
    final/pnl/<top>.pnl.v and those of the macros it places) for LVS: one .subckt per module under `top` (children
    first), its ports bit-blasted (`io_in[3]`, the names of the layout's pin labels), one X line per standard cell with
    its nets in the order of the cell's SPICE pins (`pins_of(cell)`: the pins, None when it is no standard cell), one
    per macro in the order of its module's port bits, an assign's two sides one net (a port keeps its name), an open pin
    a net of its own, as is each bit of a constant (no tie cell drives it: nothing connects it in the layout). Ports of
    a placed module an assign makes one net (assign y2 = y1) are one port, the first: the others leave the .subckt
    line, and the module placing it joins what it connects to them (the comparison is flat: only the nets count).
    Such ports of `top` are a ValueError: Magic's extraction names their net once, after one of the labels, and
    Netgen's pin matching fails. The standard cells stay
    calls: the LVS reference adds their definitions and leaves out the physical ones (checks/stdcells.py). Returns the
    text and {"modules": [...], "instances": n, "shorted_ports": {module: {port bit left out: the one kept}} when any}.
    ValueError for a cell that is neither a module of `texts` nor a standard cell, a construct a netlist does not
    have."""
    mods: dict[str, _Module] = {}
    for text in texts:
        mods.update(_vparse(text))
    if top not in mods:
        raise ValueError(f"the netlists define no module {top}")
    order: list[str] = []

    def visit(name: str, stack: tuple[str, ...]) -> None:
        if name in order:
            return
        if name in stack:
            raise ValueError(f"module {name} instantiates itself ({' > '.join(stack)})")
        for cell, inst, _ in mods[name].insts:
            if cell in mods:
                visit(cell, stack + (name,))
        order.append(name)
    visit(top, ())
    pins_cache: dict[str, list[str] | None] = {}
    out, count = [], 0
    shorted: dict[str, dict[str, str]] = {}              # module -> {port bit left out: the port bit it is one net with}
    for name in order:
        m = mods[name]
        up: dict[str, str] = {}

        def find(x: str) -> str:
            while up.get(x, x) != x:
                x = up[x]
            return x

        def join(a: str, b: str) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                up[ra] = rb
        for lhs, rhs in m.assigns:
            lb, rb = _vbits(m, lhs), _vbits(m, rhs)
            if len(lb) != len(rb):
                raise ValueError(f"{name}: assign of {len(rb)} bits to {len(lb)}")
            for a, b in zip(lb, rb):
                join(a, b)
        conns_of: list[list[tuple[str, str | None]]] = []  # per macro instance: (port bit, net or None)
        for cell, inst, conns in m.insts:
            if cell not in mods:
                conns_of.append([])
                continue
            pairs = []
            for p in mods[cell].ports:
                want = mods[cell].bits(p)
                got = _vbits(m, conns[p]) if conns.get(p) else [None] * len(want)
                if len(got) != len(want):
                    raise ValueError(f"{name}/{inst}: {len(got)} nets on port {p} of {cell}, which has {len(want)} bits")
                pairs += list(zip(want, got))
            got = dict(pairs)
            for gone, kept in shorted.get(cell, {}).items():    # ports one net inside the macro: one net here too
                if got[gone] is not None and got[kept] is not None:
                    join(got[gone], got[kept])
                elif got[gone] is not None:
                    pairs = [(w, got[gone] if w == kept else x) for w, x in pairs]
            conns_of.append([(w, x) for w, x in pairs if w not in shorted.get(cell, {})])
        portbits = [b for p in m.ports for b in m.bits(p)]
        rep: dict[str, str] = {}                         # a net's root -> the first port bit on it
        gone: dict[str, str] = {}
        for b in portbits:
            r = find(b)
            if r in rep:
                gone[b] = rep[r]
            else:
                rep[r] = b
        if gone and name == top:
            # Magic's extraction gives such a net one of the labels' names, which one by its own rules, and Netgen then
            # fails pin matching: say so instead
            raise ValueError(f"ports {', '.join(f'{a} and {b}' for a, b in gone.items())} of {top} are one net (assign): "
                             "Magic's extraction names that net once, so Magic + Netgen LVS cannot match both pins; "
                             "drive each port from its own buffer, or compare by hand")
        if gone:
            shorted[name] = gone

        def net(x: str) -> str:                          # a net joined with a port takes the port's name
            r = find(x)
            return rep.get(r, r)
        out.append(f".subckt {name} " + " ".join(b for b in portbits if b not in gone))
        for (cell, inst, conns), pairs in zip(m.insts, conns_of):
            if cell in mods:
                nets = [net(x) if x else f"nc_{inst}_{w}" for w, x in pairs]
            else:
                if cell not in pins_cache:
                    pins_cache[cell] = pins_of(cell)
                pins = pins_cache[cell]
                if pins is None:
                    raise ValueError(f"{name}/{inst}: {cell} is neither a module of the netlists nor a standard cell of the PDK")
                nets = []
                for p in pins:
                    got = _vbits(m, conns[p]) if conns.get(p) else [f"nc_{inst}_{p}"]
                    if len(got) != 1:
                        raise ValueError(f"{name}/{inst}: {len(got)} nets on pin {p} of {cell}")
                    nets.append(net(got[0]) if conns.get(p) else got[0])
            out.append(f"X{inst} " + " ".join(nets) + f" {cell}")
            count += 1
        out.append(f".ends {name}")
    info: dict = {"modules": order, "instances": count}
    if shorted:
        info["shorted_ports"] = shorted
    return "\n".join(out) + "\n", info
