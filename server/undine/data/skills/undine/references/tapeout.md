# Tapeout: a Tiny Tapeout tile

A Tiny Tapeout analog tile (SKY130, 1.8 V) is assembled in a changeset with the `tt_` tools; no script is needed.
They draw on the layout like `route`: one operation each, `dry_run` says what they would draw, and a shape that would
touch another net or break a spacing is refused with where (move the point, change `layer`, give `run_y`). The tile's
cell can keep a neutral name (`tt_sar8`, not `tt_um_<handle>_...`): `top_module` gives the shuttle name `tt_um_<name>`
at export, which renames the top cell in the GDS only; do not rename cells for it. Coordinates are um, the tile's
origin at its lower left corner.

## Order

1. The blocks: a hardened macro with `import_layout(lib, path | job)` (its GDS, LibreLane's run) and a gate-level
   schematic and symbol of its own; an analog cell drawn as usual (`sync_layout`, `route`, labels, `sync_symbol`).
2. The tile's schematic: `create_cell(lib, cell, views: [schematic])`, the blocks with `add_instance`, a port per
   template pin they use (`ui_in[0]` ipin, `uo_out[0]` opin, `ua[0]` iopin ...) and `VDPWR` / `VGND` iopins,
   `connect_nets`. This is the LVS reference and gives the checks below their nets.
3. `tt_frame(lib, cell)`: the 1x2 (161 x 225.76 um) or 2x2 area (`tiles`), every template pin on met4, the
   `VGND` / `VDPWR` stripes (default 2 um wide at x 154 and 157 on a 1x2; `stripes` to move them).
4. Plan: `tt_floorplan(lib, cell, blocks: [{name, cell, x, y, rot, mirror}])` before placing; it says if a block
   leaves the die, overlaps a stripe, a pin or another block, leaves a gap under `min_gap`, has a pin facing away
   from where its link goes (`links: [[from, to]]`, `block.pin` or a template pin), or a channel has fewer tracks
   than the jogs need. Turn or mirror a block whose pins face away.
5. Place: `place_cell(lib, cell, child, x, y, rot, mirror, name)`, `name` the schematic instance. Then
   `tt_floorplan(lib, cell)` again checks the placed cells against the schematic's nets.
6. Pins: `tt_connect_pin(lib, cell, pin, to: {instance, pin})` (or `to: [x, y]` with `to_layer`). A top-edge pin
   reaches down, `ua[n]` up. `hop: y` leaves met4 for met2 at that height on a long drop into a small gate (antenna);
   `run_y: y` runs at another height and turns to the target (past a rail or strap at the target's height).
7. Power: `tt_power(lib, cell, instance)` for a hardened macro's vertical met4 straps (labelled `VPWR` / `VGND`,
   `vpwr` / `vgnd` for other names; `y_top` / `y_bot` where the buses run). `tt_power(lib, cell, at: [x, y], net,
   layer)` for a cell's supply label or rail point: a met3 strap to the nearest stripe of that net.
8. A pin that reaches a gate (`ua[n]` into an analog input): `tt_antenna_diode(lib, cell, at: [x, y], net)` (the
   row's left end and VGND rail), then `tt_connect_pin(..., to: diode_um, to_layer: met2)` with the point it answers.
9. Last, `tt_tie_row(lib, cell)`: every output without a label tied low by a `conb_1` (connect the used ones first).
   With `schematic` (default) the ties, the diode and the output ports also go into the schematic (a second
   operation: if it fails the answer says so and the layout part stays drawn).
10. Check: `tt_connectivity(lib, cell)` (metal only: supplies on their stripes, no signal on a stripe, no two pins
    shorted, each schematic net one metal net; `tied: ["uo_out[0]", "xsar.VREFN"]` for labels tied to a supply or to
    each other by design), then `run_checks` and the sign-off suite with the target
    `tt-sky130-analog` (TT checks including `tt_metal`, KLayout and Magic DRC, Magic antenna, KLayout and Netgen
    LVS). `tt_metal` has no `tied`: a label on a stripe's net or two top labels on one net only warn there; a supply
    off its stripe, a VGND-VDPWR short or a top label on no metal fail.
11. Export (`POST /api/p/{project}/l/{lib}/tapeout/{cell}/export`, target `tt-sky130-analog`, after the changeset is
    applied): `params` has `top_module` (`tt_um_<name>`: the GDS's top cell, the files and info.yaml), `tiles`,
    `title`, `author`, `description`, the pin descriptions, and `docs`: the library's datasheet (`libs/<lib>/info.md`,
    with the sections How it works, How to test, External hardware) for the bundle's `docs/info.md`, instead of a
    page to complete; the images it links below its folder go along. A `tt_docs` warning names a missing section or
    image.

## Not covered

Routes between blocks (use `route`), 3.3 V tiles (`VAPWR`), a macro with horizontal or unlabelled supply straps (join
each with `tt_power` at a point). A macro's own labels stay: the TT checks read the top cell only and LVS needs them.
