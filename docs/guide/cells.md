# Cells, intent and views

A cell is the unit of the design. Click a cell's name in the library browser to open its **cell page**; the small
`sch` / `sym` / `rtl` / `lay` buttons next to the name still open a view directly.

The cell page opens with the cell's name and a sentence on where it stands: which views agree, which are out of date,
and how its checks stand. Under it, from the top:

- **What it has to do**: the cell intent: goals, preferences, specs, context and notes, then what is ready and what
  is still needed per flow step (*Answer them* opens the editor), and problems. *Edit intent* opens the editor
  (ports, supplies, items, notes, YAML).
- **Views**: where you and the agent work.
  - Schematic, symbol, RTL and layout, the sources. Each shows how many view intent items it has and whether it still
    matches the schematic (a symbol whose pins differ from the schematic's ports, layout devices out of date with the
    schematic). A missing view can be created from here.
  - The cell's testbenches: schematics that place the cell and drive it (sources or simulation commands, no ports of
    their own), and testbenches a spec names. Each shows its latest simulation and whether it is current, or *not run*.
  - *Used in*: the cells that place this cell.
- **The waterline**, an aqua line. Below it, on darker ground, is what is generated from the views above:
  - the **netlist**, on demand;
  - the **checks**, the DRC / LVS results. Each is marked *outdated* when what it was generated from has changed since
    (see [Outdated results](verification.md#outdated-results)).

## Two levels of intent

The **cell intent** says *what* the cell has to achieve; it does not depend on a view. Each view has a **view
intent** that says *how* that view realises it: a matched input pair in the schematic, a common-centroid placement or
a pin edge in the layout, the load a testbench measures with. Every view item names the cell items it serves:

```
Cell intent:      g1 goal  Minimise the input offset
                  s1 spec  DC gain at least 60 dB (tb_ac)
Schematic intent: c1       M1 / M2 equal and large        serves g1
Layout intent:    c2       M1 / M2 in common centroid      serves g1
Test tb_ac:       x2       measure with the 2 pF load      serves s1
```

In each editor (schematic, symbol, RTL, layout), the **Intent** tab shows that view's intent, where you add items and
choose the cell items they serve, next to the cell intent, read-only, with the items this view serves marked;
*Edit on the cell page* opens the cell intent. A view constraint that serves no cell item is reported, so every
constraint keeps its reason. The file format is in the [design document](../design/intent.md).

## What a cell asks of its integrator

Some requirements of a cell are for whoever places it, not for its own design: a phase detector without reset has to be
flushed with one edge on each input before its outputs mean anything. The cell's intent says so with a constraint whose
rule is `integration`, optionally naming the ports it concerns:

```yaml
- {id: c4, kind: constraint, strength: must, rule: {type: integration, ports: [UP, DN, REF, FB]},
   text: "has no reset: before using UP/DN after the loop was open or at power-up, flush it with one REF and one FB edge together"}
- {id: x2, kind: context, text: Behavioural model for long transients,
   rule: {type: stand_in, cell: pll/ana_pfd_beh, accuracy: "ideal edges; UP/DN widths within 5 % at tt (checked on s1, s2)"}}
```

The second item declares a **stand-in**: a behavioural model of the cell with the same pins in the same order, and
what it models and how close it is (`accuracy`). The intent reports a stand-in that does not exist or whose pins differ,
as a run's `substitute` would refuse it.

The intent of a cell that places such cells (its own libraries' or a dependency's) shows them where you work: on the
cell page and in the schematic's **Intent** tab, *Asked by the cells placed here* lists the integration constraints per
instance with the nets at the named ports (`xp  pll/ana_pfd  must  has no reset ...  UP=up DN=dn`), also of cells
placed inside other cells (`xs.x1`, *inside*), and the stand-ins. A net is one of the cell you are designing: a port
of a cell placed inside `xs` that is wired to a pin of `xs` shows the net at `xs`, and a net inside `xs` that reaches
none of its pins is named by its path (`xs.n1`). A port is named as the symbol's pin is, with its bus range (`D[3:0]`,
not `D`). A stand-in that a run would refuse is marked as not usable and never offered. The agent gets the same list in its design context
and in `get_intent` (`instantiated`: a summary; `instantiated: all` for all of it). A stand-in is never used by
itself: a run uses it only when given `substitute` (see [Stand-ins](verification.md#stand-ins)).
