# Install

## Docker

The quickest way to try Undine: one image with everything, started with one line (Docker or Podman, x86-64; Apple
silicon runs it under emulation, see below):

```sh
docker run -p 127.0.0.1:8700:8700 ghcr.io/kadomoto-lab/undine-eda
```

Then open <http://localhost:8700>. `127.0.0.1:` keeps the port on your own machine: Undine has no sign-in yet, so do
not publish it to a network you do not trust.

| In the image | |
|---|---|
| Undine | the server with its Rust core and the built UI, from `main` (`:latest`) or a release (`:0.1.0`) |
| Tools | ngspice 47 with OSDI, the KLayout application 0.30.12, Magic, Netgen, Xschem, Verilator, the sky130 PCell environment (gdsfactory 8) |
| PDK | SkyWater sky130A ([Apache-2.0](https://github.com/google/skywater-pdk/blob/main/LICENSE)) through ciel, at the commit Undine is tested with, in `/opt/pdk`; without sky130B and the I/O and SRAM libraries (`sky130_fd_io`, `sky130_sram_macros`) |
| Sample | the project `demo`: library `mylib` with the inverter of the [tutorial](../tutorials/inverter.md), its schematic, symbol, testbench `tb_inv` and an LVS-clean layout |
| IP | the project `sky130_ip`: [kadomoto-lab/sky130_ip](https://github.com/kadomoto-lab/sky130_ip) (Apache-2.0) at its release 0.3.0, a git clone on `master`, set up for Undine (`undine git-setup`: changesets open on it). Library `sky130_ana_ip`: 28 analog cells (OTAs, comparators, a bandgap, an LDO, DACs, oscillators, ...) with schematics, DRC / LVS-clean layouts, testbenches and specs. Library `sky130_dig_ip`: 34 digital cells (an RV32I CPU and a small SoC, APB peripherals, FIFOs, a RAM, ...) in RTL with testbenches, 33 of them hardened into layouts. Each library's README says what every cell does and why. Run results are not included: simulations and checks run again |

Projects are in `/home/undine/undine-projects` inside the container, not in the image: a new `docker run` starts
again from the two projects above. To keep your work, give the container a name and put the projects in a named
volume (the first run copies the two projects into it):

```sh
docker run --name undine -p 127.0.0.1:8700:8700 -v undine-projects:/home/undine/undine-projects ghcr.io/kadomoto-lab/undine-eda
```

A volume made with an earlier image keeps what it has: Docker copies the image's projects only into an empty volume.
To add `sky130_ip` to such a volume, clone it from a container of the new image:
`docker exec undine git clone https://github.com/kadomoto-lab/sky130_ip /home/undine/undine-projects/sky130_ip`,
then set it up for Undine's changesets with `docker exec undine undine git-setup sky130_ip`.
A volume whose `sky130_ip` came from an earlier image already has the clone but not its setup (opening a changeset
on it is refused as not set up): run `docker exec undine undine git-setup sky130_ip` once.

Start it again later with `docker start -a undine`. (Without a volume, your work is in the stopped container that
`docker ps -a` lists, until you remove it.)

The command line works in the running container, e.g. `docker exec -it undine undine doctor` or
`docker exec -it undine bash`. Undine's environment is active there, so the docs' `pixi run ...` is just the command
(`pixi run` itself also works: it runs the command); the repository's examples are in `~/examples`, and the server
runs with MCP on, so `undine call ...` works. Other PDKs (GF180MCU, IHP SG13G2) are not in the image;
[install from source](#1-before-you-start) for them.

The image is linux/amd64. On Apple silicon, Docker runs it under emulation and warns that the platform does not match;
add `--platform linux/amd64` to the command to silence that.

### GitHub Codespaces

[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/kadomoto-lab/undine-eda?quickstart=1)

The repository's dev container (`.devcontainer/devcontainer.json`) runs the same image in a codespace, on your GitHub
account's free quota. The codespace opens as VS Code in the browser, showing Undine's source and a welcome page
(`.devcontainer/WELCOME.md`); Undine starts with it, on port 8700, and opens in a browser tab of its own. If that tab
does not open (a browser can block it), open the **Ports** tab in VS Code's bottom panel and click the globe icon
(**Open in Browser**) of **Undine (8700)**. The forwarded port is private (the default),
so only you, signed in to GitHub, can reach it; leave it that way. The terminal in the codespace has the same
command line as `docker exec` above. A running codespace uses your compute quota, and a stopped one still uses your
storage quota (the image is about 3.6 GB): when you are done, delete it at <https://github.com/codespaces>.

## Install from source

The rest of this page installs Undine on your machine with pixi: for your own work, other PDKs and development.

## 1. Before you start

| You need | Check | Get it |
|---|---|---|
| Linux x86-64 (or WSL2) with glibc 2.28+ | `ldd --version` | Ubuntu 20.04+, RHEL / Rocky / AlmaLinux 8 or 9; see [per distribution](#per-distribution) |
| git, curl | `git --version` | `sudo apt install git curl` / `sudo dnf install git curl` |
| [pixi](https://pixi.sh/) | `pixi --version` | the installer below (one binary in `~/.pixi/bin`), then open a new shell |
| KLayout application 0.30+ (DRC / LVS) | `klayout -v` | the official package for your distribution, [below](#per-distribution); `./setup.sh check` prints the command |
| ~5 GB of disk | | mostly the PDK and the EDA tools |

```sh
curl -fsSL https://pixi.sh/install.sh | sh     # pixi
```

pixi provides everything else from [`pixi.toml`](https://github.com/kadomoto-lab/undine-eda/blob/main/pixi.toml) (one lock file, [`pixi.lock`](https://github.com/kadomoto-lab/undine-eda/blob/main/pixi.lock)): Python, the server, Node.js
for the UI, Xschem, Netgen, Magic, Verilator, vlsirtools, [ciel](https://github.com/fossi-foundation/ciel) for the PDKs, two
PCell environments (gdsfactory 8.x on kfactory for sky130 and IHP's PyCells, gdsfactory 7.9 for GF180MCU), and the Rust
toolchain that builds the server's native core (`server/src`, compiled into the server package). No system Python,
Node, Rust or conda is needed, and these are the same on every distribution. ngspice is built from source inside the pixi
environment by `setup.sh` (step `ngspice`, with pixi's own C compiler): conda-forge's ngspice has no OSDI, which the IHP
models need. The KLayout
application is the one exception: its conda packages no longer install from conda-forge, so it comes from klayout.de as a system
package (the server itself uses the `klayout` Python module from PyPI, through pixi).

### Per distribution

The KLayout application from [klayout.de/build.html](https://www.klayout.de/build.html) (0.30.12, the version of the Python
module in `pixi.lock`). `apt` / `dnf` install its dependencies from the distribution's standard repositories; no EPEL is needed.

| Distribution | KLayout package | Install | Dependencies it pulls in |
|---|---|---|---|
| Ubuntu 22.04 | [Ubuntu-22 .deb](https://www.klayout.org/downloads/Ubuntu-22/klayout_0.30.12-1_amd64.deb) | `sudo apt install ./klayout_0.30.12-1_amd64.deb` | Qt 5.15, Ruby 3.0, Python 3.10, libgit2 1.1 |
| Ubuntu 24.04 | [Ubuntu-24 .deb](https://www.klayout.org/downloads/Ubuntu-24/klayout_0.30.12-1_amd64.deb) | `sudo apt install ./klayout_0.30.12-1_amd64.deb` | Qt 5.15, Ruby 3.2, Python 3.12, libgit2 1.7 |
| Ubuntu 20.04 | `Ubuntu-20` .deb (same file name) | as above | Qt 5, Ruby, Python 3 of that release |
| RHEL / Rocky / AlmaLinux 9 | [RockyLinux_9 .rpm](https://www.klayout.org/downloads/RockyLinux_9/klayout-0.30.12-0.x86_64.rpm) | `sudo dnf install ./klayout-0.30.12-0.x86_64.rpm` | qt5 (base, multimedia, svg, tools, xmlpatterns) 5.15, Ruby 3.0, Python 3.9, http-parser |
| RHEL / Rocky / AlmaLinux 8 | [CentOS_8 .rpm](https://www.klayout.org/downloads/CentOS_8/klayout-0.30.12-0.x86_64.rpm) | `sudo dnf install ./klayout-0.30.12-0.x86_64.rpm` | qt5 (as above), Ruby 2.5, Python 3.6, libgit2 |
| CentOS 7 | | not supported: glibc 2.17 is older than the pixi environment needs (Node.js for the UI needs 2.28), and CentOS 7 reached end of life in 2024 | |

Also needed on every distribution: **`pmap`** (package `procps` on Debian / Ubuntu, `procps-ng` on the RHEL family). The sky130
KLayout LVS deck calls it to log memory use and fails without it. It is part of any normal installation but missing from minimal
container images.

Tested: Ubuntu 22.04 (WSL2), Ubuntu 24.04, Rocky Linux 8 and 9 (containers): `./setup.sh`, the demo designs, simulation and the Tiny Tapeout
sign-off suite (KLayout DRC / LVS, Magic DRC, Magic + Netgen LVS). The other rows follow the same packages but have not been run.

## 2. Install

```sh
git clone https://github.com/kadomoto-lab/undine-eda.git
cd undine-eda
./setup.sh
```

`setup.sh` runs these steps and can be re-run at any time (e.g. after a `git pull`); give step names to run only some of them
(`./setup.sh web`, `./setup.sh --help`):

| Step | Same as | What it does |
|---|---|---|
| `install` | `pixi install -e default`, `-e pcell` and `-e pcell-gf180` | the default environment (server, Node, EDA tools) and the PCell environments: gdsfactory 8 for sky130 (and IHP's PyCells), gdsfactory 7.9 for GF180MCU (the `docs` environment is only for this documentation and its screenshots) |
| `ngspice` | `pixi run ngspice` | builds ngspice 47 with OSDI into the default environment (a few minutes, once; skipped when it is there) |
| `web` | `pixi run web` | builds the UI into `web/dist` |
| `pdk` | close to `pixi run pdk` ([differences](../guide/pdks.md#sky130)) | downloads and enables the SKY130 PDK with ciel (into `$PDK_ROOT`, default `~/.ciel`), pinned to the version Undine is tested with; skipped when that version is already there |
| `osdi` | `pixi run osdi` | not run by default: compiles the Verilog-A models of installed IHP PDKs with OpenVAF, for ngspice (see [IHP SG13G2 Verilog-A models](../guide/pdks.md#ihp-sg13g2-verilog-a-models)) |
| `check` | `pixi run doctor` | runs only the check (below); every run of `setup.sh` ends with it |

!!! note "Upgrading from an older Undine"

    A project records the tool versions it was made with in its `undine.lock`. After an update to ngspice 47, its
    dependency check warns `ngspice: locked 41, here 47 from pixi (…)` (a warning, not a lock issue). Once you have
    checked its results,
    record the new version with `pixi run python -m undine lib lock PROJECT` (see [undine.lock](../guide/libraries.md#undinelock)).

### Other PDKs

GF180MCU, IHP SG13G2 and other versions of SKY130 are installed with ciel too. [PDKs](../guide/pdks.md) lists the
tested versions and what works on each, [installs them](../guide/pdks.md#installing-a-pdk), and explains how a project
is pinned to its PDK and how to move it to another version.

## 3. Check and fix

`setup.sh` ends with a check; run it alone with `./setup.sh check` (or `pixi run doctor`). Each line says what was found
and, when something is missing, the command that fixes it:

```
 ✓ klayout Python module >= 0.30          ok  0.30.12
 ✓ a PDK                                  ok  sky130A@8afc8346a57f, sky130B@8afc8346a57f
 - klayout (DRC / LVS)                    missing  [recommended]  -> install the KLayout application (>= 0.30) ...
```

`required` items are needed to start; without a `recommended` one a feature is off (simulation, DRC/LVS, PCells). Inside `pixi run`
(and in a server the MCP launcher starts from it) the tools come from the pixi environment (`$UNDINE_TOOLS`; unset, from the server's own
environment, then `~/undine-tools`), everything else from `PATH`, so tools installed another way (apt, Homebrew, IIC-OSIC-TOOLS,
source builds) work too. PDKs are found in `$PDK_ROOT`, `~/.ciel` and `~/.volare`
([Where Undine looks for PDKs](../guide/pdks.md#where-undine-looks-for-pdks)).

## Without pixi

Python 3.10+ and Node 20.19+ from the system (Node 22.12+ to run the web tests, `npm test`):

```sh
python3 -m venv .venv
.venv/bin/pip install -e "server[pdk,dev]"     # server with its Rust core (needs cargo, e.g. rustup), ciel, pytest
(cd web && npm ci && npm run build)                                      # UI
.venv/bin/ciel enable --pdk-family sky130 8afc8346a57fe1ab7934ba5a6056ea8b43078e71
```

Put ngspice (built with `--enable-osdi` for IHP), Xschem, Netgen (the LVS tool) and Magic on `PATH` (or in `$UNDINE_TOOLS/bin`). For PCells, create a Python 3.12
environment with the packages of `[feature.pcell.pypi-dependencies]` in `pixi.toml` (gdsfactory 8.32.2, which brings kfactory
0.23) and point `UNDINE_PCELL_PYTHON` to its `python`. For GF180MCU PCells, a second one with
`[feature.pcell-gf180.pypi-dependencies]` (gdsfactory 7.9.4), pointed to by `UNDINE_PCELL_GF180_PYTHON`. `vlsirtools` (optional netlister): `pip install vlsirtools`.

## Next steps

- [First project](first-project.md): create a project and take a tour of the window.
- [Connect an AI agent](connect-ai.md): let Claude or another AI app work in Undine.
- If the check reports a problem, see [Troubleshooting and FAQ](../troubleshooting.md).
