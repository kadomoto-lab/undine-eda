<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="web/public/brand/undine-logo-dark.svg">
    <img src="web/public/brand/undine-logo.svg" alt="Undine" width="420">
  </picture>
</p>

<p align="center">
  <strong>An AI-native, web-based EDA environment for custom IC design.</strong><br>
  From schematic to tapeout in the browser, with one API that people, scripts and AI agents share.
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-1b4c5e"></a>
  <a href="https://kadomoto-lab.github.io/undine-eda/getting-started/install/#other-pdks"><img alt="PDKs: SKY130, GF180MCU, IHP SG13G2" src="https://img.shields.io/badge/PDK-SKY130%20%C2%B7%20GF180MCU%20%C2%B7%20SG13G2-72bfc6"></a>
  <a href="https://kadomoto-lab.github.io/undine-eda/getting-started/connect-ai/"><img alt="MCP" src="https://img.shields.io/badge/MCP-Claude%20Code%20%C2%B7%20Claude%20Desktop-b7a9ee"></a>
  <a href="https://kadomoto-lab.github.io/undine-eda/roadmap/"><img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-e6c88f"></a>
</p>

<p align="center">
  <a href="https://kadomoto-lab.github.io/undine-eda/">Documentation</a> ·
  <a href="https://kadomoto-lab.github.io/undine-eda/ja/">日本語</a> ·
  <a href="#getting-started">Getting started</a> ·
  <a href="https://kadomoto-lab.github.io/undine-eda/tutorials/inverter/">Tutorial</a> ·
  <a href="https://kadomoto-lab.github.io/undine-eda/getting-started/connect-ai/">Connect an AI agent</a> ·
  <a href="https://kadomoto-lab.github.io/undine-eda/roadmap/">Roadmap</a> ·
  <a href="CONTRIBUTING.md">Contributing</a>
</p>

<p align="center">
  <img src="docs/images/hero.gif" alt="Zooming from the whole 11-bit SAR ADC layout into its comparator" width="100%">
</p>

<p align="center">
  <sub>An 11-bit SAR ADC designed in Undine with an AI agent: 0.067 mm² on SKY130, DRC and LVS clean. On each block's
  extracted layout at the tt corner it simulates at SNDR 67.09 dB, SFDR 81.62 dB and 245 µW
  (<a href="https://kadomoto-lab.github.io/undine-eda/tutorials/sar-adc/">case study</a>, with its limits).</sub>
</p>

Undine (pronounced *uhn-deen*) is built for analog and mixed-signal design. The design database, the PDK, DRC / LVS and simulation run on a
server; the browser only draws. Everything the editor does is an HTTP call, so an AI agent can do it too, and its edits
arrive as a proposal that you review, check and adopt or discard.

> [!IMPORTANT]
> Undine is alpha software, and its server has no sign-in yet. Run it on your own machine or on a network you trust.

## Features

- **Design in the browser.** Xschem-compatible schematics; layout drawn from the PDK's layers and PCells, or generated
  from the schematic; Verilog and SystemVerilog per cell.
- **Verify on the server.** ngspice with specs measured at corners and temperatures; KLayout and Magic / Netgen DRC
  and LVS; parasitic extraction and simulation of the extracted layout.
- **Agents propose, people decide.** An MCP server for Claude Code and Claude Desktop, the `undine` command and a
  Python client. Each proposal is a changeset on its own git branch, with checks before and after.
- **Design intent.** Each cell carries its goals, constraints and specs, and checks and agents work from them.
- **Reproducible projects.** The PDK is pinned by commit and tree hash, libraries are packages pinned by content, and
  every edit is in an operation log and in git.
- **Three open PDKs and three shuttles.** SKY130, GF180MCU and IHP SG13G2 through
  [ciel](https://github.com/fossi-foundation/ciel); checks and submission bundles for Tiny Tapeout, wafer.space and
  ChipFoundry.

<table>
  <tr>
    <td width="50%"><img src="docs/images/showcase-cell.png" alt="The sar_adc cell page: the notes and specs of its design intent"><br><sub><b>Cells and intent</b>: a cell's goals, constraints and specs</sub></td>
    <td width="50%"><img src="docs/images/showcase-schematic.png" alt="Top-level schematic of the SAR ADC"><br><sub><b>Schematic</b>: Xschem-compatible editing</sub></td>
  </tr>
  <tr>
    <td><img src="docs/images/showcase-simulation.png" alt="ngspice transient of the comparator's outputs in the browser"><br><sub><b>Simulation</b>: ngspice on the server, waveforms in the browser</sub></td>
    <td><img src="docs/images/showcase-comparator.png" alt="Layout of the SAR ADC's dynamic comparator"><br><sub><b>Layout</b>: server-rendered tiles in the PDK's layers</sub></td>
  </tr>
  <tr>
    <td><img src="docs/images/drc.png" alt="DRC result browser with a met1 spacing marker"><br><sub><b>DRC / LVS</b>: KLayout or Magic decks, markers in the layout</sub></td>
    <td><img src="docs/images/changeset.png" alt="Changeset review: an agent's proposal with its diff and before/after checks"><br><sub><b>Changesets</b>: an agent's proposal waiting for a person</sub></td>
  </tr>
</table>

## Getting started

### Try it in one line

With [Docker](https://docs.docker.com/get-docker/) or Podman (an x86-64 image; Apple silicon runs it under emulation):

```sh
docker run -p 127.0.0.1:8700:8700 ghcr.io/kadomoto-lab/undine-eda
```

Then open <http://localhost:8700>. The image has the server and the UI, ngspice, KLayout, Magic, Netgen, Xschem,
Verilator, the SkyWater sky130A PDK (Apache-2.0) and two projects: `demo`, the inverter of the
[tutorial](https://kadomoto-lab.github.io/undine-eda/tutorials/inverter/) with its schematic, testbench and LVS-clean
layout, and `sky130_ip`, the [SKY130 IP](https://github.com/kadomoto-lab/sky130_ip) (28 analog cells with layouts,
testbenches and specs; 34 digital cells, from a UART to an RV32I CPU). Projects live in the container; add `-v undine-projects:/home/undine/undine-projects` to keep them
([more](https://kadomoto-lab.github.io/undine-eda/getting-started/install/#docker)).

Or open it in your browser with GitHub Codespaces (on your account's free quota; the port is private to you):

[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/kadomoto-lab/undine-eda?quickstart=1)

The codespace opens as VS Code in the browser, with a welcome page; Undine itself runs in it on port 8700. Open the
**Ports** tab at the bottom and click the globe icon of **Undine (8700)** to open it in a new tab.

### Install from source

#### Prerequisites

- Linux x86-64, or Windows with WSL2
- [pixi](https://pixi.sh/); `./setup.sh` uses it to install Python, Node, ngspice, Xschem, Magic, Netgen and Verilator
- The [KLayout application](https://www.klayout.de/build.html) 0.30 or later
  ([per distribution](https://kadomoto-lab.github.io/undine-eda/getting-started/install/#per-distribution))

#### Install and run

```sh
git clone https://github.com/kadomoto-lab/undine-eda.git
cd undine-eda
./setup.sh                                          # environments, UI build, the sky130 PDK through ciel, a check
pixi run python -m undine new demo --pdk sky130A    # a project in ~/undine-projects
pixi run serve                                      # then open http://127.0.0.1:8700
```

> [!TIP]
> `./setup.sh check` (or `pixi run doctor`) says what is missing and the command that fixes it.

Then follow [Your first cell: an inverter](https://kadomoto-lab.github.io/undine-eda/tutorials/inverter/): draw a schematic, simulate it and lay it out.

### Connect an AI agent

With Claude Code, register Undine once from the repository's directory:

```sh
claude mcp add --scope user undine -- "$PWD/.pixi/envs/default/bin/python" -m undine mcp-stdio
```

Then ask Claude for a change to a design, for example to size a cell for a delay spec, and review its proposal in
Undine. [Connect an AI agent](https://kadomoto-lab.github.io/undine-eda/getting-started/connect-ai/) covers Claude Desktop, other MCP clients and the
in-app agent; [Design with an AI agent](https://kadomoto-lab.github.io/undine-eda/tutorials/agent/) walks through a whole session.

## Documentation

The documentation is at [kadomoto-lab.github.io/undine-eda](https://kadomoto-lab.github.io/undine-eda/), in English
and Japanese. Its source is in [`docs/`](docs/); `pixi run -e docs docs-serve` serves it locally.

- **Start:** [Install](https://kadomoto-lab.github.io/undine-eda/getting-started/install/) · [First project](https://kadomoto-lab.github.io/undine-eda/getting-started/first-project/) ·
  [Overview](https://kadomoto-lab.github.io/undine-eda/overview/)
- **Tutorials:** [An inverter](https://kadomoto-lab.github.io/undine-eda/tutorials/inverter/) · [With an AI agent](https://kadomoto-lab.github.io/undine-eda/tutorials/agent/) ·
  [Tiny Tapeout](https://kadomoto-lab.github.io/undine-eda/tutorials/tiny-tapeout/) · [Case study: an 11-bit SAR ADC](https://kadomoto-lab.github.io/undine-eda/tutorials/sar-adc/)
- **Guides:** [Cells and intent](https://kadomoto-lab.github.io/undine-eda/guide/cells/) · [Schematic](https://kadomoto-lab.github.io/undine-eda/guide/schematic/) ·
  [Layout](https://kadomoto-lab.github.io/undine-eda/guide/layout/) · [Simulation and RTL](https://kadomoto-lab.github.io/undine-eda/guide/rtl/) · [Verification](https://kadomoto-lab.github.io/undine-eda/guide/verification/) ·
  [Changesets](https://kadomoto-lab.github.io/undine-eda/guide/changesets/) · [PDKs](https://kadomoto-lab.github.io/undine-eda/guide/pdks/) · [Libraries](https://kadomoto-lab.github.io/undine-eda/guide/libraries/) ·
  [Tapeout](https://kadomoto-lab.github.io/undine-eda/guide/tapeout/)
- **Reference:** [Command line](https://kadomoto-lab.github.io/undine-eda/reference/cli/) · [Data on disk](https://kadomoto-lab.github.io/undine-eda/reference/data/) ·
  [HTTP API](https://kadomoto-lab.github.io/undine-eda/reference/api/)
- **Help:** [Troubleshooting and FAQ](https://kadomoto-lab.github.io/undine-eda/troubleshooting/) · [Issues](https://github.com/kadomoto-lab/undine-eda/issues)

日本語のドキュメントは [ホーム](https://kadomoto-lab.github.io/undine-eda/ja/) から。すべてのページに日本語版があります。

## Built on

[KLayout](https://www.klayout.de/), [Xschem](https://xschem.sourceforge.io/), [ngspice](https://ngspice.sourceforge.io/),
[Magic](http://opencircuitdesign.com/magic/), [Netgen](http://opencircuitdesign.com/netgen/),
[Verilator](https://www.veripool.org/verilator/), [LibreLane](https://github.com/librelane/librelane),
[OpenVAF](https://openvaf.semimod.de/), [open_pdks](https://github.com/RTimothyEdwards/open_pdks),
[ciel](https://github.com/fossi-foundation/ciel) and the open PDKs from SkyWater, GlobalFoundries and IHP. Their
licenses are listed in [Licenses](https://kadomoto-lab.github.io/undine-eda/licenses/).
