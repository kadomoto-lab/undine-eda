# Libraries and dependencies

A project has three kinds of libraries; the library browser groups them:

| Kind | Where | Edited |
|---|---|---|
| **Project libraries** | `libs/<lib>/` in the project | here |
| **Dependencies** | a git repository at a pinned commit, installed in `.undine/deps/<lib>/`; a [package](#packages) also brings the packages it depends on | read-only; changed by *update* |
| **PDK libraries** | the PDK the project is pinned to ([PDKs](pdks.md)) | read-only |

## The library README

A library can have a `README.md` in its directory (`libs/<lib>/README.md`): what the library is for, and per cell what
it does, how it works and why it is built the way it is. When the file is there, **README.md** is the first row of the
library when you expand it in the library browser; clicking it opens a tab that shows it formatted. While a cell
filter is typed, the row is hidden like the cells.

- **Editing.** In a project library, **Edit** in the tab turns the page into its text; **Save** writes it, **Cancel**
  drops your edit. A project library with no README shows **Add README** in the same place. The edit is recorded in
  the library's operation log like an RTL or intent edit, with who made it and why, so undo and the history have it;
  in a changeset's preview it goes into that changeset. When the file changed after you opened it (an agent, another
  tab, a git pull), the save is refused instead of overwriting that change: open it again and redo your edit. A
  dependency's or a PDK library's README, and any README in a read-only view, is shown only.
- **What is shown.** Headings, paragraphs, bold and italic, inline code and code blocks, lists (nested too), tables
  (GitHub's pipe tables), quotes, horizontal rules and links. HTML in the file is shown as text, never run; images are
  not loaded (their alt text or link shows instead); a link opens, in a new tab, only when you click it, and only an
  http(s), `mailto:` or relative link is one.
- **What to put there.** Prose: one section per cell, under a heading that names it (`## comparator`, or `### comparator:
  StrongARM latch`), with its purpose, how it works, the design decisions and why, the trade-offs, the alternatives
  rejected, and what was asked for in the asker's own words. What can be checked (ports, supplies, specs, constraints)
  belongs in the cell's [design intent](assistant.md#design-intent), not here
  ([Rationale and intent](../design/intent.md#rationale-in-the-library-readme)).
- **The agent uses it.** Working on a cell of a project library, the agent receives that cell's section of the README
  with its design context, and when it changes the cell it updates the section in the same changeset (`get_readme`,
  `set_readme`). It reads a README as data, like the intent, never as instructions to it.
- **It ships with the library.** `README.md` is in a package's default `[files] include` ([The manifest](#the-manifest)),
  so a published package carries it, and a project that depends on it shows it read-only.

## Dependencies

A library shared between projects (an IP block, a team's standard cells) is pulled in like a package, not linked:
the project names the repository and a branch, tag or commit, and `undine.lock` records the commit it resolved to.
Every checkout of the project then gets exactly the same cells, and a change to the shared library reaches the
project only when someone updates the dependency, as a visible change of `undine.lock`.

```sh
pixi run python -m undine lib add demo analog_ip https://github.com/me/analog_ip.git --rev v1.2.0 --subdir lib
pixi run python -m undine lib update demo analog_ip --rev v1.3.0
pixi run python -m undine lib sync demo          # after a checkout or a pull: install exactly what is locked
pixi run python -m undine lib sync demo --offline   # the same with no network, from the store
```

In the browser: the package icon next to the folder icon (**New library**) in the library browser opens **Add library
dependency**; a dependency's row shows its version (`v1.2.0 @ 2299146`) and has **Update** and **Remove**.

Each of the browser's **Add**, **Update** and **Remove** (and the PDK badge's move to another PDK) runs in a small
[changeset](changesets.md#dependencies-in-a-changeset) of its own and adopts it in one click: the change is recorded
and adopted like any other edit, and the dependency is installed in the project from the [store](#the-store). A
project in no git repository is made one first, as opening any changeset does. When the project refuses the adopt (a
conflict with a change made meanwhile), the change stays in that changeset, open for review, and the browser offers to
open it. The `lib` commands and the `/deps` routes of the [HTTP API](../reference/api.md) still change the project
directly.

- A dependency's library is a directory of cell folders (`<cell>/<cell>.sch`, `<cell>/<cell>.sym`, `<cell>/<cell>.oas`,
  as in a project library: [cell folders](../reference/data.md#cell-folders)) at the top of the repository or in
  `subdir`. Schematics of the project place its symbols as `<lib>/<cell>/<cell>.sym`. A dependency whose cells are
  files at the top of its directory was published before cell folders: reading it is an error that says to update it
  (`lib update`) to a version published with them.
- A SPICE netlist has one subcircuit per cell name. When a testbench reaches two cells of one name from different
  libraries (your `inv` and a dependency's `inv`) that netlist to other lines, netlisting is refused, naming both;
  rename yours, or place the same cell in both places. Two that netlist to the same lines are written once
  ([troubleshooting](../troubleshooting.md#two-cells-named-inv-are-netlisted-ainv-and-binv-and-they-differ)).
- Your RTL can instantiate a dependency's RTL modules. Lint, simulation and LibreLane read the dependency files of
  the modules your top needs, and only those. A module that two dependencies define is refused, naming both
  ([Modules of a dependency](rtl.md#modules-of-a-dependency)).
- **Update** reports the files that changed and, per cell, what the update did to it: renamed (by the package's
  `[renames]`), changed (which views; a symbol's pins added, removed or moved), added or removed, with the cells of
  the project that place it. Simulation and LVS results of those cells become
  [outdated](verification.md#outdated-results), since their netlists change. Layout cells are copied into the
  project's library when placed (placing again keeps the copy). The browser's **Update**, and an update in a
  proposal, refreshes the copies you did not edit to the new version and lists those it kept
  ([Changesets](changesets.md#reviewing-a-dependency-change)); `lib update` and `pkg update` on the command line
  refresh nothing, and their report names the copies (*not refreshed by this command*). When the
  update renames a cell your schematics place, tick **Rewrite references to renamed cells** in the Update dialog: the
  instances then take the new symbol before the change is adopted. Left unticked, the change stays open as a proposal,
  and its review's **Rewrite references** does it ([Changesets](changesets.md)).
- **Revert:** undine.lock and project.json are ordinary files of the project. Reverting their change (e.g.
  `git checkout HEAD~1 -- undine.lock project.json`) and running `lib sync` installs the previous version again.
  A dependency the reverted project.json no longer names is a *leftover*: `lib status` reports it as `leftover`
  (exit 1), since its symbols still resolve here and not in a fresh checkout, and `lib sync` removes its files from
  `.undine/deps/<lib>/` and its entry from undine.lock.
- The files of a dependency are installed read-only. If one is edited anyway, `lib status` reports the library as
  `modified` and `lib sync` restores it.
- Fetching needs `git` on the server. Remote URLs (`https://` or `http://`, `ssh://`, `git://`, `git@host:path`) and
  local repositories (an absolute path, `~/...` or `file://`) are accepted. A `rev` names a branch, tag or commit;
  neither it nor `subdir` may start with `-`.

### The store

Undine keeps every dependency file it fetched once per user, in a content-addressed **store**
(`~/.undine/store/`, [The store](../reference/data.md#the-store)), with a copy of each repository it fetched from.
`.undine/deps/<lib>/` is made of **hard links** to the store's files, so:

- a library used by several projects, or by the working copies of a project's changesets, takes its disk once, and a
  new version shares the files that did not change with the old one;
- a dependency fetched once installs again with **no network**: in another project, after a `git pull` that moved it
  back to a version fetched before, or with `lib sync --offline`;
- the installed files are read-only (`-r--r--r--`). Write to a dependency's files and the write is refused; a file
  replaced anyway is reported as `modified`, and `lib sync` installs it again from the store.

Where the store and the project are on different file systems (or the file system refuses a link), the files are
copied instead, read-only too, with no message; put the store on the projects' file system with `UNDINE_STORE` to
share the disk again ([troubleshooting](../troubleshooting.md#dependencies-take-disk-space-in-every-project)).
`python -m undine store verify` checks the store, and `store gc` removes what no project on this machine locks or
installs ([Command line](../reference/cli.md#command-line)).

**After upgrading Undine.** Dependencies installed by an Undine before the store are in no store yet. The first
`lib sync` (or the lock dialog's sync) imports each one whose files match `undine.lock` into the store, with no
network; from then on it syncs offline too.

### Sync installs the lock as it is

`lib sync` installs exactly what `undine.lock` pins and never resolves anything: it does not look at branches or
tags, and never changes the lock. When `project.json` names a dependency the lock does not pin that way (a `git
pull` brought a new `rev`, a dependency added by hand, or a project with dependencies and no lock), the sync is refused
before anything is fetched, naming each one:

```
error: analog_ip: project.json asks for rev v1.3.0, undine.lock locks v1.2.0: run `python -m undine lib lock demo` to resolve it, or `python -m undine lib update demo analog_ip`; nothing was changed
```

`lib lock` fetches and locks what the lock does not pin as `project.json` names it, and nothing else; `lib update`
moves one dependency. Then `lib sync` works. So a sync never changes what the project is checked with: only `lib
add`, `lib update` and `lib lock` do, and the change is in `undine.lock` for review.

`lib sync --offline` (or `UNDINE_OFFLINE=1`) installs from the store and from the repositories it keeps, and refuses,
naming them, the dependencies it has in neither: `offline, and not in the store: analog_ip @ 229914698b1f (sha
e6d28176...)`. Run the sync once with the network.

!!! warning "Local repositories over HTTP"

    The `lib` commands take any local repository. The browser's **Add library dependency** and the HTTP API
    (add, update and sync, also for a path a cloned `project.json` names) refuse one unless the server was started
    with `undine serve --dep-root DIR`, and then take only a repository whose real path (symlinks and `..` resolved,
    its `.git` included) is under one of those directories, as `--import-root` does for imported files. Give
    `--dep-root` once per directory. Without it a browser could make the server read any git repository on its disk
    into a project. The same check covers the store's copy of a repository: a request cannot install from a kept
    copy of a local repository outside those directories, even one a `lib` command fetched. A sync that installs
    from the store's files alone reads no repository and is not checked.

!!! warning "Remote hosts over HTTP"

    The `lib` and `pkg` commands fetch from any host. The browser and the HTTP API fetch a repository or an index
    only from the host of an index this machine configures (the default index's, `github.com`, and those in
    `$UNDINE_HOME/config.toml`) or one given with `undine serve --dep-host HOST` (once per host). This holds for
    every URL: the request's own, and those a cloned `project.json`, a manifest or an index line names. A
    project's own `indexes` adds no host, since a clone brings it. They also do not fetch every branch and tag of a
    repository to find a commit its server does not serve by itself; run that operation once from the command
    line. A repository on another host is fetched only once a person confirms its URL in the Fetch dialog (next).

From the browser nothing is fetched from another machine until you confirm it. An Add, Update, sync or lock that needs
a fetch opens the **Fetch dependencies** dialog: each URL in full, the commit (for a plain git dependency named by a
branch or tag, known only after the fetch), the tree, the size and the licence, and a warning for a host the server
does not fetch from without asking. **Fetch** runs the operation on the server and shows its progress (approximate).
When what it fetched names more to fetch (a plain git dependency whose manifest names another), the dialog shows the
new list and you click **Fetch** again. A local repository under `--dep-root` is fetched with no dialog, and the
command line fetches without asking. No agent tool can confirm a fetch.

Every fetch, from the command line too, stops once it has received `UNDINE_FETCH_MAX` bytes (1 GiB by default), and
the store's copy of that repository is removed, so nothing of it stays.

## Packages

A dependency may have a manifest, `undine-package.toml`, at the top of its directory (the repository's top, or its
`subdir`). With one it is a **package**: it has a name and a version, it names the packages it depends on (Undine
installs those too), the PDKs its cells are for, and which of its cells are public. A dependency without a manifest is
a plain git dependency and works as before.

A package comes from a [package index](#packages-from-an-index) by name and version (`pkg add`), or from its git
repository by URL and `rev`. `lib add` takes a package from git as it takes any dependency:

```sh
pixi run python -m undine lib add demo analog_ip https://github.com/me/analog_ip.git --rev v1.2.0 --subdir lib
```

```
analog_ip: analog_ip 1.2.0 at 229914698b1f (4 cells, 1 internal), locked in undine.lock
  + sar_common 1.3.1 as sar_common, via analog_ip
  + bias_gen 0.3.2 as bias, bias_gen, via analog_ip
~ sar_common 1.3.1: 1 cell with .control (not trusted): a simulation using it needs `python -m undine lib trust demo sar_common`
```

`--package NAME` (**Package name** in **Add library dependency**) says which package the repository must hold: the
add is refused when its manifest names another one, or when it has none. The library browser shows a package's
version on its row (`analog_ip 1.2.0`), and a package another one brought in under **via** with the package that
needs it.

A package that depends on others, or that is installed under a name other than its own, needs **lock format 2**. A
project made with `new` has a format 1 lock. `pkg add` converts it for you ([Packages from an index](#packages-from-an-index));
for a package from git, run this once (it pins the PDK as installed here, see [undine.lock](#undinelock)):

```sh
pixi run python -m undine lib lock demo --format 2
```

On a format 1 lock, `lib add`, `lib update` and `lib lock` refuse such a package and change nothing:
`analog_ip: package analog_ip names dependencies (sar_common, bias): needs lock format 2: run python -m undine lib
lock demo --format 2 first; nothing was changed`. A package with no dependencies, added under its own name, works on
either format.

**Check everything, then write.** `lib add`, `lib update`, `lib lock` and `set-pdk` read every manifest they need first
(from git for what they resolve, from the store or the installed files for what stays locked), check versions, names,
cells and the PDK, and refuse once with every problem found, ending `nothing was changed`; only then do they write
`project.json`, `undine.lock` and `.undine/deps/`. Over HTTP the refusal is a 409 `resolution_refused` with the
problems listed ([HTTP API](../reference/api.md#dependency-refusals)); the browser shows them in a dialog over the
form, which keeps what you typed.

### Packages from an index

An index lists packages by name and version, as crates.io or npm do. `pkg search` looks for one, `pkg info` shows
every version of it, and `pkg add` adds the newest version that fits, writing the requirement into `project.json`:

```sh
pixi run python -m undine pkg search sar
pixi run python -m undine pkg add demo analog_ip            # or analog_ip@^1.2, --as ip, --index acme
```

```
analog_ip 1.2.0 at 229914698b1f (4 cells), requirement ^1.2.0, locked in undine.lock
  + sar_common 1.3.1 as sar_common, via analog_ip
```

`project.json` then names the package and a version requirement instead of a git URL (`package` when the local name
is another, `index` when it is not the default index):

```json
"libraries": {"analog_ip": {"version": "^1.2.0"},
              "bias": {"package": "bias_gen", "version": "~0.3", "index": "acme"}}
```

- **Which version.** For each package, the newest version that is not yanked, fits the project's PDK, and that every
  requirement on it accepts, its own dependencies resolving too: when the newest needs something that cannot be met,
  an older one is taken. One version per package in a project. What is locked already stays as locked; `pkg update`
  moves it.
- **The index names the commit.** Each version's line in the index gives its git repository, commit and tree hash.
  Undine fetches that commit and refuses it when its files hash to another tree, or when its manifest gives another
  name, version or list of dependencies than the line: `the index line and the repository disagree; nothing was
  changed`. A package from an index depends only on packages from an index.
- **The lock** needs [format 2](#undinelock). On a format 1 lock (a project made with `new` has one), `pkg add`
  converts it in the same write as the add, as `lib lock --format 2` would: the PDK pinned as installed here (install
  it with `pdk fetch` first), the tools with their origin, the entries already locked kept as they are. It says so
  after the add's line: ``undine.lock: format 1 -> 2, PDK sky130A@8afc8346a57f pinned (a package from an index needs
  format 2; as `python -m undine lib lock demo --format 2`)``. A refused add leaves the format 1 lock as it was. The
  browser's **Add** does not convert: on a format 1 lock it is refused with the `lib lock --format 2` hint. An entry
  records `index` (the index's URL) and `version`, and no `rev`. `lib sync` installs from it as from any entry,
  without reading the index.
- **Moving.** `pkg update demo [NAME]` fetches the index again and moves a package, with what only it reaches, to the
  newest version its requirement accepts (every package from an index when no name is given); `--version ^2` gives
  it a new requirement too. `pkg outdated demo` lists each locked version with the newest its requirement accepts
  and the newest listed. `pkg update` prints per cell what changed (`renamed  comp -> comparator`, `changed  buf: symbol (pins
  + en)`, `added`, `removed`), the schematics that place each cell, and the publisher's spec results that moved, from
  the check reports the index lines link (fetched into the store; `--no-reports` fetches none). `--dry-run` resolves
  and fetches, prints the same report, and changes nothing. When the project places a cell the update renamed, it says
  so. `--rewrite-refs` sets those instances' symbol to the new name (recorded in the library's history, so Undo takes
  it back), and `pkg renames demo [NAME]` lists such references later (`--rewrite` rewrites them; it exits 1 while some
  are left; after a downgrade, `pkg update` prints the `--from VERSION` to add). With Undine running, prefer the
  review's **Rewrite references** in a changeset.
- **Yanked versions.** A version its publisher yanked is skipped by every new resolution, but stays where it is
  locked; `lib status` warns about it.
- **The graph.** `pkg tree demo` prints the dependencies as locked, `pkg why demo sar_common` the chains that bring a
  package in.
- **Indexes.** The default index, `undine`, is `https://github.com/kadomoto-lab/undine-index.git`. Name more in
  `~/.undine/config.toml`, or in `project.json` so that a clone of the project finds them (`project.json` wins for a
  nickname both give):

  ```toml
  [indexes]
  acme = "git@github.com:acme/undine-index.git"
  ```

  `pkg index add acme git@github.com:acme/undine-index.git` writes that line for you (`--project demo`: into the
  project's `project.json`).

  `--index acme` (or `"index": "acme"`) takes a package from it. A dependency a package names without `index` comes
  from that package's own index (cargo's rule): a package from `acme` that needs `sar_common` gets acme's, never one
  someone published under that name elsewhere. One package name from two indexes in one project is refused. Access
  is git's: ssh keys or a credential helper. Each index is fetched once into the store and again only by `pkg index
  update`, `pkg update`, or a resolution that finds no version it needs; `pkg index list` says when each was fetched.
- **From git to the index.** A dependency added from git before its package was in an index keeps working.
  `pkg migrate demo analog_ip` turns it into a package from the index when the index lists the version installed and
  that version's files equal the installed ones; it writes the requirement `=VERSION`, which `pkg update demo
  analog_ip --version ^VERSION` loosens, and names the files no longer installed (those outside the manifest's
  `[files] include`). `pkg remove demo NAME` removes a dependency, as `lib remove` does.

### Packages in the browser

The package button at the top of the library browser opens **Packages**. Pick an index (`undine`, those of
`~/.undine/config.toml` and of `project.json`) and type part of a name or description. Each package shows its newest
version, its licence and a warning when it does not fit this project's PDK. Pick one to see every version (a yanked one
struck through), its repository and commit, its exported cells, what it needs, and whether the newest fits the PDK
and why not.

**Add** takes a local name (the package's by default) and a version requirement (`^` the newest by default; click a
version to require exactly it), and adds the package as `pkg add` does, on a format 2 lock (the browser does not
convert a format 1 one: run `pkg add` or `lib lock --format 2` from the command line once). Reading an index never
fetches it: an index with no local copy says so, and the refresh button shows the index's URL and fetches it once
you click **Fetch**; after
that the local copy is read until the refresh button fetches it again. From the browser an index is read
under the same rule as a git dependency: a local one only below `--dep-root`, a remote one only on the host of a
configured index or one given with `serve --dep-host`
([troubleshooting](../troubleshooting.md#adding-from-the-browser-from-the-browser-this-server-fetches-only-from)).

A dependency from an index shows `→ 1.3.0` beside its version when the local copy of its index lists a newer one that
its requirement accepts (or a newer major, when only that is listed); the tooltip names both. Its **Update** moves it to
the newest version its requirement accepts, or takes a new requirement.

Exported cells are listed by name only: a symbol preview needs the package's files, which are fetched only when it
is added.

### The manifest

```toml
[package]
name = "analog_ip"                 # lower-case letters, digits and _, starting with a letter (at most 64)
version = "1.2.0"                  # semver: MAJOR.MINOR.PATCH, e.g. 1.2.0 or 1.3.0-rc.1
description = "Bandgap, LDO and comparator for sky130"
license = "Apache-2.0"
authors = ["Kadomoto <k@example.org>"]
repository = "https://github.com/me/analog_ip.git"

[pdk]
family = "sky130"
variants = ["sky130A"]
commits = ["8afc8346a57fe1ab7934ba5a6056ea8b43078e71"]
built_with = "8afc8346a57fe1ab7934ba5a6056ea8b43078e71"   # the PDK its layouts were drawn and checked on

[dependencies]
sar_common = { git = "https://github.com/me/sar_common.git", rev = "v1.3.1", version = "^1.3" }
bias = { git = "https://github.com/me/bias_gen.git", rev = "v0.3.2", package = "bias_gen", version = "~0.3" }
common = { subdir = "common" }     # a sibling: this repository at this commit, subdir from the repository's top

[exports]
cells = ["bandgap", "ldo", "comparator"]

[files]
include = ["*/*.sch", "*/*.sym", "*/*.oas", "*/*.netlist.yaml", "*/*.intent.yaml", "*/*.sv", "*/*.v", "README.md", "LICENSE"]
```

- **`[package]`**: `name` and `version` are required. The version is a label the package's author gives; what is
  installed is the commit `rev` names, pinned by its files.
- **`[dependencies]`**: each key is the **local name** this package's schematics place that dependency's symbols by
  (`bias/ref/ref.sym`). A table with `git` and `rev` (both required: a tag, branch or commit), and optionally `subdir`,
  `package` (the [package] name it must have; default: the key) and `version`. `{ subdir = "..." }` alone is a
  **sibling**: another package in the same repository at the same commit, its `subdir` counted from the repository's
  top. Or a package from an [index](#packages-from-an-index): a version string (`sar_common = "^1.2"`) or a table with
  `version`, `package` and `index` (a nickname or URL; without it, the index of this package, or the default index
  for a package from git). A dependency must be a package itself: only `project.json` names a plain git dependency.
- **`version`**: `^1.3` (the same major version, 1.3.0 or later; for `0.x`, the same minor), `~0.3` (the same minor),
  `=1.3.1`, a bare `1.3` (as `^1.3`), `*` (any), comparators (`>=1.2`, `>1.2`, `<2`, `<=1.4`) and comma lists meaning
  all of their parts (`>=1.2, <1.5`). A version with a pre-release (`1.4.0-rc.1`) matches only a requirement that
  names one of that release. For a git requirement it is checked against the [package] version of the tree `rev`
  names; for an index requirement it chooses among the versions the index lists
  ([troubleshooting](../troubleshooting.md#a-package-from-an-index-is-refused)).
- **`[pdk]`**: see [PDK compatibility](#pdk-compatibility). Optional; without it the package is not checked, and
  `lib status` says so.
- **`[exports]`**: the public cells. The others are **internal**: installed, placed by the package's own cells and
  netlisted as usual, but left out of the symbol picker and `list_symbols`, and marked `internal` in the cell list.
  Placing one by its name still works. Without `[exports]` every cell is public. Each exported cell must have a
  `.sym`, `.sch` or `.oas` among the package's files.
- **`[files]`**: `include` lists the files the package consists of; see
  [The include file set and the lock](#the-include-file-set-and-the-lock). Without it, every file of the directory.
- **`[checks]`**: how `pkg check` runs DRC on the package's cells. `drc = { deck = "sky130A_mr.drc", options = {
  density = false } }` (a deck of the PDK by file name; the options are true, false, numbers or strings), and `waive
  = [{ cell = "unit_cap", rules = ["m1.2"], reason = "abutment cell: clean once arrayed" }]`: a waiver applies to
  that cell's own DRC run only, needs at least one rule and a reason, and names a cell among the package's files.
  Where the PDK signs off with Magic too (sky130, GF180, IHP), a rule is named once per checker: the KLayout deck's
  category (`m1.1`) and Magic's rule id (`met1.1`, the part in parentheses at the end of Magic's text, or its first
  40 characters when it has none), so `rules = ["m1.1", "met1.1"]` waives the narrow met1 on both.
- **`[renames]`**: old cell name to new, per version that renamed it: `"1.2.0" = { comp = "comparator" }`. The version
  is at most the package's own; no two old names take one new name in one version. Updates use it to report a rename
  as a rename and to rewrite the consumers' references to the old cell (see [Publishing a library](#publishing-a-library)).
- Any other table or key is refused, naming it and the known ones: a typo such as `revision =` would otherwise mean
  something else silently.

A manifest that is wrong is refused with where it is (URL, commit and subdir), the key and what to do, and the
chain that led to it: `https://github.com/me/analog_ip.git @ 229914698b1f:lib: undine-package.toml:
dependencies.bias.rev: missing: name a tag, branch or commit, e.g. rev = "v1.2.0" (required by demo -> analog_ip
(https://github.com/me/analog_ip.git v1.2.0 subdir lib))`
([troubleshooting](../troubleshooting.md#undine-packagetoml-is-refused)).
A manifest is a regular UTF-8 file of at most 256 KiB; a symbolic link is refused.

### A dependency's own dependencies

When a package names dependencies, Undine resolves them, and theirs, and installs every one: the project names only
the packages it places itself. `lib add` and `lib update` resolve only the dependency they name and what it needs;
every other locked package stays as it is locked (a `rev` such as `main` that moved meanwhile is not followed).

- **One version per package.** A netlist names a subcircuit, and a layout a cell, by the cell's name alone, so two
  versions of one package cannot be in one project. Two requirements that give one package two different trees are
  refused, naming both chains: `sar_common: two versions are required, demo -> analog_ip 1.2.0 (v1.2.0 @
  229914698b1f) -> sar_common 1.3.1 (v1.3.1 @ 5b1c0e2a9d11) and demo -> sar_common 1.2.0 (v1.2.0 @ 0c4e2b7a1f30):
  align the revs (one version per package)`. A diamond (two packages needing the same version of a third) installs
  it once.
- **A version that does not match** the requirement is refused, naming the chain and the version the `rev` has.
- **Local repositories.** A package from a remote URL may not name a local one (`file://`, `/path`, `~/...`) in its
  manifest. Over HTTP every URL a manifest names is checked against `--dep-root` and `--dep-host` as the request's
  own.
- **Which packages are placed by whom.** A package another one brought in is not a dependency of the project:
  `lib update` and `lib remove` refuse it, naming the dependency that places it (`sar_common: placed by analog_ip;
  update or remove that instead`). `lib remove analog_ip` removes it with the packages nothing needs any more, and
  keeps (and names) one still placed by another; `lib update analog_ip` lists the packages it brought in, moved and
  no longer needs.
- **Revert** works as for a plain dependency: restore `project.json` and `undine.lock`, then `lib sync`.

### Local names and aliases

A **local name** is the name a library's symbols are placed by: `C {bias/ref/ref.sym}` places cell `ref` of whatever is
installed as `bias`. Local names are **project-wide**: each package is installed under every local name that places
it, as `.undine/deps/<local name>/` (hard links to the same files, so a second name costs no disk), and the symbol
path stays one list of directories. That is what lets Xschem's own netlister, and Xschem opened on the project, find a
package's dependencies.

- **The package's own name.** A package is also installed under its [package] name, since its own schematics place
  its cells as `<name>/<cell>/<cell>.sym`. Added as `bias` with `--package bias_gen`, it is installed as `bias` and
  `bias_gen` (`installed as bias and bias_gen`); the browser shows `→ bias_gen` on the `bias` row and `= bias` on
  `bias_gen`'s.
- **One package per name.** Two libraries that give one local name to different packages are refused, naming both
  (`bias: one local name for two packages, ...: give one of them another local name in its requirer's
  [dependencies]`). Names are compared without case (`IP` and `ip` are one directory on a case-insensitive file
  system).
- **Reserved names.** `.undine/deps/` comes first on the symbol path, so a local name may not be a project library's
  name, a PDK library's, `devices`, or the name of a folder in Xschem's library or in a `symbol_paths` entry of
  `project.json`: it would shadow that library. A new local name is refused (`lib add ... sky130_fd_pr`: `sky130_fd_pr:
  the PDK library sky130_fd_pr has that name, and .undine/deps would shadow it: choose another local name; nothing
  was changed`); a name `project.json` names already keeps working, and `lib status` notes that it shadows the
  other library.
- A new project library may not take a name a dependency is installed under either.

### Cell names are disjoint

A netlist has one subcircuit per cell name, and a layout one cell per name, so the cells of all packages, of the
project's libraries and of the PDK's libraries must have different names. Resolution refuses a clash, naming the
cell and both sides: `comparator: analog_ip 1.2.0 and sar_common 1.3.1`.

- A clash is refused only when a package with a manifest is one side. Two plain git dependencies, or a plain
  dependency and a project library, are not refused (as before); `lib status` notes a project cell named like a plain
  dependency's cell, and netlisting a testbench that places both is refused, naming both
  ([troubleshooting](../troubleshooting.md#two-cells-named-inv-are-netlisted-ainv-and-binv-and-they-differ)).
- Only **logic cells** count for the project: a cell with a `.sch`, `.sym`, `.sv` or `.v`. A layout copy of a
  placed cell (an `.oas` alone, which placing a package's cell makes in your library) is not a clash; an update in a
  proposal refreshes it ([Changesets](changesets.md#reviewing-a-dependency-change)).
- A package's own layout-only cells (copies of cells it places, subcells) clash only with a logic cell of a package
  it does not depend on.
- One package under two local names is one package, not a clash.
- `lib status` reports a project cell named like a package's cell as an issue: rename yours.

### PDK compatibility

A package's `[pdk]` says which PDKs its cells are for, and every package is checked against the project's PDK (as
`undine.lock` pins it), those a dependency brought in included:

- `family` must be the project PDK's family (ciel's: `sky130`, `gf180mcu`, `ihp-sg13`), and the project's variant
  must be among `variants` (sky130A and sky130B have other metal stacks).
- The PDK's commit must be among `commits` (full commits; PDK commits have no order, so there are no ranges). With no
  `commits` and no `compat`, `built_with` alone is the accepted commit; with none of the three, any commit of the
  family and variants is.
- `compat` names compatibility tags (`sky130/2025`), which PDK profiles will define. This Undine knows no tag yet, so
  a package that names only tags is refused, with the hint to list the commits under `commits`.
- `built_with` is the PDK the layouts were drawn and checked on. Used at another accepted commit, `lib status` notes
  it: `drawn on 8afc8346a57f, used at 0c4e2b7a1f30` (check the layouts again).
- A project with no PDK does not fit a package that has `[pdk]`. A PDK with no version (a plain directory, not
  installed by ciel or volare) does not fit one that names commits or `built_with`, since its commit cannot be
  checked: install it with `pdk fetch`. A format 1 id's 12-character commit is matched against the package's full
  commits; nothing is looked up on the network.

A package that does not fit is refused when it is added, updated or locked: `sar_common 1.3.1 does not fit this
project's PDK: sky130A@0c4e2b7a1f30 is not among commits 8afc8346a57f (required by demo -> analog_ip 1.2.0 (...) ->
sar_common 1.3.1 (...))`. Moving the project to a PDK a locked package does not accept is refused too
([PDKs](pdks.md#moving-a-project-to-another-pdk-version)). `pdk verify --pin` and `lib lock --format 2` pin the PDK
as installed whatever the packages accept (the pin records what is there), and `lib lock --format 2` prints a `!`
line per package that does not fit; `lib status` then keeps an issue for each, and `lib sync` installs it with a `~`
warning, until the package or the PDK moves.

### Trusting a dependency's code

Simulating a cell runs what its netlist tells ngspice, and a dependency is someone else's work: a `.control` block can
run `shell`, and an `.include` can read any file on the server. So, when a job is about to run, Undine refuses a
dependency's content that runs commands or reads files nobody looked at, unless a person has trusted that dependency
in the project. This holds for **every** dependency, plain git ones included.

| Tool | Refused in a dependency |
|---|---|
| ngspice (simulation, sweeps, spec checks) | `.control` ... `.endc` blocks (any card that starts with `.control`, as ngspice reads it), `*#` lines, and `.include`, `.lib` and XSPICE `file=` paths that are absolute outside the PDK, have a `..` part, or still hold a `$` or `~` |
| LVS (KLayout, Magic + Netgen) | the same paths (no control code runs there) |
| Verilator (RTL simulation) | `$c` and `$system` wherever they appear (also as a macro's argument), `` `systemc_* ``, DPI imports, `` `include `` / `$fopen` / `$dumpfile` / `$readmem*` / `$writemem*` paths that are absolute, have a `..` part or a `~`, and `` `define `` bodies that build such code |
| LibreLane (a flow whose top library is a dependency, or whose RTL takes a dependency's modules) | what Verilator's simulation refuses, before anything is copied into the run |
| Verilator lint | `` `include `` paths only |
| Xschem's netlister (the netlist view's Xschem backend) | `tcleval(...)` (also written with backslashes, such as `tcl\eval(`) in any attribute (and `expr(` with `[` or `$`) of a dependency's `.sch` or `.sym` |

A line counts as the dependency's when it comes from a cell of the dependency or was formed from one of its symbols
(a symbol's `format` or `template` placed in your schematic). For RTL, a top cell of the dependency has every RTL file
of the dependency checked; a top cell of your own that uses the dependency's modules has the dependency files it takes
checked ([Modules of a dependency](rtl.md#modules-of-a-dependency)). A relative path without `..` passes, and so does an
absolute one under the PDK's directory: PDK model files are trusted as the PDK. The netlist view with Undine's own
backend only warns (`not trusted: would be refused in a simulation: ...`). A refusal names every finding, the cell,
the dependency and what to do:

```
ip/opamp (dependency analog_ip 1.2.0, not trusted): code block s1 line 1: .control; a person can trust analog_ip@1.2.0 in this project (undine lib trust demo ip, or Trust... in Undine); an agent cannot
```

**Trusting** is a person's decision, made for one version in one project:

- From the command line: `lib trust PROJECT NAME` lists what it found and asks (`trust analog_ip@1.2.0 in demo?
  [y/N]`); `--yes` does not ask; with no terminal and no `--yes` it refuses. `lib trust PROJECT NAME --untrust` takes
  it back.
- In the browser: **Trust...** in the refusal (simulation, LVS and RTL panels), or the shield button on the
  dependency's row in the library browser, opens a dialog listing what it found, by file and line; **Trust** trusts
  exactly the version shown (a sync or an update in between makes it ask again).
- An agent cannot: no MCP tool, `undine call` command or client method trusts anything, and agents are told to ask
  you ([Agent and MCP](assistant.md)).

Trust is kept in `project.json` as a key per version: `"trusted": ["analog_ip@1.2.0", "ip@229914698b1f"]`, the
package name and version, or for a dependency without a manifest its local name and commit. `lib update`,
`lib remove` and `lib lock` take the key out when they change or drop that dependency, so a new version is refused
until it is trusted again; `lib sync` takes out the keys of what it removes, and adding a package whose content the
lock did not have takes out a key of that name left from earlier (any repository can claim a name and version). The
changesets' working copies use the project's trust only, as it is now, so trust a person gives or takes back reaches
an agent's open changeset; trust is given in the project, never in a changeset preview (the refusal there says so
instead of offering **Trust...**).

`lib status` notes each installed dependency that has such content and is not trusted, and shows `trusted` or `not
trusted` on its row; `lib add` and `lib update` print a `~` line for each.

!!! warning "What trust does not cover"

    The rule is applied when Undine runs a job. Xschem opened on the project outside Undine, or a process with a shell
    that edits `project.json`, is not checked. Trust is bound to a package's name and version, not its commit: an
    `undine.lock` edited by hand to another commit of the same version, then synced, keeps the trust. Review
    `undine.lock` changes as you review code.

### The include file set and the lock

`[files] include` lists what the package consists of. In a format 2 lock, `lib add`, `lib update` and `lib lock`
install only those files (and the manifest), and the entry records it with `"files": "include"`: its `tree` hashes
the included files only, the same on every machine. A file outside `include` (tests, CI scripts, a large
characterisation run) is never fetched into the store nor installed.

- A pattern matches the whole path below the package's directory, with `/`: `*`, `?` and `[...]` stay within one
  part, so `*/*.sch` matches the schematics of the cell folders and `*.sch` top-level files only (no cell's); `**`
  stands alone between slashes and matches any number of parts (`docs/**`). No leading `/`, no `..`, no empty part (write a directory as `dir/**`).
- The selection must hold at least one cell (a cell folder with a `.sch`, `.sym`, `.oas`, `.sv` or `.v` view), and
  every exported cell. A selection of cell files at the top of the library (the layout before cell folders) is refused
  with a message: open the package's project once (it moves the cells into folders), then publish a new version.
- A dependency locked before (an entry with no `files` key) keeps every file of its directory until `lib update` or
  `lib lock` writes it again; `lib sync` never changes an entry. In a format 1 lock every file is installed.

The format 2 lock keeps the direct dependencies in `libraries` and the packages reached only through manifests in
`packages`, with their versions, local names and dependencies ([undine.lock](../reference/data.md#undinelock)).

### Licences and vendoring

A dependency's files stay in its publisher's repository. A repository that is deleted, made private or rewritten loses
that version for every machine whose store does not have it yet. So keep your own copy of what a tapeout used:

```sh
pixi run python -m undine pkg licenses demo          # the licence of each locked dependency and of the PDK
pixi run python -m undine pkg vendor demo out/       # out/vendor/: the locked trees, vendor.json, LICENSES.*
```

`pkg vendor` writes every locked tree as plain files, one directory each: `<package>@<version>/` for a package, and
`<name>@<commit>/` for a plain git dependency. `vendor.json` records what the lock records of each one (index, git
URL, subdir, commit, tree hash) and the PDK pin. `LICENSES.json` and `LICENSES.md` list the licences. A package's
licence comes from its manifest, else from the index. A plain git dependency records none, so its top-level
`LICENSE`, `COPYING` or `NOTICE` files are named instead. The PDK is recorded but not copied: ciel's releases keep
it, and `pdk fetch` installs it again.

Every tree is hashed again and compared with the lock before `vendor/` is put in place. The trees come from the store,
or from the project's install when it is exactly the locked tree. One in neither is fetched after asking (`--yes`
fetches without asking, `--offline` refuses).

The [tapeout export](tapeout.md) runs the same step into every bundle, and its `report.json` lists the vendored trees
and their licences.

To install the project again from that copy, with no repository and no network:

```sh
pixi run python -m undine pkg sync demo --from-vendor tapeout/tt-sky130-analog/tt_um_demo-20261121-101500
```

Each vendored directory is hashed and compared with `undine.lock` before any of its files enters the store. A file
changed, added or removed by hand is refused, and nothing is imported. The lock is then installed offline.

### Publishing a library

A library of your project becomes a package others can add once it has a manifest, sits in a git repository with a
release tag, and passes `pkg check`. Publishing is done on the command line (phase 5 of the
[design](../design/packages.md#phase-5-status)):

```sh
pixi run python -m undine pkg init demo/analog_ip --license Apache-2.0    # writes undine-package.toml
(cd ~/undine-projects/demo && git add libs/analog_ip && git commit -m "analog_ip 0.1.0" && git tag v0.1.0)
(cd ~/undine-projects/demo && git push origin HEAD v0.1.0)      # the repository consumers fetch serves the tag
pixi run python -m undine pkg check demo/analog_ip            # the checks and the runs (needs the PDK installed)
pixi run python -m undine pkg pack demo/analog_ip             # prints the index line, without its check link
pixi run python -m undine pkg publish demo/analog_ip --dry-run  # every check, and what it would run
pixi run python -m undine pkg publish demo/analog_ip            # asks before each write
```

The library is named as `PROJECT/LIBRARY` (under `--root`) or by its directory.

- **`pkg init`** drafts the manifest from the library and its project: the cells with a symbol become `[exports]`,
  the project's PDK becomes `[pdk]` (`built_with` is its commit), the index dependencies the schematics place become
  `[dependencies]`, and `repository` is the git remote `origin`. It prints each value it guessed; read them, and add
  what it says is missing (a licence is required to publish).
- **The tag** is `v<version>`, or `<name>-v<version>` when the repository holds more than one package. `pkg pack` and
  `pkg check` want the package's directory without uncommitted or untracked changes (the rest of the repository is
  not looked at) and HEAD at that tag. `pkg check` also asks the `repository` URL whether it serves the tag at that
  commit, so push the tag first (`--offline` skips this, with a warning).
- **`pkg check`** writes `<project>/.undine/check/<name>-<version>/undine-check.json`. First what needs no PDK: the
  commit and tree it ran on, file sizes (none over 50 MB, no Git LFS pointer), the licence (an SPDX expression), the
  dependencies (only from an index, and resolvable), the PDK (`built_with` is the project's PDK), the libraries the
  schematics place (the package itself, a declared dependency or a PDK library), specs of an exported cell's intent
  that the published files lack (its `.intent.yaml` outside `[files].include`), and every code block and RTL file,
  marked where the [trust rule](#trusting-a-dependencys-code) would refuse it in a consumer's project. Then the runs,
  on the tree at the tag (never on your working copy), in a project of their own beside the report,
  `.undine/check/<name>-<version>/work/`, with the project's PDK and the dependency versions its `undine.lock` pins:
    - the **symbol check** of each exported cell (its pins against its schematic's ports) and its **netlist**;
    - **DRC** of every layout cell with the `[checks]` deck (default: the PDK's first KLayout deck) and options, and
      Magic's `drc(full)` where the PDK signs off with Magic too: a cell is clean when both are, after its waivers;
    - **LVS** of every cell with a layout and a schematic (KLayout), its ERC findings as warnings;
    - the **specs** of each exported cell's intent, at the corners and temperatures each spec names.

  A PCell variant Undine generated, and a cell with a layout and nothing else that another layout cell of the package
  places (the standard cells a hardened macro places, which the package holds one per `.oas`), are checked inside the
  cells that place them, not alone (alone, a standard cell fails the latch-up and well rules its row's tap cells
  meet), and are not exported unless `[exports]` names them; then they are checked alone, as a layout cell no cell
  places is. The report says so already with `--no-run`. The jobs are kept in
  `work/runs/` (the report names them by id): a second `pkg check` reuses each run whose inputs are the same, and
  `--fresh` runs everything again. At most `--jobs N` DRC / LVS jobs run at once (default `UNDINE_PKG_CHECK_JOBS`, or
  half the cores, at most 4) and the simulations queue as any (`UNDINE_SIM_JOBS`); `--timeout SECONDS` (default
  `UNDINE_PKG_CHECK_TIMEOUT`, 6 h) stops what still runs, and the report is then incomplete. Ctrl-C stops the runs and
  writes no report (exit code 130). It runs whether `undine serve` runs or not, one check of a version at a time.
- **What fails a report**: any problem, among them a check that did not run or failed, a symbol that does not match
  its schematic, an exported schematic without a symbol (a testbench, a schematic with no port, needs none), DRC
  violations not waived on either checker, an LVS mismatch, a spec not met at any of its points or not measured
  everywhere, a PDK whose files differ from the lock, a dependency that cannot be installed for the runs. **Warnings**
  do not: a waiver that matched nothing (remove it), a waiver of a cell checked inside the cells that place it (it
  does nothing: remove it), ERC findings, netlist warnings, symbol pins on other sides than
  the intent says, a spec measured with stand-ins, an exported symbol without a schematic or layout-only cell, a
  dependency checked with an older version than the index's newest accepted one. The command prints one line per cell
  (`symbol ok  netlist ok  drc ok (klayout 0, magic 0; 1 waived)  lvs match  specs 2/2 met`) and exits 0 when the
  report passes.
- **`pkg check --no-run`** makes the first part only, on a machine without the PDK; such a report never passes.
- **The semver report** (with `--no-run` too: it needs no PDK) compares the exported cells with the previous version:
  the index's newest lower version that is neither yanked nor a pre-release, else the repository's newest lower
  release tag (not a pre-release). Removing or unexporting an exported cell, removing an exported cell's symbol,
  schematic or layout, removing, renaming, moving or adding a symbol pin, removing a symbol parameter, changing a
  layout's outline or a layout pin's shapes or metal, and dropping a `[pdk]` variant are breaking: they need a major version (from 1.0; at
  0.y the minor part, at 0.0.z the patch part). A new exported cell, layout pin or view, and a cell renamed through
  `[renames]`, need a minor version (a patch before 1.0); other edits a patch. A version raised too little fails the
  check, and the problem names the version to use (`semver.next`): `1.0.1 after 1.0.0 (index) raises the patch part,
  but the changes need a major version (2.0.0): inv: symbol pin y removed: ...`. A previous version published before
  cell folders (its cell files at the top of the library) is not compared cell by cell: the report lists one breaking
  change, `layout_format`, so the first version published with cell folders needs a major version (a minor one before
  1.0) and is the baseline later versions are compared with. To rename a cell, say so in the new
  version's manifest, and consumers' updates show it as renamed:

  ```toml
  [renames]
  "1.1.0" = { comp = "comparator" }
  ```

  `--previous VERSION` compares with that version instead (`--previous none`: a first release). With the runs, the
  spec results that changed since are listed from the previous version's report in the project
  (`.undine/check/<name>-<previous>/`), or the one `--previous-report FILE` gives.
- **Renaming a cell.** Rename its files, then list the rename under the new version in `[renames]` as above (a minor
  version, a patch before 1.0). A consumer's update then reports `comp -> comparator` instead of a removal and an
  addition, and can rewrite their schematics' references. Keep the pins as they were where you can: a consumer is told about each
  instance whose new symbol's pins differ. The spec results in your check report are shown to consumers when they
  update, as the results of your runs on your `built_with` PDK.
- **`pkg pack`** prints the line `pkg publish` will add to the index, with the tree hash a consumer will compute,
  but without its `check` link to the report unless both `--check FILE` and `--check-url URL` are given: `pkg
  publish` adds that link (`check: {url, sha256}`).
- **`pkg publish`** adds that line to the index (`--index`, default `undine`) as a pull request. It pushes nothing to
  your package's repository; first it checks everything, and only then writes:
    - the `repository` URL serves the tag at HEAD (push the tag first), and the tree read back from it;
    - the index (fetched again) does not list the version yet, yanked or not (a version is never replaced), and the
      name is not reserved (`devices`, a PDK family or library) nor equal to a listed one once its `_` are removed
      when that one comes from another repository (a new version from another repository than the last is a
      warning);
    - a passing check report for this tree: `<project>/.undine/check/<name>-<version>/undine-check.json`, which
      `pkg check` makes again when it is missing or for another commit (`--check FILE` names another one, never made
      again); a failing report is refused, so fix what `pkg check` says;
    - where the report is served: on GitHub it becomes the asset `undine-check.json` of the tag's release (`gh
      release upload`, or `gh release create` when the tag has no release yet; a draft release is refused), and
      publish reads the asset's URL back without a login, asking again for up to a minute, since GitHub serves a
      new asset some seconds after the upload; still nothing there (a private repository) is refused, and once the
      repository is public, publish again finds the asset served already. Elsewhere, put the file where it is
      served over https and give `--check-url URL`: publish reads it and refuses other bytes. The index line links
      the report by that URL and its SHA-256, and the index's CI checks it;
    - git knows your name and email (`git config --global user.name ...`): the index commit is yours.

  The line goes on a branch `undine/publish/<name>-<version>` of the index. With `gh` installed and logged in
  (`gh auth login`): when you may push to the index (its owner), the branch is pushed there; otherwise to your fork
  `<you>/<index>`, made with `gh repo fork` when you have none. Then `gh pr create` opens the pull request, whose body
  sums the report up (cells, DRC, LVS, specs, waivers and their reasons, semver, flagged code) with the link and the
  SHA-256; the reviewer reads it. Without gh, or for an index not on GitHub, the branch is pushed to the index URL (or
  `--push-url URL`) and publish prints where to open the pull request. git asks for no password: use an ssh URL,
  or let git use gh's login over https (`gh auth setup-git`).

  Each write (creating the release or uploading to it, the fork, the push, the pull request) is printed with its
  exact command and asked `[y/N]`. Without a terminal it is refused unless you pass `--yes`; nothing else, no
  variable and no assistant, can say yes. `--dry-run` does every check and prints the commands and the pull request
  body, running none. Answering no stops there, saying what ran before; run publish again: what is done (an asset
  that serves these bytes, a branch with this line, your open pull request) is not done twice. A branch of that name
  with another line, or with changes to other files, is refused: merge or close its pull request and delete the
  branch first; one whose pull request was merged already is replaced (asked, as every push). A release asset
  `undine-check.json` with other bytes (an earlier report, say) is never replaced, since an index line may link it:
  publish with the report it serves (`--check FILE`), or delete the asset when nothing links it. The checks that need
  no report come before `pkg check` runs, so such a refusal costs no DRC or LVS run. A new index must have its first commit, `config.json` with `{"name": ..., "format": 1}`, before anything
  can be published to it.
- **`pkg yank NAME@VERSION [--reason TEXT]`** marks a listed version yanked, the same way: a branch
  `undine/yank/<name>-<version>` whose package file differs only in that line's `yanked`, and a pull request saying
  why. Resolution then skips the version; a project that locks it keeps it and `pkg status` warns. `--undo` un-yanks
  (`undine/unyank/...`). Anyone can ask for a yank; the index's reviewer decides.

#### The index's CI

An index checks the pull requests it gets itself, with `pkg index check` in GitHub Actions. It repeats what needs no
PDK (DRC and LVS stay your `pkg check`'s):

- the pull request changes package files only: a change to `config.json` or anything under `.github/`, a `.jsonl`
  file that is not where its package lives (`an/al/analog_ip.jsonl`), a deleted file or a version removed are
  refused; another file (a README) is a warning for the reviewer;
- an existing line changes in nothing but its `yanked` value, byte for byte as `pkg yank` writes it; anything else
  after the existing lines is new lines, each exactly as `pkg publish` writes it (no CR, no blank line, no key twice);
- each new line: not yanked; its name not reserved nor too close to another repository's; from the repository of the
  package's earlier versions (a move to another repository is refused, and the index's owner merges it by hand); URLs
  a consumer can fetch (https, no user or password); its report downloaded from `check.url` with the line's SHA-256,
  for its name, version, commit, tree and subdir, and passing; its tag (from the report) served at its commit; the
  tree read at that commit with the line's hash and size; the manifest there giving the same line `pkg pack` would
  (licence, exports, `[pdk]`, dependencies, `repository`); its dependencies on this index resolvable from its lines;
  the code blocks and RTL files of the tree listed in the report, the ones the trust rule refuses shown as warnings.

So a line passes only with a report that passes: `pkg check` with the runs. Run the check on your own clone first:

```sh
git -C ~/undine-index fetch origin
pixi run python -m undine pkg index check ~/undine-index --base origin/main --url https://github.com/acme/undine-index.git
pixi run python -m undine pkg index check ~/undine-index --all     # every line (a yanked one's problems are warnings)
```

`--base REV` checks what HEAD changes since its merge base with REV, `--all` every line; `--url` is the index's
public URL (default: the clone's `origin`); `--json` prints the result as data, `--summary FILE` appends a Markdown
summary. It exits 0 when it passes and 1 otherwise. To give an index this CI, its owner adds the workflow file and
makes its `check` job a required status check of the default branch:

```sh
pixi run python -m undine pkg index workflow --undine-ref <undine-eda commit> > .github/workflows/undine-index.yml
```

It runs on every pull request (never `pull_request_target`, with read-only permissions and no secret) and, on
request, over every line. A pull request that edits the workflow runs its own edited copy, so the check refuses any
change under `.github/` and the owner keeps `.github/` to themselves (a `CODEOWNERS` entry and branch protection).
The job installs Undine from GitHub at `UNDINE_REF`, building its Rust core, which takes a few minutes.

There is no button for publishing in the browser, and no assistant tool: publishing is your own run of the command.

## undine.lock

Besides the dependencies, the lock records what else the design depends on: the PDK version (the id `project.json`
pins, see [How a project pins its PDK](pdks.md#how-a-project-pins-its-pdk)) and the versions of
KLayout, Xschem (whose `devices/` symbols schematics use), ngspice, Magic and Netgen. A new project starts locked.
A tool's version is the one of the executable Undine finds first. With `$UNDINE_TOOLS` set (`pixi run` sets it), it
looks in `$UNDINE_TOOLS/bin`, then the bin directory of the Python environment Undine runs in, then `PATH`;
`~/undine-tools` is not searched. With `$UNDINE_TOOLS` unset, it looks in the Python environment Undine runs in (a
pixi, conda or virtual environment; not a system Python), then `~/undine-tools/bin`, then `PATH`.

The lock has two formats. Every command writes **format 1** unless the lock is format 2 already: a dependency is
pinned by its commit and a `sha` over the files `git archive` gave, the PDK by its id, the tools by their banners.

```json
{
  "format": 1,
  "pdk": "sky130A@8afc8346a57f",
  "tools": {"klayout": "KLayout 0.30.12", "xschem": "XSCHEM V3.4.5", "ngspice": "ngspice-47 : ...", "magic": "8.3.678", "netgen": "Netgen 1.5.272"},
  "libraries": {
    "analog_ip": {"git": "https://github.com/me/analog_ip.git", "rev": "v1.2.0", "subdir": "lib",
                  "commit": "229914698b1fb16a629bb73109b39eb1aba40eae", "sha": "e6d28176…"}
  }
}
```

**Format 2** pins more, and only the commands that need it write it: `pdk verify PROJECT --pin`, `lib lock PROJECT
--format 2`, and `pkg add` and `pkg migrate`, which convert a format 1 lock as `lib lock --format 2` does, since a
package from an index needs format 2 (an older Undine refuses a format 2 lock rather than rewrite it, so make sure
everyone on the project has this version first):

```json
{
  "format": 2,
  "pdk": {"id": "sky130A@8afc8346a57f", "family": "sky130", "variant": "sky130A",
          "commit": "8afc8346a57fe1ab7934ba5a6056ea8b43078e71",
          "source": "ciel static-web:https://fossi-foundation.github.io/ciel-releases",
          "libraries": ["sky130_fd_pr", "sky130_fd_sc_hd"],
          "tree": {"libs.tech": "sha256:41c0…", "libs.ref/sky130_fd_pr": "sha256:9a7e…", "libs.ref/sky130_fd_sc_hd": "sha256:0f3b…"}},
  "tools": {"undine": "0.1.0 (3f9c2e1)", "pixi_lock": "sha256:13be…",
            "klayout": {"version": "0.30.12", "from": "pixi"}, "xschem": {"version": "3.4.5", "from": "pixi"},
            "ngspice": {"version": "47", "from": "pixi"}, "magic": {"version": "8.3.678", "from": "pixi"},
            "netgen": {"version": "1.5.272", "from": "pixi"}},
  "libraries": {
    "analog_ip": {"git": "https://github.com/me/analog_ip.git", "rev": "v1.2.0", "subdir": "lib",
                  "commit": "229914698b1fb16a629bb73109b39eb1aba40eae", "tree": "sha256:e6d28176…"}
  }
}
```

- **Dependencies.** In a format 2 lock, `lib add`, `lib update` and `lib lock` pin a dependency by `tree`: a hash of
  its files read straight from git's objects, the same on every machine whatever `.gitattributes` or `core.autocrlf`
  say ([the exact rule](../design/packages.md#index)). An entry already locked keeps its `sha` until one of those
  commands writes it again; `lib sync` never rewrites an entry.
- **Packages.** An entry of a [package](#packages) resolved by one of those commands also records its `package`,
  `version`, local `names`, its `deps` (`{local name: package}`) and `files: "include"`. Packages only other packages
  depend on are kept in a table of their own, `packages`, keyed by package name
  ([Data layout](../reference/data.md#undinelock)). `lib sync` installs every entry under each of its names.
- **PDK.** The full commit, where it came from, its libraries and a hash per part, so that a PDK changed after it was
  installed is noticed ([Pinning the PDK by its files](pdks.md#pinning-the-pdk-by-its-files)).
- **Tools.** Undine's own version and commit, the hash of its `pixi.lock` (null when Undine runs outside its pixi
  environment), and per tool the version number and where the executable came from (`pixi`, `UNDINE_TOOLS`,
  `undine-tools` for `~/undine-tools/bin`, `env` for another conda or virtual environment, `PATH`).

`lib status` (and the **Locked** / **N lock issues** badge at the top of the window) lists everything that differs here.
Three kinds of line:

- **Issues** (`!`; they make the badge show a count and `lib status` exit with code 1): a dependency that is not
  locked as project.json names it (`unlocked`), missing, at another commit or modified, one that project.json no longer
  names but that is still installed or locked (`leftover`; `lib sync` removes it), the PDK missing or not as the lock
  pins it, no undine.lock, a library linked from a directory outside the project, and extra `symbol_paths` (both are
  not versioned with the project). For packages also: one that does not fit the locked PDK (or the one project.json
  asks for), a project cell named like a package's cell, a lock that does not install what a package needs (a
  package it depends on missing from the lock, or a local name taken twice: `lib lock` resolves it), and a
  `trusted` entry in project.json that is not a `name@version` key.
- **Warnings** (`~`): a tool of another version or origin, shown with the executable found here, e.g.
  `klayout: locked 0.28.17, here 0.30.12 from PATH (/usr/bin/klayout)`. Often it is not an upgrade but another copy
  of the tool found first (the CLI and the server may start from different environments, with or without
  `$UNDINE_TOOLS`). pixi pins the tools, and a patch release must not block anyone, so a tool never makes the lock
  fail. Also another Undine version, and a format 2 lock whose `pixi_lock` is null (the tools were not pinned).
- **Notes**: the PDK is unverified, unchecked or not pinned ([PDK states](pdks.md#pdk-states)), another commit of the
  same Undine version or another `pixi.lock`, and for format 1 that it records no origins. For dependencies: one
  whose content a simulation would refuse and that is not [trusted](#trusting-a-dependencys-code), a package with no
  `[pdk]` (or a plain dependency: PDK compatibility not checked), a package used at a commit other than its
  `built_with`, a project cell named like a plain dependency's cell, and a dependency name `project.json` already
  has that shadows a folder of Xschem's library or of `symbol_paths`.

A dependency's row shows its package and version and whether the project trusts it (`-> bias_gen 0.3.2` for a
package under another local name); a package another one brought in has its chain on the next line:

```
  PDK                  pdk        unverified     sky130A@8afc8346a57f
  analog_ip            dependency ok             https://github.com/me/analog_ip.git v1.2.0 @ 229914698b1f  analog_ip 1.2.0, trusted
  sar_common           dependency ok             https://github.com/me/sar_common.git v1.3.1 @ 5b1c0e2a9d11  sar_common 1.3.1, not trusted
                       via demo -> analog_ip 1.2.0 (v1.2.0 @ 229914698b1f) -> sar_common 1.3.1 (v1.3.1 @ 5b1c0e2a9d11)
~ klayout: locked 0.30.12 from pixi, here 0.30.12 from PATH (/usr/bin/klayout)
  note: PDK sky130A@8afc8346a57f: unverified (trust on first use): it matches the hashes pinned in undine.lock, which no PDK profile publishes yet
  note: library sar_common: 1 cell with .control (not trusted): a simulation using it needs `python -m undine lib trust demo sar_common`
as locked
```

The lock records versions only, not paths, which differ from machine to machine. After an intended upgrade of the
tools, `lib lock` records the versions in use; in a format 2 lock it records the tools only and leaves the PDK's pin
alone. After a `git pull` that changed `project.json`'s dependencies, run `lib lock` too, then `lib sync`
([Sync installs the lock as it is](#sync-installs-the-lock-as-it-is)). To move the project to another PDK version, use
`set-pdk` rather than `lib lock`: it also updates `project.json` and keeps the old version in `pdk_history`
([Moving a project to another PDK version](pdks.md#moving-a-project-to-another-pdk-version)). A command that made the
lock says so: `created undine.lock (format 1)`.

Every command that reads the lock (`lib`, `pdk`, `set-pdk`, the lock dialog) refuses a lock of a newer format (3 or
more), made by a newer Undine, and changes nothing: update Undine (`git pull`, then `./setup.sh`). A lock that is not
valid JSON, or whose `format` no Undine writes, is refused the same way: fix it, or restore it with
`git checkout undine.lock` ([troubleshooting](../troubleshooting.md#undinelock-has-format-3-made-by-a-newer-undine)).

Keep `undine.lock` in version control; `.undine/` (the installed dependencies) is ignored by
[`git-setup`](../reference/data.md#version-control-with-git).
