# Undine in one image: the server with its Rust core, the built UI, ngspice 47 (with OSDI), the KLayout application,
# Magic, Netgen, Xschem, Verilator, the sky130 PCell environment, the sky130A PDK and two projects: the sample `demo` and
# the SKY130 IP of kadomoto-lab/sky130_ip (`sky130_ip`).
#
#   docker build -t undine-eda .
#   docker run -p 127.0.0.1:8700:8700 undine-eda          # then open http://localhost:8700
#
# The tools come from the same pixi.lock as a source install (./setup.sh), so the image runs what Undine is tested
# with. Stages: `pdk` (ciel, the PDK), `build` (pixi environments, ngspice, the UI), and the runtime image.

ARG UBUNTU=ubuntu:24.04
# the sky130 commit Undine is tested with (server/undine/pdks/profiledata.py; the build stage checks it is still that)
ARG SKY130_COMMIT=8afc8346a57fe1ab7934ba5a6056ea8b43078e71
# the commit of kadomoto-lab/sky130_ip the image's project `sky130_ip` is cloned at (its release sky130_ana_ip 0.3.0 and
# sky130_dig_ip 0.3.0); the clone checks out exactly this commit, so a moved branch
# or tag cannot change the image
ARG SKY130_IP_REPO=https://github.com/kadomoto-lab/sky130_ip.git
ARG SKY130_IP_COMMIT=92acb45122dbd1a8b05b0b77963302e9c42244a6

# ---------------------------------------------------------------------------------------------------------------- pdk
FROM python:3.12-slim AS pdk
ARG SKY130_COMMIT
ENV PDK_ROOT=/opt/pdk
# ciel 3.2.0 and its dependencies, each pinned by hash
COPY docker/ciel-requirements.txt /tmp/ciel-requirements.txt
RUN pip install --no-cache-dir --require-hashes --no-deps -r /tmp/ciel-requirements.txt && rm /tmp/ciel-requirements.txt
# ciel reads release metadata from the GitHub API, anonymously (CI passes no token). For a local build that hits the
# rate limit, pass a token without scopes as the optional secret github_token
# (`--secret id=github_token,env=GH_TOKEN`); it is seen only by this step. Trimmed after download (one hash per libs.ref/<lib> in a project's pin, so dropping a whole
# library keeps the others verifiable):
#   sky130B                                     the variant with the ReRAM layer; Undine's projects use sky130A
#   libs.ref/sky130_fd_io, sky130_sram_macros   pad ring and SRAM macros (~500 MB), for full-chip work outside Undine
RUN --mount=type=secret,id=github_token \
    export GITHUB_TOKEN="$(cat /run/secrets/github_token 2>/dev/null || true)"; \
    ciel enable --pdk-family sky130 "${SKY130_COMMIT}" \
 && v="$PDK_ROOT/ciel/sky130/versions/${SKY130_COMMIT}" \
 && rm -rf "$PDK_ROOT/sky130B" "$v/sky130B" "$v/sky130A/libs.ref/sky130_fd_io" "$v/sky130A/libs.ref/sky130_sram_macros" \
 && find "$PDK_ROOT" -name '*.tar.*' -delete \
 && test -f "$v/sky130A/libs.tech/ngspice/sky130.lib.spice" && du -sh "$PDK_ROOT"

# -------------------------------------------------------------------------------------------------------------- build
FROM ${UBUNTU} AS build
ARG SKY130_COMMIT
ARG PIXI_VERSION=0.84.2
ARG PIXI_SHA256=32523b4d1f43ca1583579252bbf7f977f83e4ce16f1333225379ece9f46bff0c
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl git \
 && rm -rf /var/lib/apt/lists/* \
 && curl -fsSL -o /usr/local/bin/pixi \
      "https://github.com/prefix-dev/pixi/releases/download/v${PIXI_VERSION}/pixi-x86_64-unknown-linux-musl" \
 && echo "${PIXI_SHA256}  /usr/local/bin/pixi" | sha256sum -c - && chmod 755 /usr/local/bin/pixi
WORKDIR /opt/undine

# the environments (default: the server with its Rust core, the EDA tools; pcell: gdsfactory 8 for sky130's PCells),
# exactly as pixi.lock pins them. GF180MCU's PCell environment and the docs environment are left out.
COPY pixi.toml pixi.lock ./
COPY server server
RUN pixi install --frozen -e default && pixi install --frozen -e pcell && rm -rf /root/.cache

# ngspice 47 with OSDI, built from source into the default environment (scripts/ngspice.sh, as ./setup.sh does), with
# the environment's binutils: this image has no system ones (a desktop's `ar` is usually there)
COPY scripts/ngspice.sh scripts/ngspice.sh
RUN t=/opt/undine/.pixi/envs/default/bin/x86_64-conda-linux-gnu \
 && AR=$t-ar RANLIB=$t-ranlib NM=$t-nm CXX=$t-g++ pixi run --frozen ngspice && rm -rf .pixi/build

# the UI into web/dist
COPY web web
RUN pixi run --frozen web && rm -rf web/node_modules /root/.npm

COPY . .
RUN test "$(pixi run --frozen python -m undine pdk tested sky130)" = "${SKY130_COMMIT}" \
      || { echo "SKY130_COMMIT is not the commit Undine is tested with: update it in the Dockerfile" >&2; exit 1; }
# Build-only parts of the default environment: the Rust toolchain (the core is compiled already) and Node.js (the UI
# is built). The C/C++ compilers stay: Verilator compiles its simulations with them.
RUN e=.pixi/envs/default && rm -rf $e/lib/rustlib $e/lib/librustc_driver-*.so $e/lib/libLLVM*-rust-* \
      $e/bin/cargo* $e/bin/rust* $e/bin/clippy-driver $e/bin/cargo-clippy $e/etc/conda/activate.d/rust.sh \
      $e/bin/node $e/bin/npm $e/bin/npx $e/bin/corepack $e/lib/node_modules $e/lib/libnode.so* \
      $e/share/doc $e/share/man $e/share/info \
 && rm -rf .git server/target

# ------------------------------------------------------------------------------------------------------------ runtime
FROM ${UBUNTU}
ARG SKY130_COMMIT
ARG SKY130_IP_REPO
ARG SKY130_IP_COMMIT
ARG KLAYOUT_VERSION=0.30.12
ARG KLAYOUT_SHA256=23480767fec91bc9a15e075a9bd6906ba85cd7fdda8b4040dde4ffc95c26a742
# the KLayout application (DRC / LVS decks) from klayout.de, the version of the klayout module in pixi.lock; pmap
# (procps) for sky130's KLayout LVS deck; git for projects and changesets; tini reaps the tools' processes
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl git procps tini \
 && curl -fsSL -o /tmp/klayout.deb \
      "https://www.klayout.org/downloads/Ubuntu-24/klayout_${KLAYOUT_VERSION}-1_amd64.deb" \
 && echo "${KLAYOUT_SHA256}  /tmp/klayout.deb" | sha256sum -c - \
 && apt-get install -y --no-install-recommends /tmp/klayout.deb \
 && rm -rf /tmp/klayout.deb /var/lib/apt/lists/* \
 && klayout -b -v \
 && { userdel -r ubuntu 2>/dev/null || true; } \
 && useradd -m -u 1000 -s /bin/bash undine

COPY --from=pdk --chown=undine:undine /opt/pdk /opt/pdk
COPY --from=build /opt/undine /opt/undine

# what `pixi run` (pixi.toml [activation.env]) sets, so that `docker exec ... undine ...` works as well
ENV CONDA_PREFIX=/opt/undine/.pixi/envs/default \
    PIXI_ENVIRONMENT_NAME=default \
    PATH=/opt/undine/.pixi/envs/default/bin:$PATH \
    SPICE_LIB_DIR=/opt/undine/.pixi/envs/default/share/ngspice \
    UNDINE_TOOLS=/opt/undine/.pixi/envs/default \
    PDK_ROOT=/opt/pdk \
    UNDINE_ROOT=/home/undine/undine-projects \
    PYTHONUNBUFFERED=1

USER undine
WORKDIR /home/undine
# the sample project `demo`: library mylib with an inverter (schematic, symbol, hand-routed layout, LVS run) and its
# transient testbench tb_inv; made here, offline, with the tools of this image
RUN git config --global user.name "Undine" && git config --global user.email "undine@localhost" \
 && bash /opt/undine/docker/make-sample.sh \
 && test ! -e "$UNDINE_ROOT/mcp-token" \
 && ln -s /opt/undine/examples /home/undine/examples
# the project `sky130_ip`: the libraries sky130_ana_ip (28 analog cells: OTAs, comparators, a bandgap, an LDO, DACs,
# oscillators, ...; schematics, DRC / LVS-clean layouts, testbenches and specs) and sky130_dig_ip (34 digital cells:
# an RV32I CPU and a small SoC, APB peripherals, FIFOs, a RAM, ...; RTL with testbenches, 33 of them hardened into
# DRC-clean layouts); Apache-2.0 (LICENSE). A git clone on its branch master, so `git pull` there brings later releases. Run results (runs/) are not in its repository: check_specs and the checks run them again.
# `undine git-setup` registers Undine's merge driver, layout diff and pre-commit hook in the clone's own .git/config
# (a clone has none of it): without it, opening a changeset there is refused (not_set_up). The repository already
# carries the .gitattributes / .gitignore lines git-setup adds, so the working tree stays clean (checked).
RUN git clone -q "${SKY130_IP_REPO}" "$UNDINE_ROOT/sky130_ip" \
 && git -C "$UNDINE_ROOT/sky130_ip" checkout -q -B master "${SKY130_IP_COMMIT}" \
 && test "$(git -C "$UNDINE_ROOT/sky130_ip" rev-parse HEAD)" = "${SKY130_IP_COMMIT}" \
 && undine git-setup sky130_ip \
 && test -n "$(git -C "$UNDINE_ROOT/sky130_ip" config --local --get merge.undine.driver)" \
 && test -z "$(git -C "$UNDINE_ROOT/sky130_ip" status --porcelain)" \
 && git -C "$UNDINE_ROOT/sky130_ip" gc -q --prune=now
# the tutorials' `pixi run ...`: this image has no pixi, and its environment is always active (docker/pixi-shim.sh)
COPY --chmod=755 docker/pixi-shim.sh /usr/local/bin/pixi

EXPOSE 8700
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8700/api/health >/dev/null || exit 1

LABEL org.opencontainers.image.title="Undine EDA" \
      org.opencontainers.image.description="AI-native, web-based EDA for custom IC design, with ngspice, KLayout, Magic, Netgen, Xschem and the sky130A PDK" \
      org.opencontainers.image.source="https://github.com/kadomoto-lab/undine-eda" \
      org.opencontainers.image.url="https://kadomoto-lab.github.io/undine-eda/" \
      org.opencontainers.image.documentation="https://kadomoto-lab.github.io/undine-eda/getting-started/install/" \
      org.opencontainers.image.licenses="Apache-2.0 AND GPL-3.0-or-later" \
      org.opencontainers.image.version="dev"

# 0.0.0.0 inside the container: Docker's port mapping (-p 127.0.0.1:8700:8700) decides who can reach it. --mcp so that
# `undine call` (docker exec, a codespace's terminal) works: /mcp needs the bearer token that the first start writes to
# $UNDINE_ROOT/mcp-token, so each container (or volume) has its own; none is baked into the image (checked above)
ENTRYPOINT ["tini", "--"]
CMD ["undine", "serve", "--host", "0.0.0.0", "--port", "8700", "--mcp"]
