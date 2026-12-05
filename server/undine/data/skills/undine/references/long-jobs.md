# Long jobs: keeping the wall clock short

A large design job (a mixed-signal top, a hardened macro, a chip-level wrapper) spends most of its time waiting.
It waits for ngspice runs (one thread each; a transistor-level top's transient takes from minutes to over an hour),
for LibreLane runs (minutes to tens of minutes), and for the loop of run, read, change and run again. The tool calls
themselves cost little, even when Undine runs on another machine: a call's round trip is under a second, next to
minutes of simulation. So what saves time is how you plan the runs, not fewer calls.

## Explore cheaply, confirm expensively

- **Explore at the block level.** Size and debug a block on its own testbench before you run the top. Run the
  transistor-level top to confirm, not to search.
- **Use stand-ins while exploring.** A behavioural model of a slow block (`substitute`, see
  [specs.md](specs.md)) makes a top-level run minutes instead of an hour. Measure the real cell once at the end
  (`substitute: {"lib/cell": null}`), and report which figures were measured with a model.
- **Keep exploration testbenches short.** Use the fewest conversions or cycles that show the figure. A coarser
  `maxstep` (`options`) is fine while you are looking for a direction. Run the long transient, the ramp for DNL / INL
  or the FFT, once the design has stopped changing.
- **Set the time limit up front.** A run longer than the default limit is stopped, and you then run it again. Give
  a long transient `time_limit_s` from the start.

## Fan out instead of running one after another

- **One call for all points.** `check_specs(..., corners: ["all"], temps: [...])` runs every corner and temperature
  as its own job, side by side. The server runs as many simulations at once as it has cores, less two
  (`UNDINE_SIM_JOBS`). Asking for one corner after another wastes that.
- **`sweep` for a choice of values.** It measures every combination at once, up to its per-call limit, and ranks
  them. Do not edit, run, read and edit again for each value.
- **Start independent runs before waiting on any.** `run_simulation` returns its `job` once `wait_s` has passed, so
  start every independent testbench first. Then `wait_for(events=["job:<id>", ...])` on all of them.
- **Run LibreLane trials side by side.** Each `run_librelane` starts at once as its own job. When you try settings
  (die size, density, buffering, pin order), write the variants as separate flows and start them together. Then
  compare `get_librelane_result` for each. Mind the machine's memory: a large macro's run takes several GB.
- **Start the longest job first.** A hardening run, the post-layout extraction of a top, a long transient: start it
  as soon as its inputs are final. Then write the README section, the intent or the next testbench while it runs.

## Wait without polling, and do not repeat work

- **Wait with `wait_for`.** Use `wait_for(events=["job:<id>"])`, not a loop of sleeps. It returns when the job ends.
- **Runs on the same inputs are reused.** `check_specs` and `sweep` reuse a finished run whose netlist, models and
  options are unchanged. Pass `fresh: true` only to verify a design independently.
- **Verify by reading first.** A reviewer reads the jobs behind the claims: `get_librelane_result`,
  `run_simulation(job=...)` for a finished run, `get_drc_report`, `get_lvs_report`, and the `points` and `runs` of
  `check_specs`. Rerun fresh only the figures that matter most, or the ones that look wrong. Rerunning every
  simulation doubles the time and adds little.
- **Cancel what a change made outdated.** After an edit that changes a running job's inputs, `cancel_job` it rather
  than waiting for a result you will not use.
- **Fix in a batch.** After a review, make every change that affects the same runs first, then rerun once. Do not
  rerun after each fix.
