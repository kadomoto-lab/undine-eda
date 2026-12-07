# Tapeout

The rocket tab of the layout editor holds what a shuttle asks for. Pick the target, check the layout, run the sign-off
suite, and export the bundle. For a walk-through from a finished cell to the bundle, see the tutorial
[Tape out on Tiny Tapeout](../tutorials/tiny-tapeout.md). The targets are:

- **Tiny Tapeout - SKY130 analog**
- **wafer.space - GF180MCU die**
- **ChipFoundry - Caravel user project (SKY130)**
- **Layout hygiene only (any shuttle)**

Every bundle also has `vendor/`: the project's locked dependencies as plain files, `vendor.json` with what
`undine.lock` pins (the PDK included, which is recorded but not copied) and `LICENSES.md` / `LICENSES.json`. The
bundle then does not depend on the dependencies' repositories staying online, and `pkg sync --from-vendor BUNDLE`
installs the project again from it ([Licences and vendoring](libraries.md#licences-and-vendoring)). `report.json`
lists the vendored trees and their licences. When a locked tree is in neither the store nor the install, the bundle
is written without `vendor/`, `report.json` says why and the `vendor` check warns: run `lib sync`, then export again.

## Tiny Tapeout - SKY130 analog

Its layout checks mirror the precheck of `tt-support-tools` (Apache-2.0) using the official pin table (`server/undine/data/tt_sky130A_analog.json`):
exact 1x2 / 2x2 project area with a `prBoundary` (235/4), every template pin and power stripe on met4 (71/20) and its pin purpose (71/16)
at its fixed position, `VGND` / `VDPWR` met4 stripes (>= 1.2 um, within 10 um of the bottom and top edge), no pin overlaps, no Metal 5,
`ua[n]` wired to metal exactly when `analog_pins` says so and described in `info.yaml`, nwell-to-urpm spacing, and
the tile's metal connectivity (`tt_metal`, see [Assembling a tile](#assembling-a-tile); not part of the precheck).
As in the precheck, which reads the top cell's own polygons, the pin purpose (71/16) of the pins and the power
stripes and the labels that name the stripes are read from the top cell only. A hardened macro's own `VPWR` / `VGND`
straps and pin labels are its own: they are no pins of the tile and do not go into the LEF.

The project information comes from the panel's fields, which are the `params` of the check and export requests:
`top_module`, `tiles`, `analog_pins`, `title`, `author` and `description`, and these for `info.yaml`'s pinout and
`docs/info.md`:

| Param | In `info.yaml` | Value |
|---|---|---|
| `ua` | `ua[0]` to `ua[5]` | the descriptions from `ua[0]` on, separated by commas. Every used pin needs one; pins past `analog_pins` are written empty |
| `ui`, `uo`, `uio` | `ui[0]` to `ui[7]`, `uo[0]` to `uo[7]`, `uio[0]` to `uio[7]` | the descriptions from pin 0 on, separated by commas, with an empty entry for an unused pin (`, , lock` describes `uo[2]` only). Blank: no digital pins |
| `clock_hz` | `clock_hz` | the frequency of `clk` in Hz, a whole number from 0 to 1000000000 (`50000000` for 50 MHz). Blank: 0, no clock |
| `language` | `language` | `Analog` by default, and when blank. Tiny Tapeout accepts any text that is not empty, for example `Verilog`, except `Wokwi` (a Wokwi project), which Undine refuses |

Through the HTTP API, the pin descriptions can also be a list (`["start", "", "mode"]`), a mapping by pin index
(`{"0": "dout[0]", "7": "dout[7]"}`) or one key per pin (`"uo[3]": "lock"`); a description in a list or mapping may
contain a comma. Each description is one line of at most 200 characters, without control characters, and `language` at most 64. A value that does
not fit (a ninth `uo` description, a pin index past 7, `clock_hz` with a unit) is refused with an error that says what
is wrong, by the layout checks and by the export alike. `uses_vapwr` is always `false`: Undine exports for the 1.8 V
template only and refuses `uses_vapwr: true`. `docs/info.md` gives the clock and a table of every described pin under
*How to test*.

`docs` (the **Datasheet** field) makes `docs/info.md` a Markdown file of the project instead of that page to complete:
a path from the project directory, usually the library's own datasheet (`libs/<lib>/info.md`). The images it shows
with a relative link below its folder (inline `![layout](img/tile.png)`, by reference `![layout][tile]` with
`[tile]: img/tile.png`, or HTML `<img src="img/tile.png">`) go into `docs/` at the same path. A path outside the
project, a file that is not `.md`, not UTF-8 or over 1 MiB is refused before anything is written. The bundle's
`tt_docs` check warns when the file lacks one of the template's sections (*How it works*, *How to test*,
*External hardware*: Tiny Tapeout's docs workflow builds the datasheet from them) or shows an image that is not there,
and `SUBMIT.md` names the file.

- **Sign-off suite:** every KLayout deck of the PDK (including the ones cf-precheck runs), Magic DRC, Magic's antenna
  check (see [Antenna check](#antenna-check)), and LVS with KLayout (flat, substrate `VGND`) and with Magic + Netgen. The panel lists each check with its latest result and whether that result
  is for the design as it is now (`outdated` with what changed, or `not run`); running the suite starts only the checks
  that are outdated or missing, and keeps the ones that already ran on exactly these inputs (design, PDK, deck, tool
  versions, options). **Rerun all** runs everything again. Each check's job is looked for among all of the project's
  runs, so a suite stays found however many runs other cells have made since.
- **Export bundle** (`<project>/tapeout/<target>/<top>-<time>/`, also as a zip): `gds/<top>.gds` with the top cell renamed,
  `lef/<top>.lef` with all template pins, `src/project.v` and `gds/<top>.v` port stubs, `info.yaml`, `docs/info.md`
  (the `docs` file with its images, or a page to complete), and
  `report.json` with check results, PDK and tool versions and SHA-256 of every file, and `SUBMIT.md`: how to make the
  project repository from the template with it (what to copy, `vendor/` for the licences of packaged cells, what the
  template keeps) and how to run the precheck before pushing. The export is refused while a check fails.
- **The GDS** has exactly one top cell. KLayout's context information (the `$$$CONTEXT_INFO$$$` structure that holds
  PCell and meta information) is not written: KLayout hides it, but gdstk, which the precheck uses, reads it as a second
  top cell and fails *GDS top level not unique*. `tt_top` counts the top cells of the GDS as the export writes it, the
  way the precheck reads them. The design's own sub-cells (the library's cells, a package's macros and the cells under
  them) are named `<top>__<name>` in the GDS, because the projects of a shuttle are merged into one GDS where another
  project may have a cell of the same generic name with other content; the PDK's standard cells and its generated PCell
  variants keep their names, and so do the cells in the library. After writing, the export reads the GDS back and checks
  it against the layout (`gds_written`: one top cell, the same shapes and texts on every layer by XOR); it writes no
  bundle when that fails. `report.json` lists the renamed cells (`renamed_cells`). The checks and their details use
  the library's cell names; only `cellnames` looks at the names in the GDS (the `<top>__` prefix does not count towards
  its 32-character note) and warns when a cell keeps its generic name because `<top>__<name>` is already a cell.
  `report.json` also holds the content hash of the exported cell (`layout`) and the sign-off status (`signoff`): for each
  check the job, its result, and whether it ran on the exported design (`fresh`) or what has changed since.
- Yosys syntax checking and the shuttle's own precheck are not part of Undine: they are reported as `manual`, never `pass`.

### Antenna check

Neither Magic DRC nor Tiny Tapeout's precheck checks the antenna rule. A long wire from a template pin or between two
macros into a gate can still break the gate's oxide while the chip is made, so the sign-off suite runs **Magic antenna**:
Magic extracts the layout and runs `antennacheck` with the antenna rules of the PDK's Magic tech file. On sky130 these
are per layer (the partial model): for each conductor that reaches a gate, the ratio of its area to the gate area may
be at most a limit. For poly, li1 and the metals the area is the sidewall (perimeter times thickness), with limits of 50
on poly, 75 on li1 and 400 on met1 to met5; for contacts and vias it is the surface, with limits of 3 (licon, mcon, via)
and 6 (via2 to via4). A net that also connects to diffusion, such as an antenna diode (`sky130_fd_sc_hd__diode_2`,
`sky130_fd_pr__diode_pw2nd_05v5`), is still checked: the tech file's diode terms raise its limit with the diode's
area (to about 2770 on met1 with one `diode_2`), so a long enough wire still fails with a diode on it.

The check passes with 0 violations. Each violation names the net (when its wire is drawn in the top cell; a net drawn
only inside a sub-cell is unnamed), the plane Magic reports (`metal1` ... `metal5`, `locali`, ...), the ratio and the
limit, and the instance of the top cell that holds the gate (none when the gate is drawn in the top cell itself). The
DRC results show one marker per violation, on the gate, and `report.json` has the list under `summary.violations` of
the `Magic antenna` entry in `signoff`. To fix one, put a diode on the net next to the gate (or a larger one, or
several), or change layer near the gate, so that the long run is on a layer above the one that reaches the gate.

**Metal that reaches the gate only through a higher layer.** Magic's `antennacheck` also counts such metal: a long met3
wire that joins the gate's net only through a met4 hop (a router's layer change, or a jumper of the router's antenna
repair) is not on the gate while met3 is etched. A check in the process order (OpenROAD's, which LibreLane's antenna
report and repair use) leaves it out; Magic's ratio includes it. Undine says which findings these are. Each violation
has `process_order`: `antenna_rect` is `not_connected` when the antenna rectangle Magic reports is not connected to the
gate through its plane and the layers below it (else `connected`), `on_gate_um` the perimeter of that plane's metal on
the gate at that step, and `on_net_um` that of the whole net's metal on the plane (`unknown` when a net is joined to
another only inside a sub-cell, which this comparison cannot settle). `connected` only means that the reported
rectangle is on the gate: a small share of `on_gate_um` in `on_net_um` says most of the plane's metal still is not, and
is the number worth reading. The summary counts the `not_connected` ones and their DRC markers say so. This takes one
KLayout extraction per violated plane, about a minute on a Caravel wrapper; above a 1 GiB GDS it is skipped
(`process_order_skipped`) and the findings stand without it. Such a finding still counts, and the check stays failed: confirm it
with OpenROAD's antenna check of the same layout (the LibreLane run's `antenna__violating__nets` and antenna report),
then waive it with that evidence or route the wire again. On a Caravel wrapper, one finding (met3, ratio 2157.6) had
2.2 um of met3 on the gate at that step out of 21,784 um on the net; OpenROAD reported 0 violations.

**LibreLane's antenna repair.** Undine sets `DRT_ANTENNA_REPAIR_JUMPER_ONLY: true` for a Caravel wrapper, which has no
rows for diode cells, so detailed routing repairs antennas with jumpers only. Jumpers satisfy OpenROAD's check but are
the metal behind a higher layer that Magic counts. The Caravel template's wrapper config turns antenna repair and the
rows off (`RUN_ANTENNA_REPAIR`, `RUN_TAP_ENDCAP_INSERTION`, `FP_PDN_ENABLE_RAILS` and `RUN_FILL_INSERTION` all false),
and Undine passes those through. A wrapper flow that repairs with diodes only sets all of these in its `variables`:
- the rows for the diode cells: `RUN_TAP_ENDCAP_INSERTION: true`, `FP_PDN_ENABLE_RAILS: true` (the cells' supplies),
  `RUN_FILL_INSERTION: true`, with `DECAP_CELLS` and `FILL_CELLS`;
- the repair: `RUN_ANTENNA_REPAIR: true` (without it global routing never repairs), `GRT_ANTENNA_REPAIR_DIODE_ONLY:
  true`, `DRT_ANTENNA_REPAIR_DIODE_ONLY: true` and `DRT_ANTENNA_REPAIR_JUMPER_ONLY: false`. Both `..._DIODE_ONLY` and
  `..._JUMPER_ONLY` true stop the run with GRT-0294.

Rows over the whole user area made about 870k instances (fillers and taps), and Magic's checks then took longer than
28 minutes; keep the rows near the cells that need them (`FP_OBSTRUCTIONS` over the rest). On that wrapper, diode-only
repair took Magic's findings from 44 (all at jumpers) to the one above.

The tile is checked on its own: the wires outside it, on the chip, are not counted.

`examples/make_tt_inverter.py` builds a tile around the demo inverter (`tt_um_undine_inv`: inverter from `ua[0]` to `ua[1]`,
power stripes, via stacks) that passes all of the above. `tt_um_undine_inv` was also run through the official precheck
(`tt-support-tools`, Magic DRC, KLayout FEOL/BEOL/offgrid, pin, boundary, power, analog-pin and Yosys checks): all pass.

### Assembling a tile

An agent (or a script, with `undine call`) assembles a tile in a changeset with the `tt_` tools, after placing the
blocks with `place_cell` (a hardened macro imported with `import_layout`, an analog cell of the library). Each one
draws into the changeset's layout as one operation, takes `dry_run`, and, like `route`, refuses a shape that would
touch another net or break a spacing, saying what and where:

| Tool | What it draws |
|---|---|
| `tt_frame` | the cell's layout (made if missing): the `prBoundary` of the 1x2 or 2x2 area, every template pin on met4 and its pin purpose, and the `VGND` / `VDPWR` stripes (default 2 um wide, `VGND` 7 um and `VDPWR` 4 um from the east edge, 5 um from the bottom and top), labelled. Template pins get a label only when something connects them |
| `tt_connect_pin` | a template pin to a placed cell's pin (`to: {instance, pin}`: a hardened macro's edge pin, to the centre of its pin shape) or to a point: a met4 drop to the run's height, a via stack, the run on `layer` (default met3), a via stack onto the target's metal, and the pin's label. `hop` makes the drop leave met4 for met2 at that height (an antenna jumper); `run_y` runs at another height and turns to the target |
| `tt_power` | a cell's supply or rail at a point to the nearest stripe of its net (a via stack to met3, a met3 strap, a via3 array), or a hardened macro's vertical met4 straps (`instance`) to both stripes without met5: `VPWR` up to a met3 bus into `VDPWR`, `VGND` down to a met4 bus into `VGND` |
| `tt_tie_row` | one `sky130_fd_sc_hd__conb_1` per unused output (`uo_out`, `uio_out`, `uio_oe` without a label, or a list), its `LO` under the pin on the 2.76 um pitch, a stack and a drop up to the pin, in one row under the top edge with taps and fill, its rails strapped to the stripes |
| `tt_antenna_diode` | a tap and a `sky130_fd_sc_hd__diode_2` in a row of their own, its rails strapped to the stripes, and a stack from the diode up to `up_to` (default met2). Join the net to the point it answers (`tt_connect_pin` to it) |

The standard cells come from the PDK's GDS. With `schematic` (the default), `tt_tie_row` and `tt_antenna_diode` also
add their cells to the tile's schematic (`LO` on the pin's net, the diode on `net`, supplies `VDPWR` / `VGND`) and the
output ports the ties drive, so that LVS compares the same devices. That is a second operation after the layout's:
when it fails, the answer says so and the row stays drawn (add the cells by hand, or undo the operation). The rest of the schematic (the blocks, the ports
they use) is drawn as usual.

Two checks read a tile, before and after drawing:

- **`tt_floorplan`** checks the blocks given (`blocks: [{name, cell, x, y, rot, mirror}]`, from their layouts, or
  `{name, w, h, x, y}` as an estimate) or the cell's placed cells (standard cells left out): each inside the die, off
  the stripes and the template pins (`on_pins`: a macro whose own pins sit on them), no two overlapping; the area
  against the die (over `max_utilisation`, default 0.8, warns); a gap between two blocks narrower than `min_gap`
  (default 2 um) unless they abut; that each link (`links: [{from, to}]` between `block.pin` and template pins, by
  default the schematic's nets) leaves its block on the edge that faces its other end; the pitches of the pins two
  blocks, or a block and the template pins of one edge, join (links that do not line up need a jog); and for each channel, the jogs it needs against its tracks on
  `layers` (default met2 and met3: the channel's depth over the track pitch, the widest via pad plus the spacing).
- **`tt_connectivity`** extracts the tile's metal only (li1 to met4 and their vias; no diffusion, wells or
  substrate, which a flat LVS with the substrate as `VGND` would join) and checks that every ground label (`VGND`,
  `VSS`, `vssd1`, ..., any case) anywhere in the hierarchy is on a `VGND` stripe's net and every power label (`VPWR`,
  `VDD`, `vccd1`, ...) on `VDPWR`'s, that VGND and VDPWR are not one net, that no other label of a placed cell is on
  a stripe's net (a strap across a cell's own route; labels inside the PDK's standard cells are not checked, metal
  alone puts their pins on a rail where a tie or diode joins them), that no two top labels are one net, and that the
  pins of each schematic net's bound cells are one metal net, the top label's of that name. `tied` names labels tied
  to a supply or to each other by design (`uo_out[0]`, `xsar.VREFN` by instance or cell name), which those two rules
  leave out. A via3 on a MIM capacitor's `capm` joins the plate, not the met3 under it. Without the schematic's nets
  it is also the `tt_metal` check of the target, so the panel and the export run it; there, having no `tied`, a label
  on a stripe's net and two top labels on one net only warn, and a supply off its stripe, a VGND-VDPWR short or a top
  label on no metal fail.

The HTTP API serves both checks: `POST /api/p/{project}/l/{lib}/tapeout/{cell}/floorplan` and `.../connectivity`
([HTTP API](../reference/api.md#tiny-tapeout-tile-checks)).

Not covered: routes between blocks (draw them with `route`), tiles that need `VAPWR` (3.3 V), and a hardened macro
whose supply straps are horizontal or unlabelled (join them with `tt_power` at a point each). A macro's own labels
stay in its layout: the TT checks and the LEF read the top cell only, and LVS needs them.

## wafer.space - GF180MCU die

The layout is a whole die on gf180mcuD, the only PDK wafer.space's precheck accepts. The checks mirror the layout steps
of [gf180mcu-precheck](https://github.com/wafer-space/gf180mcu-precheck) (Apache-2.0):

- The PDK is gf180mcuD. A different open_pdks version than the one the precheck pins (`792ef670`) is a warning.
- The die starts at the origin and is exactly the size of the **slot**:

    | Slot | Die (um) |
    |---|---|
    | 1x1 | 3932 x 5122 |
    | 0p5x1 | 1936 x 5122 |
    | 1x0p5 | 3932 x 2531 |
    | 0p5x0p5 | 1936 x 2531 |

- The metal stack has 5 layers: nothing on Via5 (82/0) or MetalTop (53/0).
- A seal ring surrounds the die (GUARD_RING_MK, 167/5).
- Global density over the die, with dummy fill (datatype 4) counted as drawing: COMP 25-70%, Poly2 >= 14%,
  Metal1-5 >= 30%.
- With **Chip-on-Board**, the four ID cells (`gf180mcu_ws_ip__qrcode_id`, `__shuttle_id`, `__project_id`, `__marker`)
  are each placed once, where the project template puts them. The pad openings must also cover the slot's golden pad
  mask; the platform's precheck compares them, so Undine reports this as `manual`.

The sign-off suite runs the PDK deck three times, as the precheck does:

- the main checks, which leave out density, antenna and CUP;
- `decks=density`;
- `decks=antenna`.

It also runs Magic DRC and LVS when the cell has a schematic. The pad ring, the seal ring and the fill come from the
wafer.space project template (LibreLane); Undine checks the result but does not generate them.

The bundle holds `gds/<top>.gds`, `report.json` and `SUBMIT.md`. `SUBMIT.md` gives the precheck command for the slot,
and the steps on [platform.wafer.space](https://platform.wafer.space): create the project with the slot (and CoB),
link the GDS, and submit once the platform's precheck passes.

## ChipFoundry - Caravel user project (SKY130)

The layout is the user project wrapper of Caravel on sky130A or sky130B. Choose the **wrapper**: digital
(`user_project_wrapper`) or analog (`user_analog_project_wrapper`). The checks mirror the layout steps of
[cf-precheck](https://github.com/chipfoundry/cf-precheck) (Apache-2.0), on the cell renamed to the wrapper's name:

- No `#` or `/` in cell names.
- A prBoundary (235/4) covers exactly the user area, 0,0 to 2920,3520 um. The clear-area density deck measures inside it.
- Nothing lies beyond the outer edge of the power rings, (-43.63, -38.27) to (2963.25, 3557.95) um.
- **XOR of the wrapper's edge:** what lies outside the user area (the pin stubs and the power rings) must be identical to
  Caravel's empty wrapper. As in cf-precheck, Undine leaves out labels and treats pin shapes as their drawn layer. It
  also erases met5 on the left and right and met4 at the top and bottom, so straps may run into the rings. Like
  Magic's erase in cf-precheck, that takes the vias on the erased metal too: via4 at the sides, via3 and via4 at the
  top and bottom.

    Undine does not ship Caravel's files, so the XOR needs one. Download
    `gds/user_project_wrapper_empty.gds.gz` (or the analog one) from
    [chipfoundry/caravel](https://github.com/chipfoundry/caravel). Put it in a directory the server may read
    (`--import-root`, default your home directory) and enter its path as **golden_gds**. Without it, the XOR is `manual`.

- The GPIO defaults in `verilog/rtl/user_defines.v` and the CVC checks on io_oeb are `manual`. cf-precheck reads them
  from the repository and the extracted netlist.

The sign-off suite runs the sky130 decks that cf-precheck runs (FEOL, BEOL, offgrid, clear-area density, pin labels,
zero area), Magic DRC, Magic's [antenna check](#antenna-check), and LVS.

### LVS of a hardened wrapper

A wrapper hardened from its RTL has no schematic. Its LVS compares the layout with the powered netlists of its
LibreLane run instead, as cf-precheck compares it with `verilog/gl`: of the finished runs whose top cell is the layout
cell, the suite takes the newest whose final GDS has the layout's top cell (the run you imported), else the newest,
reads its `final/pnl/<top>.pnl.v` and the macros' `.pnl.v` the run copied (`macros/<flow>/`), and writes them as SPICE
with the PDK's standard cells (Magic + Netgen; KLayout LVS is not run on it). A later run you have not imported does
not replace it. The sign-off panel names the run as the check's reference, with "its GDS is not this layout" when no
run's GDS is the layout; importing another run makes the check outdated. `POST .../netgen-lvs` with `librelane_run`
compares with another run. A constant no tie cell drives (`assign io_oeb[3] = 1'b0`) is a net of its own. Two ports
of the wrapper an `assign` makes one net (`assign io_out[5] = io_out[4]`) stop the check with a message: Magic's
extraction names that net after one of the two labels, and Netgen cannot match both pins. Drive each port from its own
buffer.

The cells a run adds for the layout alone (fill, tap, decap, antenna diode) are left out of both sides, also in the
macros. LibreLane's stream-out gives each macro's copies of the standard cells a prefix of two characters
(`SB_sky130_fd_sc_hd__decap_3`); Undine knows them by the PDK's name, so the physical ones lose their devices in
Magic's copy (and in KLayout's) as the design's own do.

The comparison is flat. On the `user_project_wrapper` of an RV32I microcontroller with two macros (708k devices,
368k nets) the check took 38 minutes: Magic extracted in 2 minutes and Netgen compared in 36; preparing the reference took 10 s once, and is
kept while the run's netlists stay the same. The check runs in the background like the others, within the 3-hour limit
of each step of a Magic + Netgen job (it has no shorter limit of its own), so the suite starts it with the rest; other
checks finish while it runs.

### Importing a run with macros

A run that places macros brings each macro's copies of the standard cells into the library, under their prefix: 99
`SB_` cells and 44 `KW_` cells for the two macros above, as layout-only cells of their own (the library stores one file
per cell). The import's answer counts them (`stdcell_copies`). When you import a later run, replacing the macro cells,
the old run's set is no longer placed: the answer lists it (`unplaced_stdcell_copies`), and an import with `prune:
true` (`undine import --prune`) deletes those copies. It deletes only prefixed copies of standard cells that no cell
places and whose folder holds nothing but the layout; a cell under the PDK's own name is never listed or deleted.

### The repository tree

With **template**, the path of a checkout of
[chipfoundry/caravel_user_project](https://github.com/chipfoundry/caravel_user_project) on the server (the one the
wrapper flow hardens with), the bundle also holds `caravel_user_project/`, the repository to submit:

- the template's files without its example design: `user_proj_example`'s RTL, views and OpenLane configuration, its
  tests (`verilog/dv/io_ports`, `la_test1`, `la_test2`, `mprj_stimulus`, `wb_port`, `dv/cocotb/user_proj_tests`,
  taken out of `cocotb_tests.py`) and the CI workflow that hardens and verifies them;
- the exported GDS as `gds/user_project_wrapper.gds`, and from the wrapper's LibreLane run (the one the LVS takes, or
  `run`) the LEF, DEF, SDC, powered netlists (`verilog/gl/`), SPEF and timing views of the wrapper and its macros;
- `verilog/rtl/`: the wrapper's RTL and each macro's sources, from the run that made the macro the wrapper placed
  (dependency RTL included), with `uprj_netlists.v` and `verilog/includes/` listing them in the order of the macro run's
  `VERILOG_FILES`, a file two macros share once;
- `openlane/user_project_wrapper/config.json`: the run's LibreLane configuration with its paths rewritten to the tree;
- `lvs/user_project_wrapper/lvs_config.json` with the design's netlists, for cf-precheck's LVS;
- `signoff/user_project_wrapper/`: the run's metrics, resolved configuration, STA summary, LVS, DRC and antenna
  reports, `OPENLANE_VERSION` and `PDK_SOURCES`. The SDF and the per-corner timing reports stay in the run (hundreds of MB);
- `design_info.yaml`'s clock set to the run's clock period.

What is your design's own comes as paths on the server: **user_defines** (`verilog/rtl/user_defines.v`, the GPIO
power-on modes; without it the template's stays and the export warns) and **dv** (directories of your tests,
separated by commas, copied into `verilog/dv/` and run by its Makefile). The export checks that the run's GDS has the
exported top cell (`cf_tree_run`, a warning otherwise). `report.json` records the tree (`caravel_user_project`): the
run, the template's commit and the open_pdks commits its Makefile pins for the precheck (`OPEN_PDKS_COMMIT`) and for
its LVS (`OPEN_PDKS_COMMIT_LVS`), and the sha256 of every file of the tree (`files`). The tree's files are copies,
never links to the run's: editing the tree leaves the run and the bundle's GDS as they are. With the zip, a wrapper
with large macros takes a few hundred MB.

The bundle holds `gds/<wrapper>.gds`, `report.json` and `SUBMIT.md`. Without the tree, `SUBMIT.md` lists the files to
add to the `caravel_user_project` repository next to the GDS, then the two ChipFoundry CLI steps: `cf precheck`, then
`cf push`. With it, `SUBMIT.md` gives the cf-precheck command to run the precheck locally in ChipFoundry's image
(`--magic-drc`, the golden Caravel of the image, the PDK version the template pins and the one its LVS uses);
`cf precheck` itself uploads its results. Undine does not run cf-precheck: it needs ChipFoundry's container, two PDK
versions and an hour or more.

## Layout hygiene only (any shuttle)

This target checks what every shuttle needs, for designs that target none of the shuttles above:

- one top cell;
- the database unit;
- no zero-area shapes;
- the origin;
- the highest metal.

On a sky130 PDK its sign-off suite also runs Magic's [antenna check](#antenna-check).
