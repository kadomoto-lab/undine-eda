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
integration constraints, with the nets of the cell being designed at the named ports (one inside a placed cell that
does not reach its pins is named by its path: xs.n1), and the stand-ins declared for the cells placed anywhere in the
hierarchy (a substitute replaces every instance at any depth). A cell's intent, schematic and contents are read once
per call, whatever the number of its instances.
"""
from __future__ import annotations

from pathlib import Path

from undine.design import intent as intentmod
from undine.store import cellpath

MAX_DEPTH = 6          # levels below the cell that are looked into
MAX_CELLS = 200        # cells read at most (a hierarchy of standard cells has many placements of a few cells)
MAX_ROWS = 2000        # constrained instances kept per cell (a constraint on a cell placed thousands of times)
MAX_PATHS = 50         # instance paths kept per stand-in (with their count)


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


def collect(prj, resolver, sch: Path, cell: str, conn=None, max_depth: int = MAX_DEPTH, check=None) -> dict:
    """{"integration": [{instance (a path below `cell`: x1, or x1.x3 inside x1), cell (lib/cell), id, strength, text,
    why?, ports? ({port: net}), depth (1: placed in `cell` itself), origin (project | dep)}],
    "stand_ins": [{cell, stand_in, accuracy?, id, instances: [paths, at most MAX_PATHS], count, origin, invalid?}],
    "cells": how many placed cells were read, "cut"?: why the list is not complete}. `conn`: the connectivity of `sch`
    when the caller has it; `check(cell, stand_in)`: why that stand-in cannot replace the cell in a run, or None
    (marked invalid: never offered as a substitute).

    A port's net is a net of `cell`: one inside a placed cell that reaches its pins is followed up to the net it meets
    at that instance; one that does not is named by its path (xs.n1: net n1 inside xs). Each placed cell's contents
    are read once and their rows reused for every instance of it; a cell that places nothing with a rule costs one
    read, and at most MAX_ROWS constraint rows are kept per cell."""
    from undine.schematics import schematic
    libs = _Libraries(prj)
    intents: dict[str, dict] = {}            # lib/cell: declared(...)
    conns: dict[str, object] = {}            # lib/cell: its schematic's connectivity, or None
    memo: dict[tuple[str, int], dict] = {}   # (lib/cell, levels left): its contents' rows, relative to it
    meta: dict[tuple[str, str], dict] = {}   # (cell, stand-in): the declaration
    cut: list[str] = []

    def lift(n: str, d, ports: set[str], prefix: str) -> str:
        if n == "?" or n == "0":
            return n
        return d.nets.get(n, "?") if n in ports else f"{prefix}{n}"

    def contents(conn, base: Path, left: int, stack: tuple[str, ...]) -> dict:
        """{"rows": [...], "stand": {(cell, stand-in): {"paths": [...], "count": n}}} of the cells `conn` places,
        with paths and nets relative to that schematic."""
        rows: list[dict] = []
        stand: dict[tuple[str, str], dict] = {}

        def add_stand(k, paths, count):
            s = stand.setdefault(k, {"paths": [], "count": 0})
            s["paths"].extend(paths[:max(0, MAX_PATHS - len(s["paths"]))])
            s["count"] += count

        def add_row(r):
            if len(rows) >= MAX_ROWS:
                cut.append(f"more than {MAX_ROWS} constrained instances in a cell")
                return False
            rows.append(r)
            return True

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
            got = intents[key]
            for it in got["integration"]:
                rule = it["rule"]
                ports = rule.get("ports") if isinstance(rule.get("ports"), list) else []
                add_row({"instance": d.name, "cell": key, "id": it["id"], "strength": it.get("strength", "must"),
                         "text": it.get("text", ""), **({"why": it["reason"]} if it.get("reason") else {}),
                         **({"ports": {str(p): d.nets.get(str(p), "?") for p in ports}} if ports else {}),
                         "depth": 1, "origin": lib.origin})
            for it in got["stand_ins"]:
                k = (key, it["rule"]["cell"])
                meta.setdefault(k, {"it": it, "origin": lib.origin})
                add_stand(k, [d.name], 1)
            child = lib.cell_path(name, ".sch")
            if key in stack or not child.is_file():
                continue
            if left <= 1:
                cut.append(f"cells deeper than {max_depth} levels")
                continue
            if (key, left - 1) not in memo:
                if key not in conns:
                    try:
                        conns[key] = schematic.connectivity(child, resolver, name)
                    except Exception:                        # an unreadable child: what was found stands
                        conns[key] = None
                c = conns[key]
                memo[(key, left - 1)] = contents(c, child.parent, left - 1, (*stack, key)) if c is not None else \
                    {"rows": [], "stand": {}, "ports": set()}
                memo[(key, left - 1)]["ports"] = {p for p, _ in c.ports} if c is not None else set()
            sub = memo[(key, left - 1)]
            prefix = f"{d.name}."
            for r in sub["rows"]:
                if not add_row({**r, "instance": prefix + r["instance"], "depth": r["depth"] + 1,
                                **({"ports": {p: lift(n, d, sub["ports"], prefix) for p, n in r["ports"].items()}}
                                   if r.get("ports") else {})}):
                    break
            for k, s in sub["stand"].items():
                add_stand(k, [prefix + p for p in s["paths"]], s["count"])
        return {"rows": rows, "stand": stand}

    if conn is None:
        conn = schematic.connectivity(sch, resolver, cell)
    top = contents(conn, sch.parent, max_depth, ())
    out: dict = {"integration": top["rows"], "stand_ins": [], "cells": len(intents)}
    for k, s in top["stand"].items():
        it, rule = meta[k]["it"], meta[k]["it"]["rule"]
        bad = None
        if check is not None:
            try:
                bad = check(*k)
            except Exception as e:                           # a check that fails must not hide the list
                bad = str(e)
        out["stand_ins"].append({
            "cell": k[0], "stand_in": k[1], **({"accuracy": str(rule["accuracy"])} if rule.get("accuracy") else {}),
            "id": it["id"], "instances": s["paths"], "count": s["count"], "origin": meta[k]["origin"],
            **({"invalid": bad} if bad else {})})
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
        n = s.get("count", len(s["instances"]))
        head = f"stand-in for {s['cell']} ({n} instance{'s' if n != 1 else ''}): {s['stand_in']}"
        if s.get("invalid"):
            out.append(f"{head} declared but not usable: {s['invalid']}")
            continue
        out.append(head + (f", {s['accuracy']}" if s.get("accuracy") else "")
                   + f" (substitute {{'{s['cell']}': '{s['stand_in']}'}})")
    if found.get("cut"):
        out.append(f"(not complete: {found['cut']})")
    return out


def summary(found: dict, limit: int = 20) -> dict:
    """`collect`'s result for a tool's answer: at most `limit` constraints (direct ones first) and instances per
    stand-in, and how many were left out."""
    rows = sorted(found.get("integration") or [], key=lambda r: r["depth"])
    out: dict = {"integration": rows[:limit],
                 "stand_ins": [{**s, "instances": s["instances"][:8],
                                **({"instances_not_shown": s.get("count", len(s["instances"])) - 8}
                                   if s.get("count", len(s["instances"])) > 8 else {})}
                               for s in found.get("stand_ins") or []]}
    direct = sum(1 for r in rows if r["depth"] == 1)
    out["counts"] = {"integration": len(rows), "direct": direct, "inside": len(rows) - direct}
    if len(rows) > limit:
        out["not_shown"] = f"{len(rows) - limit} more constraints: get_intent with instantiated: all lists them all"
    if found.get("cut"):
        out["cut"] = found["cut"]
    return out
