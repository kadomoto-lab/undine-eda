# Design intent

Each cell has `<cell>.intent.yaml` in its folder (`libs/<lib>/<cell>/`), on two levels.

- **Cell intent** says *what* the cell has to achieve. It holds the notes, the ports (kind, side), the supplies, and
  items. Each item has a kind, a why and a source:
  - **goal**: a direction to optimise;
  - **preference**: how to trade off;
  - **constraint**: to respect, with strength `must` (the default) or `should`, and an optional machine-checkable
    `rule`. In a testbench's own intent, `rule: {type: substitute, cells: {"lib/cell": "lib/cell"}}` gives the
    stand-ins its runs use by default (a behavioural model in place of a slow cell:
    [verification.md](verification.md#stand-ins-a-behavioural-model-in-place-of-a-cell));
  - **spec**: a measurable target, for example `{measure: dc_gain_db, min: 60, testbench: tb_ac, output: out,
    analysis: {type: ac, fstop: 1G}}` (`output` and `analysis` for AC figures; `meas` with a `.meas` statement for a
    delay or the like, without changing the testbench; a settling time `settle(v(out), tol=0.5m, from=10n)` or a
    derived measure `max(t1, t2)` as its measure; `corners`, `temps` and `conditions` where it is checked by default,
    with the limits that differ per corner: `corners: {tt: {}, ss: {max: 97e-9}}`; `substitute: {"lib/cell":
    "lib/cell"}` to measure it with a stand-in of a cell; `missing: fail` when a `.meas` that gives no value means the
    spec is not met); `check_specs` measures it ([specs.md](specs.md));
  - **context**: background.
- **View intent** (`views.<view>`) says *how* one view realises it. The views are schematic, symbol, rtl, layout,
  and `test:<testbench cell>`. Each item is linked with `serves` to the cell items it comes from.

## For whoever places the cell

Two rules of the cell intent are for the integrator, not for the cell's own design:

- an **integration constraint**: a constraint with `rule: {type: integration, ports: [UP, DN, REF, FB]}` (`ports`
  optional: the cell's ports it concerns), for example "has no reset: before using UP/DN after the loop was open or
  at power-up, flush it with one REF and one FB edge together";
- a **stand-in declaration**: a context item with `rule: {type: stand_in, cell: "lib/cell", accuracy: "what it
  models, how close, checked on which specs"}`: a behavioural model with the same pins in the same order. The intent
  reports one that does not exist or whose pins differ.

When you design a cell that places such cells (from your libraries or a dependency's), its design context and
`get_intent` (`instantiated`) list their integration constraints per instance, with your cell's nets at the named
ports (`depth` 1: placed in this cell; more: inside another cell, `xs.x1`; a net inside that cell which does not reach
its pins is named by its path, `xs.n1`), and their stand-ins. Respect them as their strength says (`must` like the
cell's own `must`s), and say in your reply how the design meets each. `instantiated: "all"` lists every one when the
summary is cut (`cut` says when even that is not complete: at most 2000 constrained instances per cell). A port given
without its bus range (`D` for `D[3:0]`) is not matched: name the pin as the symbol does. A stand-in is never used by
itself: pass `substitute` to a run ([specs.md](specs.md)); one marked `invalid` (missing, other pins) cannot be.

## Read

`get_intent(lib, cell)` returns both levels. It also reports problems against the schematic and what each flow step
is missing (for example the port sides for layout), and what the placed cells ask of you (above). `get_design_context`
already carries a summary. With many items, `ids: ["s1", "c3"]` or `kinds: ["spec"]` returns only those (cell and
view intent) and the problems about them.

## Write (inside a changeset)

- `add_intent(lib, cell, kind, text, reason, strength?, rule?, spec?, serves?, view?, why?, request?)`.
  - With `view`, the item goes to that view's intent; link it with `serves`.
  - Pass `request` with the user's words when they state a requirement.
- `update_intent(id, fields)` and `remove_intent(id)`. Changing or relaxing what a person set is a proposal: say so.
  - When the user later confirms or extends what an item says, pass their words as `fields.request`: they are added
    to the item's request history (`source.requests`, each with its date and who added it) after the words it came
    from, which are kept. A request is never replaced, so update the item's `text` or `spec` as well when the words
    change what it says.
- `set_port_intent(port, kind?, side?, why?)`.
  - kind is one of signal_in, signal_out, inout, bias_in, clock, supply, ground.
  - side is N, S, E, W or auto.
- `set_supply_intent(net, role?)` marks the supply or ground (omit role to clear).
- `set_intent_notes(text)` replaces the prose notes. Keep what is there unless it is wrong.

## What belongs in the intent

**Belongs**: requirements, priorities and decisions that should outlast the task, such as "the input pair must be
common-centroid" or "gain over 60 dB at 1 kHz".

**Does not belong**: one-off directions such as "try W = 2", and the design rationale in prose (why the design is
as it is, the trade-offs, what was tried and rejected): that goes into the library README's section for the cell, in
the same changeset ([readme.md](readme.md)). The intent holds what can be checked; the README explains it.

Never relax a `must` or a spec to make a check pass. Propose the change and explain the trade-off.
