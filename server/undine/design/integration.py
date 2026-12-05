"""What the integrator of a cell must know about the cells it instantiates (docs/design/intent.md, "What a cell asks of its integrator").

A cell's intent can speak to whoever places it, not to its own design:

    items:
      - {id: c4, kind: constraint, strength: must, text: "has no reset: flush it with one REF and one FB edge together
         before using UP/DN after the loop was open or at power-up", reason: ...,
         rule: {type: integration, ports: [UP, DN, REF, FB]}}
      - {id: x2, kind: context, text: Behavioural model for long transients,
         rule: {type: stand_in, cell: pll/ana_pfd_beh, accuracy: "ideal edges; UP/DN pulse widths within 5 % (tt)"}}

An integration constraint (rule type integration, optional ports: the cell's ports it concerns) applies to every
instance of the cell; a stand-in declaration (rule type stand_in) names a cell of the same pins in the same order that
a run can netlist in its place (run_simulation / check_specs substitute), and how close it is (accuracy).

`collect` reads the schematic of the cell being designed and the intent files of the cells it places, directly and
below them (a cell of the project's own libraries or of a dependency's, read-only): per instance its cells'
integration constraints, with the nets connected to the named ports at that instance, and the stand-ins declared for
the cells placed anywhere in the hierarchy (a substitute replaces every instance at any depth). A cell's intent and
schematic are read once per call.
"""
from __future__ import annotations

from pathlib import Path

from undine.design import intent as intentmod
from undine.store import cellpath

MAX_DEPTH = 6          # levels below the cell that are looked into
MAX_CELLS = 200        # cells read at most (a hierarchy of standard cells has many placements of a few cells)


def declared(model: dict) -> dict[str, list[dict]]:
    """The integration constraints and stand-in declarations of a cell intent (its cell items only; a view's are not
    for the integrator)."""
    out: dict[str, list[dict]] = {"integration": [], "stand_ins": []}
    for it in intentmod.normalize(model)["items"]:
        rule = it.get("rule")
        if not isinstance(rule, dict):
            continue
        if it.get("kind") == "constraint" and rule.get("type") == "integration":
            out["integration"].append(it)
        elif it.get("kind") == "context" and rule.get("type") == "stand_in" and isinstance(rule.get("cell"), str):
            out["stand_ins"].append(it)
    return out


class _Libraries:
    """The project's libraries by folder, to name the library cell a symbol file belongs to."""

    def __init__(self, prj):
        self.by_dir = {}
        for lib in prj.libraries().values():
            if lib.origin != "pdk":
                try:
                    self.by_dir.setdefault(lib.path.resolve(), lib)
                except OSError:
                    pass

    def cell_of(self, sym: Path):
        """(library, cell) of a symbol `<lib>/<cell>/<cell>.sym` of a project or dependency library, else None."""
        sym = sym.resolve()
        hit = cellpath.cell_of(f"{sym.parent.name}/{sym.name}", (".sym",))
        lib = self.by_dir.get(sym.parent.parent) if hit else None
        return (lib, hit[0]) if lib is not None else None


def collect(prj, resolver, sch: Path, cell: str, conn=None, max_depth: int = MAX_DEPTH) -> dict:
    """{"integration": [{instance (a path below `cell`: x1, or x1.x3 inside x1), cell (lib/cell), id, strength, text,
    why?, ports? ({port: net at that instance}), depth (1: placed in `cell` itself), origin (project | dep)}],
    "stand_ins": [{cell, stand_in, accuracy?, id, instances: [paths], origin}], "cells": how many placed cells were
    read, "cut"?: why the walk stopped early}. `conn`: the connectivity of `sch` when the caller has it."""
    from undine.schematics import schematic
    libs = _Libraries(prj)
    intents: dict[str, dict] = {}            # lib/cell: declared(...)
    conns: dict[str, object] = {}            # lib/cell: its schematic's connectivity, or None
    out: dict = {"integration": [], "stand_ins": [], "cells": 0}
    standins: dict[tuple[str, str], dict] = {}
    cut: list[str] = []

    def walk(conn, base: Path, prefix: str, depth: int, stack: tuple[str, ...]):
        for d in conn.devices:
            sym = resolver.find(d.comp.sym, base) if d.comp.sym else None
            found = libs.cell_of(sym) if sym is not None else None
            if found is None:
                continue
            lib, name = found
            key = f"{lib.name}/{name}"
            if key not in intents:
                if len(intents) >= MAX_CELLS:
                    cut.append(f"more than {MAX_CELLS} cells")
                    continue
                try:
                    intents[key] = declared(intentmod.load(intentmod.path_of(lib.path, name)))
                except Exception:     # a broken intent file must not hide the others
                    intents[key] = {"integration": [], "stand_ins": []}
            path = f"{prefix}{d.name}"
            got = intents[key]
            for it in got["integration"]:
                rule = it["rule"]
                ports = rule.get("ports") if isinstance(rule.get("ports"), list) else []
                out["integration"].append({
                    "instance": path, "cell": key, "id": it["id"], "strength": it.get("strength", "must"),
                    "text": it.get("text", ""), **({"why": it["reason"]} if it.get("reason") else {}),
                    **({"ports": {str(p): d.nets.get(str(p), "?") for p in ports}} if ports else {}),
                    "depth": depth, "origin": lib.origin})
            for it in got["stand_ins"]:
                rule = it["rule"]
                s = standins.setdefault((key, rule["cell"]), {
                    "cell": key, "stand_in": rule["cell"],
                    **({"accuracy": str(rule["accuracy"])} if rule.get("accuracy") else {}),
                    "id": it["id"], "instances": [], "origin": lib.origin})
                s["instances"].append(path)
            child = lib.cell_path(name, ".sch")
            if key in stack or not child.is_file():
                continue
            if depth >= max_depth:
                cut.append(f"cells deeper than {max_depth} levels")
                continue
            if key not in conns:
                try:
                    conns[key] = schematic.connectivity(child, resolver, name)
                except Exception:                            # an unreadable child: what was found stands
                    conns[key] = None
            if conns[key] is not None:
                walk(conns[key], child.parent, f"{path}.", depth + 1, (*stack, key))

    if conn is None:
        conn = schematic.connectivity(sch, resolver, cell)
    walk(conn, sch.parent, "", 1, ())
    out["stand_ins"] = list(standins.values())
    out["cells"] = len(intents)
    if cut:
        out["cut"] = "; ".join(dict.fromkeys(cut))
    return out


def lines(found: dict, limit: int = 12) -> list[str]:
    """`collect`'s result as short lines for an agent's context: the direct instances' constraints first, then those
    deeper, then the stand-ins; at most `limit` lines of constraints."""
    rows = sorted(found.get("integration") or [], key=lambda r: r["depth"])
    out = []
    for r in rows[:limit]:
        ports = ", ".join(f"{p}={n}" for p, n in (r.get("ports") or {}).items())
        out.append(f"{r['instance']} ({r['cell']}{', inside' if r['depth'] > 1 else ''}) {r['id']} [{r['strength']}]: "
                   f"{r['text']}" + (f" | ports {ports}" if ports else "") + (f" | why: {r['why']}" if r.get("why") else ""))
    if len(rows) > limit:
        out.append(f"… {len(rows) - limit} more (get_intent with instantiated: all lists them all)")
    for s in found.get("stand_ins") or []:
        n = len(s["instances"])
        out.append(f"stand-in for {s['cell']} ({n} instance{'s' if n != 1 else ''}): {s['stand_in']}"
                   + (f", {s['accuracy']}" if s.get("accuracy") else "")
                   + f" (substitute {{'{s['cell']}': '{s['stand_in']}'}})")
    return out


def summary(found: dict, limit: int = 20) -> dict:
    """`collect`'s result for a tool's answer: at most `limit` constraints (direct ones first) and instances per
    stand-in, and how many were left out."""
    rows = sorted(found.get("integration") or [], key=lambda r: r["depth"])
    out: dict = {"integration": rows[:limit],
                 "stand_ins": [{**s, "instances": s["instances"][:8],
                                **({"instances_not_shown": len(s["instances"]) - 8} if len(s["instances"]) > 8 else {})}
                               for s in found.get("stand_ins") or []]}
    direct = sum(1 for r in rows if r["depth"] == 1)
    out["counts"] = {"integration": len(rows), "direct": direct, "inside": len(rows) - direct}
    if len(rows) > limit:
        out["not_shown"] = f"{len(rows) - limit} more constraints: get_intent with instantiated: all lists them all"
    if found.get("cut"):
        out["cut"] = found["cut"]
    return out
