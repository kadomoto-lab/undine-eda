"""`python -m undine pkg ...`: packages from an index (docs/design/packages.md, phase 3; guide/libraries.md).

    pkg search QUERY            packages whose name or description holds QUERY
    pkg info PACKAGE            every version of a package, and what the newest says
    pkg add PROJECT PACKAGE     add it (PACKAGE@REQ for a requirement; --as for another local name)
    pkg update PROJECT [NAME]   move it (default: every package from an index) to the newest version it accepts,
                                reporting per cell what changed (renamed, changed, added, removed, spec results);
                                --dry-run changes nothing, --rewrite-refs rewrites references to renamed cells
    pkg renames PROJECT [NAME]  references to cells a dependency renamed; --rewrite rewrites them
    pkg outdated PROJECT        locked versions against the newest accepted and the newest listed
    pkg tree PROJECT            the dependency tree as locked
    pkg why PROJECT PACKAGE     the chains from the project to a package
    pkg lock PROJECT            as `lib lock`: resolve what the lock does not pin
    pkg remove PROJECT NAME     as `lib remove`: a dependency, with the packages nothing needs any more
    pkg migrate PROJECT NAME    a git dependency becomes a package from an index, when the files are the same
    pkg sync PROJECT            as `lib sync`; --from-vendor DIR installs from a vendored bundle, offline
    pkg licenses PROJECT        the licence of every locked dependency and of the PDK
    pkg vendor PROJECT DIR      DIR/vendor/: the locked trees and their licences, for a tapeout bundle
    pkg index list | update     the indexes known here, and fetching them again
    pkg index add NAME URL      a nickname for an index, in ~/.undine/config.toml (--project: project.json)
    pkg index check [DIR]       the index's CI over a checkout of an index (store/indexcheck.py): the lines a pull
                                request adds or yanks (--base REV), or every line (--all)
    pkg index workflow          the GitHub Actions workflow an index repository adds to run it

Publishing (phase 5; LIBRARY is a project library's directory, or PROJECT/LIBRARY):

    pkg init LIBRARY            write LIBRARY/undine-package.toml from the library and its project, printing what
                                it guessed
    pkg pack LIBRARY            the index line of the release: the package's subdirectory clean, HEAD at its tag
                                (v<version>, or <name>-v<version> in a repository of several packages)
    pkg check LIBRARY           what a publish requires, into <project>/.undine/check/<name>-<version>/
                                undine-check.json: the checks that need no PDK, then the symbol check, netlist, DRC
                                with [checks], LVS and the specs on the tag's tree (pkgcheck.py); --no-run for the
                                first part only (the report then does not pass); and the semver report against the
                                previous version (semvercheck.py: the part the changes need raised)
    pkg publish LIBRARY         the release's line on a branch of the index and a pull request (store/publish.py):
                                the repository serves the tag, a passing report for this tree (pkg check run again
                                when there is none), the report as a release asset or at --check-url; each write
                                (release upload, fork, push, pull request) asked first, --dry-run runs none
    pkg yank NAME@VERSION       the same for marking a version yanked (--undo: not yanked)

search, info and outdated read the local copy of each index (fetched once on first use); `pkg index update`, `pkg
update` and a resolution that finds no version it needs fetch it again."""
from __future__ import annotations

import argparse
import re

from undine.store.cellpath import sym_ref


def add_parser(sub) -> None:
    pk = sub.add_parser("pkg", help="packages from an index: search, add, update, tree").add_subparsers(
        dest="pkg_cmd", required=True)
    s = pk.add_parser("search", help="packages whose name or description holds QUERY")
    s.add_argument("query", nargs="?", default="")
    i = pk.add_parser("info", help="every version of a package")
    i.add_argument("package")
    for x in (s, i):
        x.add_argument("--index", help="an index nickname or URL (default: the default index)")
        x.add_argument("--project", help="a project, for the indexes its project.json names")
    a = pk.add_parser("add", help="add a package from an index to a project")
    a.add_argument("project")
    a.add_argument("package", help="PACKAGE or PACKAGE@REQ (e.g. analog_ip@^1.2; default: ^ the newest that fits)")
    a.add_argument("--as", dest="local", help="the local name its symbols are placed by (default: the package)")
    a.add_argument("--index", help="an index nickname or URL (default: the default index)")
    u = pk.add_parser("update", help="move packages to the newest version their requirement accepts")
    u.add_argument("project")
    u.add_argument("names", nargs="*", help="project.json names (default: every package from an index)")
    u.add_argument("--version", help="a new requirement for the one NAME given, written to project.json")
    u.add_argument("--dry-run", action="store_true", help="resolve and fetch into the store, print the report, "
                   "change nothing")
    u.add_argument("--rewrite-refs", action="store_true", help="then rewrite the project's references to cells the "
                   "update renamed ([renames]), recorded in the libraries' operation logs")
    u.add_argument("--no-reports", action="store_true", help="fetch no check report (the spec results are then "
                   "only those the store has)")
    u.add_argument("--json", action="store_true", help="print the report as JSON")
    rn = pk.add_parser("renames", help="references to cells a dependency renamed that its locked version lacks")
    rn.add_argument("project")
    rn.add_argument("name", nargs="?", help="one dependency (default: every one)")
    rn.add_argument("--rewrite", action="store_true", help="rewrite them (recorded in the libraries' operation logs)")
    rn.add_argument("--from", dest="from_version", metavar="VERSION", help="the version NAME was locked at before "
                    "(a downgrade from it: the renames of the versions after the locked one, which only its "
                    "manifest has)")
    rn.add_argument("--json", action="store_true", help="print them as JSON")
    for name, text in (("outdated", "locked versions against the newest"), ("tree", "the dependency tree as locked"),
                       ("lock", "resolve what the lock does not pin (as lib lock)")):
        x = pk.add_parser(name, help=text)
        x.add_argument("project")
        if name == "outdated":
            x.add_argument("--offline", action="store_true", help="read the local copies; fetch no index")
    rm = pk.add_parser("remove", help="remove a dependency and the packages nothing needs any more (as lib remove)")
    rm.add_argument("project")
    rm.add_argument("name")
    mg = pk.add_parser("migrate", help="turn a git dependency into a package from an index (same files)")
    mg.add_argument("project")
    mg.add_argument("name", help="the project.json name of the git dependency")
    mg.add_argument("--index", help="an index nickname or URL (default: the default index)")
    y = pk.add_parser("sync", help="install the dependencies exactly as locked (as lib sync)")
    y.add_argument("project")
    y.add_argument("--offline", action="store_true", help="fetch nothing; install from the store")
    y.add_argument("--from-vendor", metavar="DIR", help="read the trees `pkg vendor` wrote into DIR (a tapeout "
                   "bundle, or its vendor/) into the store first, then install offline")
    li = pk.add_parser("licenses", help="the licence of every locked dependency and of the PDK")
    li.add_argument("project")
    li.add_argument("--json", action="store_true", help="print LICENSES.json as pkg vendor writes it")
    v = pk.add_parser("vendor", help="write the locked trees and their licences into DIR/vendor/")
    v.add_argument("project")
    v.add_argument("dir")
    v.add_argument("--offline", action="store_true", help="fetch nothing: refuse a tree not in the store")
    v.add_argument("--yes", action="store_true", help="fetch what is not in the store without asking")
    w = pk.add_parser("why", help="the chains from the project to a package")
    w.add_argument("project")
    w.add_argument("package")
    lib_help = "the library's directory, or PROJECT/LIBRARY"
    ini = pk.add_parser("init", help="write undine-package.toml for a library of a project")
    ini.add_argument("library", help=lib_help)
    ini.add_argument("--name", help="the package name (default: the library's)")
    ini.add_argument("--version", help="the version (default: 0.1.0)")
    ini.add_argument("--license", help="an SPDX licence expression, e.g. Apache-2.0 (required to publish)")
    ini.add_argument("--repository", help="the git URL consumers fetch from (default: the remote origin)")
    ini.add_argument("--force", action="store_true", help="replace an existing undine-package.toml")
    pa = pk.add_parser("pack", help="print the index line of the tagged release")
    pa.add_argument("library", help=lib_help)
    pa.add_argument("--index", help="the index the line is for (default: the default index): a requirement from "
                    "another index gets its URL")
    pa.add_argument("--check", metavar="FILE", help="the check report (undine-check.json) the line links")
    pa.add_argument("--check-url", metavar="URL", help="the https URL the report is served at")
    ck = pk.add_parser("check", help="what a publish requires, into undine-check.json")
    ck.add_argument("library", help=lib_help)
    ck.add_argument("--no-run", action="store_true", help="only the checks that need no PDK; the report does not "
                    "pass")
    ck.add_argument("--jobs", type=_positive_int, metavar="N", help="DRC / LVS jobs at once (default "
                    "UNDINE_PKG_CHECK_JOBS or half the cores, at most 4)")
    ck.add_argument("--timeout", type=_positive_float, metavar="SECONDS", help="the whole run's time limit (default "
                    "UNDINE_PKG_CHECK_TIMEOUT or 21600): past it what runs is stopped and the report is incomplete")
    ck.add_argument("--fresh", action="store_true", help="run every check anew instead of reusing runs on the same "
                    "inputs")
    ck.add_argument("--index", help="the index the package is for (default: the default index)")
    ck.add_argument("--offline", action="store_true", help="fetch no index and read no remote repository")
    ck.add_argument("--previous", metavar="VERSION|none", help="the version to compare with (default: the index's "
                    "newest lower version that is not yanked, else the repository's newest lower release tag); none: a "
                    "first release")
    ck.add_argument("--previous-report", metavar="FILE", help="the previous version's undine-check.json, for the "
                    "spec results that changed (default: <project>/.undine/check/<name>-<previous>/undine-check.json)")
    ck.add_argument("--out", metavar="FILE", help="write the report here (default: <project>/.undine/check/"
                    "<name>-<version>/undine-check.json)")
    ck.add_argument("--json", action="store_true", help="print the report as well")
    pb = pk.add_parser("publish", help="add the release's line to an index: a branch and a pull request, each "
                       "write asked first")
    pb.add_argument("library", help=lib_help)
    pb.add_argument("--index", help="the index to publish to (default: the default index)")
    pb.add_argument("--check", metavar="FILE", help="the check report (default: <project>/.undine/check/<name>-"
                    "<version>/undine-check.json, made again by pkg check when missing or for another tree)")
    pb.add_argument("--check-url", metavar="URL", help="the https URL where you put the report (needed when the "
                    "repository is not on GitHub): it must serve these bytes already")
    yk = pk.add_parser("yank", help="mark a version yanked in an index: a branch and a pull request, each write "
                       "asked first")
    yk.add_argument("package", metavar="NAME@VERSION", help="the package and its exact version, e.g. analog_ip@1.2.0")
    yk.add_argument("--undo", action="store_true", help="un-yank: mark it not yanked")
    yk.add_argument("--index", help="an index nickname or URL (default: the default index)")
    yk.add_argument("--project", help="a project, for the indexes its project.json names")
    yk.add_argument("--reason", help="why, said in the pull request")
    for x in (pb, yk):
        x.add_argument("--push-url", metavar="URL", help="where the branch is pushed (default: the index when you may "
                       "push to it, else your GitHub fork, made with gh after asking, else the index)")
        x.add_argument("--yes", action="store_true", help="run each write without asking (a person running it)")
        x.add_argument("--dry-run", action="store_true", help="every check and read, then print each command and "
                       "the pull request; run none of the writes")
    ixp = pk.add_parser("index", help="the indexes known here").add_subparsers(dest="index_cmd", required=True)
    for name in ("list", "update", "add"):
        x = ixp.add_parser(name)
        if name == "update":
            x.add_argument("indexes", nargs="*", help="nicknames or URLs (default: every index known)")
        if name == "add":
            x.add_argument("name", help="the nickname (lower-case letters, digits, _ and -)")
            x.add_argument("url", help="the index's git URL")
        x.add_argument("--project", help="a project, for the indexes its project.json names" if name != "add"
                       else "write it into this project's project.json (a clone finds it) instead of config.toml")
    ic = ixp.add_parser("check", help="the index CI: check the lines a pull request adds or yanks (or every line) "
                        "in a checkout of an index")
    ic.add_argument("dir", nargs="?", default=".", help="the top of the index checkout (default: .)")
    g = ic.add_mutually_exclusive_group()
    g.add_argument("--base", metavar="REV", help="the branch or commit the pull request goes into: check what HEAD "
                   "adds or changes since their merge base (all zeros: every package file is new)")
    g.add_argument("--all", dest="every", action="store_true", help="check every line of every package file at HEAD "
                   "(a yanked version's problems are warnings)")
    ic.add_argument("--url", help="the index's public git URL (default: the checkout's remote origin): a dependency "
                    "without index is on it, and a line may name a local path only when it is local")
    ic.add_argument("--json", action="store_true", help="print the result as JSON instead of text")
    ic.add_argument("--summary", metavar="FILE", help="append a Markdown summary to FILE (in GitHub Actions: "
                    "$GITHUB_STEP_SUMMARY)")
    wf = ixp.add_parser("workflow", help="print the GitHub Actions workflow an index repository adds as "
                        ".github/workflows/undine-index.yml")
    wf.add_argument("--undine-ref", metavar="REF", help="the undine-eda commit or tag the CI installs (default: main; "
                    "pin a commit)")


def _positive_int(v: str) -> int:
    try:
        n = int(v)
    except ValueError:
        n = 0
    if n < 1:
        raise argparse.ArgumentTypeError(f"{v!r} is not a whole number of 1 or more")
    return n


def _positive_float(v: str) -> float:
    try:
        x = float(v)
    except ValueError:
        x = 0.0
    if not x > 0:
        raise argparse.ArgumentTypeError(f"{v!r} is not a number of seconds above 0")
    return x


def run(args: argparse.Namespace, store) -> int:
    from undine.pdks.pin import PinError
    from undine.store import cas, deps, gitsrc, indexcheck, pkgsource, publish
    from undine.store import index as ix
    from undine.store import manifest as mf

    try:
        if args.pkg_cmd == "index":
            return _index(args, store)
        if args.pkg_cmd in ("init", "pack", "check", "publish"):           # a library, its project found from it
            src = pkgsource.locate(args.library, store, read_manifest=args.pkg_cmd != "init")
            return {"init": _init, "pack": _pack, "check": _check, "publish": _publish}[args.pkg_cmd](src, args)
        if args.pkg_cmd == "yank":
            return _yank(args, store.get(args.project).meta if args.project else {})
        if args.pkg_cmd in ("search", "info"):
            meta = store.get(args.project).meta if args.project else {}
            url = ix.url_of(args.index, meta)
            idx = ix.Index(url)
            return _search(idx, args.query, meta) if args.pkg_cmd == "search" else _info(idx, args.package, meta)
        prj = store.get(args.project)
        if args.pkg_cmd == "add":
            _add(prj, args)
        elif args.pkg_cmd == "update":
            _update(prj, args)
            if args.json:
                return 0                               # the JSON alone: no status lines after it
        elif args.pkg_cmd == "renames":
            return _renames(prj, args)
        elif args.pkg_cmd == "lock":
            from undine.__main__ import lib_command
            args.lib_cmd, args.format = "lock", None
            return lib_command(prj, args)
        elif args.pkg_cmd == "outdated":
            return _outdated(prj, args)
        elif args.pkg_cmd == "tree":
            return _tree(prj)
        elif args.pkg_cmd == "why":
            return _why(prj, args.package)
        elif args.pkg_cmd == "remove":
            from undine.__main__ import _remove
            _remove(prj, args)
            return 0
        elif args.pkg_cmd == "migrate":
            return _migrate(prj, args)
        elif args.pkg_cmd == "sync":
            return _sync(prj, args)
        elif args.pkg_cmd == "licenses":
            return _licenses(prj, args)
        elif args.pkg_cmd == "vendor":
            return _vendor(prj, args)
        st = deps.status(prj)
        for i in st["issues"]:
            print(f"! {i}")
        for w in st["warnings"]:
            print(f"~ {w}")
        return 0
    except (deps.DepError, ix.IndexReadError, PinError, OSError, pkgsource.PackageSourceError, mf.ManifestError,
            gitsrc.GitSourceError, cas.StoreError, publish.PublishError, indexcheck.IndexCheckError) as e:
        print(f"error: {e}")
        return 1


# ------------------------------------------------------------------ reading an index


def _search(idx, query: str, meta: dict) -> int:
    from undine.store import index as ix
    found = idx.search(query)
    if not found:
        print(f"no package in {ix.nickname(idx.url, meta)} holds {query!r}" if query else
              f"{ix.nickname(idx.url, meta)} lists no package")
        return 1
    width = max(len(x.label) for x in found)
    for x in found:
        desc = x.description or ""
        lic = f" ({x.license})" if x.license else ""
        print(f"{x.label:<{width}}  {desc}{lic}".rstrip())
    return 0


def _info(idx, package: str, meta: dict) -> int:
    from undine.store import index as ix
    vs = idx.versions(package)
    if not vs:
        print(f"error: {ix.nickname(idx.url, meta)} lists no package {package}: `pkg search` looks for a name, "
              "`pkg index update` fetches the index again")
        return 1
    live = [v for v in vs if not v.yanked] or vs
    top = live[0]
    print(f"{top.label} from {ix.nickname(idx.url, meta)}" + (f": {top.description}" if top.description else ""))
    print(f"  git      {top.git}" + (f" subdir {top.subdir}" if top.subdir else "") + f" @ {top.commit[:12]}")
    print(f"  tree     {top.tree}")
    if top.license:
        print(f"  license  {top.license}")
    if top.pdk:
        p = top.pdk
        print(f"  pdk      {p.get('family')} {', '.join(p.get('variants') or [])}"
              + (f", compat {', '.join(p['compat'])}" if p.get("compat") else ""))
    for d in top.deps:
        print(f"  needs    {d.text()}" + (f" from {ix.nickname(d.index, meta)}" if d.index else ""))
    if top.exports is not None:
        print(f"  exports  {', '.join(top.exports) or '(none)'}")
    print("  versions " + ", ".join(str(v.vers) + (" (yanked)" if v.yanked else "") for v in vs))
    return 0


def _index(args, store) -> int:
    from undine.store import index as ix
    if args.index_cmd == "check":                       # a checkout of an index: no project, no config.toml
        return _index_check(args)
    if args.index_cmd == "workflow":
        return _index_workflow(args)
    meta = store.get(args.project).meta if args.project else {}
    known = ix.known(meta)
    if args.index_cmd == "list":
        for nick, url in known.items():
            i = ix.Index(url)
            c = i.commit()
            print(f"{nick:<12} {url}  " + (f"fetched at {c[:12]}" if c else "not fetched"))
        return 0
    if args.index_cmd == "add":
        return _index_add(args, store)
    urls = [ix.url_of(n, meta) for n in args.indexes] or list(dict.fromkeys(known.values()))
    bad = 0
    for url in urls:
        try:
            c = ix.Index(url).update()
            print(f"{ix.nickname(url, meta)}: {c[:12]}")
        except ix.IndexReadError as e:
            print(f"error: {e}")
            bad = 1
    return bad


WORKFLOW = "data/index/undine-index.yml"
_REF = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64}|[A-Za-z0-9][A-Za-z0-9._/-]{0,199})$")


def _index_check(args) -> int:
    import json
    from pathlib import Path

    from undine.store import indexcheck
    r = indexcheck.run(Path(args.dir), base=args.base, every=args.every, url=args.url)
    if args.summary:
        with open(args.summary, "a", encoding="utf-8") as f:
            f.write(indexcheck.summary_markdown(r))
    if args.json:
        print(json.dumps(r.as_json(), indent=2, ensure_ascii=False))
    else:
        for x in indexcheck.text_lines(r, args.dir):
            print(x)
    return 0 if r.passed else 1


def workflow_text(ref: str | None = None) -> str:
    """The workflow file an index repository adds (undine/data/index/undine-index.yml), with UNDINE_REF `ref`
    (a full commit, or a tag or branch name: letters, digits and . _ / -, no ..)."""
    from pathlib import Path

    import undine
    text = (Path(undine.__file__).parent / WORKFLOW).read_text(encoding="utf-8")
    if ref is None:
        return text
    if not _REF.match(ref) or ".." in ref or ref.endswith((".", "/", ".lock")):
        raise ValueError(f"--undine-ref {ref!r}: give a full commit, or a tag or branch name (letters, digits and "
                         ". _ / -)")
    out = text.replace('  UNDINE_REF: "main"', f'  UNDINE_REF: "{ref}"', 1)
    if out == text and ref != "main":
        raise ValueError(f"{WORKFLOW}: no UNDINE_REF line to set")
    return out


def _index_workflow(args) -> int:
    import sys
    try:
        text = workflow_text(args.undine_ref)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    sys.stdout.write(text)
    return 0


# ------------------------------------------------------------------ changing a project


def _add(prj, args) -> None:
    """pkg add: a package from an index needs lock format 2, so a format 1 lock (a project made by `new`, or before
    phase 2) is converted in the same write as the add, as `lib lock --format 2` would (pdkops.upgrader: the PDK
    pinned as installed here, the tools with their origin, the entries kept as they are). A refused add leaves the
    format 1 lock as it was. The conversion is printed, with any locked package the PDK now pinned does not fit."""
    from undine.__main__ import _incompatible, _package_line, _say_incompatible, _say_untrusted
    from undine.pdks import pdkops
    from undine.store import deps
    package, _, req = args.package.partition("@")
    local = args.local or package
    lock = deps.read_lock(prj.path)
    was = deps.lock_format(lock) if lock is not None else None
    up = pdkops.upgrader(prj) if was is None or was < 2 else None     # hashes the PDK: before any lock is held
    r = deps.add(prj, local, None, package=package, version=req or None, index=args.index, upgrade=up)
    alias = f" as {local}" if local != package else ""
    print(f"{package} {r['version']}{alias} at {r['commit'][:12]} ({len(r['cells'])} cells), "
          f"requirement {prj.meta['libraries'][local].get('version')}, locked in {deps.LOCK}")
    if r.get("upgraded"):
        now = deps.read_lock(prj.path) or {}
        pin = now.get("pdk")
        what = f"created {deps.LOCK} (format 2)" if was is None else f"{deps.LOCK}: format {was} -> 2"
        print(f"{what}, " + (f"PDK {pin['id']} pinned" if isinstance(pin, dict) else "no PDK")
              + f" (a package from an index needs format 2; as `python -m undine lib lock {prj.name} --format 2`)")
        _say_incompatible(pin, _incompatible(prj, now, pin))
    brought = [x for x in r.get("resolved", []) if x["name"] != local and x.get("package")]
    for x in brought:
        print(_package_line(x))
    _say_untrusted(prj, [local, *(x["name"] for x in brought)])


def _update(prj, args) -> None:
    """pkg update: per name, the update (or, --dry-run, its resolution and fetch only), the check reports of the
    versions that moved fetched into the store (unless --no-reports), the review of what changed per cell
    (depreview.record, as a changeset's review shows it), then the references to renamed cells: rewritten with
    --rewrite-refs, else named with the command that rewrites them."""
    import copy
    import json

    from undine.__main__ import _versions
    from undine.store import depreview, deps, renamerefs
    specs = prj.library_specs()
    names = args.names or [n for n, s in specs.items() if deps.is_index_spec(s)]
    if args.version and len(names) != 1:
        raise deps.DepError("--version is for one NAME")
    if not names:
        print("[]" if args.json else "no package from an index in project.json")    # --json: always JSON
        return
    dry, out = getattr(args, "dry_run", False), []
    for name in names:
        before = {"project": copy.deepcopy(prj.meta), "lock": deps.read_lock(prj.path)}
        r = deps.update(prj, name, version=args.version, dry=dry)
        after = r["after"] if dry else {"project": copy.deepcopy(prj.meta), "lock": deps.read_lock(prj.path)}
        moved_pairs = depreview.changed(before, after)
        if not getattr(args, "no_reports", False):
            for msg in _fetch_reports(moved_pairs):
                if not args.json:
                    print(msg)
        rv = depreview.record(prj, before, after, name=name, code=False)
        moved = sorted({n for _, _, ns in moved_pairs for n in ns})
        p = renamerefs.plan(prj, moved, lock=after["lock"], before=before["lock"]) if moved else renamerefs.Plan()
        rows = renamerefs.apply_direct(prj, p, "user", f"pkg update {name}") \
            if p.refs and args.rewrite_refs and not dry else []
        if args.json:
            out.append({"name": name, "dry": dry, "review": rv, "renames": p.public(),
                        **({"rewritten": rows} if rows else {})})
            continue
        va, vb = _versions(before["lock"]), _versions(after["lock"])
        changed = {x for x in vb if va.get(x) != vb.get(x)} | {x for x in va if x not in vb}
        if not changed:
            print(f"{name}: as locked")
        rows_by = {pk.get("package"): pk for pk in rv.get("packages") or []}
        for x in sorted(changed):
            print(f"{x}: {va.get(x, '-')} -> {vb.get(x, '-')}" + (" (dry run: nothing changed)" if dry else ""))
            for line in _cell_lines(rows_by.get(x) or {}):
                print(f"  {line}")
        if rv.get("error"):
            print(f"~ {rv['error']}")
        for u in r["used_by"]:
            print(f"  used by  {u}")
        _say_refs(prj, p, rows, dry, args.rewrite_refs, _downgraded(before["lock"], after["lock"]))
    if args.json:
        print(json.dumps(out if len(out) != 1 else out[0], indent=2, default=str))


def _fetch_reports(pairs) -> list[str]:
    """The check reports of the versions an update moved, fetched into the store when their index line links one the
    store does not have (checkreport.fetch / keep): what the review shows spec results from. A failure is a '~'
    line; the update stands."""
    from undine.store import checkreport, deps
    out = []
    for ea, eb, names in pairs:
        for e in (ea, eb):
            if not isinstance(e, dict) or not e.get("index"):
                continue
            line = deps._index_line(e)
            if line is None or not line.check or checkreport.in_store(line.check):
                continue
            try:
                checkreport.keep(checkreport.fetch(line.check), line.check)
            except (checkreport.FetchError, ValueError, OSError) as err:
                out.append(f"~ {e.get('package')} {e.get('version')}: check report not fetched: {err}")
    return out


_DO_WORDS = {"renamed": "renamed", "mod": "changed", "add": "added", "del": "removed"}


def _spec_value(v: dict | None) -> str:
    if not v:
        return "none"
    return " ".join(str(v[k]) for k in ("status", "value") if v.get(k) is not None) or "none"


def _cell_lines(pkg: dict) -> list[str]:
    """A package row of the review in words, a line per cell (renamed, changed, added, removed), per spec result
    that moved and for a check report not there."""
    from undine.store import celldiff
    out = []
    for c in pkg.get("cells") or []:
        what = f"{c['from']} -> {c['cell']}" if c["do"] == "renamed" else c["cell"]
        detail = []
        for v in c.get("views") or []:
            if v == "symbol" and c.get("symbol") and (t := celldiff.pins_text(c["symbol"])):
                detail.append(f"symbol ({t})")
            elif v == "intent" and c.get("intent"):
                it = c["intent"]
                bits = [f"{w} {', '.join(it[k])}" for k, w in (("specs_added", "+"), ("specs_removed", "-"),
                                                                ("specs_changed", "changed")) if it.get(k)]
                detail.append(f"intent ({'; '.join(bits)})" if bits else "intent")
            else:
                detail.append(v)
        if (c.get("layout") or {}).get("changed") is None and c.get("layout"):
            detail.append("layout not compared")
        text = what + (f": {', '.join(detail)}" if detail and c["do"] in ("mod", "renamed") else "")
        if c.get("exported"):
            text += " (exported)"
        if c.get("placed_by"):
            more = f" and {c['placed_by_more']} more" if c.get("placed_by_more") else ""
            text = f"{text:<52} placed by {', '.join(c['placed_by'])}{more}"
        out.append(f"{_DO_WORDS[c['do']]:<8} {text}")
        for sp in c.get("specs") or []:
            out.append(f"{'spec':<8} {c['cell']} {sp['id']}: {_spec_value(sp.get('from'))} -> "
                       f"{_spec_value(sp.get('to'))}")
    from undine.store.renamerefs import _clean
    if pkg.get("cells_more"):
        out.append(f"{'':<8} and {pkg['cells_more']} more cells")
    for r in pkg.get("renamed_in_place") or []:
        placed = f", placed by {r['placed']} schematic(s): check them" if r.get("placed") else ""
        out.append(_clean(f"~ {r['from']} renamed {r['to']}, but both names remain (a swap): shown as changed cells, "
                          f"references to {r['from']} not rewritten{placed}"))
    if pkg.get("cells_error"):
        out.append(f"~ {_clean(pkg['cells_error'])}")
    st = pkg.get("specs_state") or {}
    for side, ver in (("from", pkg.get("from")), ("to", pkg.get("to"))):
        if st.get(side) == "not_in_store":
            out.append(f"{'specs':<8} no check report of {_clean(ver)} in the store")
        elif str(st.get(side) or "").startswith("invalid"):
            out.append(f"{'specs':<8} the check report of {_clean(ver)} is {_clean(st[side])}")
    if pkg.get("specs_note"):
        out.append(f"{'specs':<8} {pkg['specs_note']}")
    return out


def _downgraded(before: dict | None, after: dict | None) -> dict[str, str]:
    """{local name: the version it was locked at} for each name `after` locks at an older version than `before` did."""
    from undine.store import resolve
    from undine.store.semver import SemverError, Version

    def by_name(lock):
        g = resolve.lock_graph(lock or {})
        return {n: e for i, e in g.entries.items() for n in g.names_of(i)}
    was, now = by_name(before), by_name(after)
    out = {}
    for n, e in now.items():
        vb, va = (was.get(n) or {}).get("version"), e.get("version")
        try:
            if isinstance(vb, str) and isinstance(va, str) and Version.parse(va) < Version.parse(vb):
                out[n] = vb
        except (SemverError, ValueError):
            continue
    return out


def _say_refs(prj, p, rows: list[dict], dry: bool, rewrite: bool, downgraded: dict[str, str] | None = None) -> None:
    """The references to renamed cells: rewritten (rows), what a dry run would rewrite, or the command that does (for
    a downgraded name, `pkg renames NAME --from` the version before: only that version's manifest has the renames).
    The package's text (cell names, pins) through depreview.data, as the review keeps it."""
    from undine.store.renamerefs import _clean
    files = sorted({f"{r.lib}/{r.cell}" for r in p.refs})
    pairs = ", ".join(sorted({f"{sym_ref(r.dep, r.old)} -> {sym_ref(r.dep, r.new)}" for r in p.refs}))
    if rows:
        print(_clean(f"rewrote {len(p.refs)} reference(s) in {', '.join(files)} ({pairs})"))
    elif p.refs and (dry or rewrite):
        print(_clean(f"would rewrite {len(p.refs)} reference(s) in {', '.join(files)} ({pairs})"))
    elif p.refs:
        deps_ = sorted({r.dep for r in p.refs})
        now = ", ".join(sorted({f"{sym_ref(r.dep, r.old)} is now {sym_ref(r.dep, r.new)}" for r in p.refs}))
        down = {d: (downgraded or {}).get(d) for d in deps_}
        cmds = [f"python -m undine pkg renames {prj.name} {d} --from {v} --rewrite" for d, v in down.items() if v]
        if any(v is None for v in down.values()):
            cmds.insert(0, f"python -m undine pkg renames {prj.name} --rewrite")
        print(_clean(f"~ {len(p.refs)} reference(s) to cells {', '.join(deps_)} renamed ({now}): run "
                     f"{' and '.join(f'`{c}`' for c in cmds)} to rewrite them"))
    for r in p.refs:
        if r.pins_differ:
            print(f"~ {r.lib}/{r.cell} {r.instance}: its pins differ from {_clean(r.old)}'s: {_clean(r.pins)}; "
                  "check the wiring")
    for u in _clean(p.unknown):
        print(f"~ {sym_ref(u['dep'], u['from'])} is placed, but {u['dep']} renamed it to {u['to']}, which it lacks: "
              "not rewritten")
    for o in _clean(p.other):
        print(f"~ {o['lib']}/{o['cell']} ({o['where']}): {o['text']}")


def _from_lock(prj, name: str, version: str) -> dict:
    """`pkg renames NAME --from VERSION`: the project's undine.lock with NAME's entry set to VERSION's (the local copy
    of its index's line, the one whose tree the store holds), the `before` of a downgrade from VERSION."""
    import copy

    from undine.store import deps, locked, resolve
    from undine.store import index as ix
    lock = deps.read_lock(prj.path) or {}
    g = resolve.lock_graph(lock)
    id = next((i for i in g.entries if name in g.names_of(i)), None)
    if id is None:
        raise deps.DepError(f"{name} is not locked in {deps.LOCK}")
    e = g.entries[id]
    url, package = e.get("index"), e.get("package")
    if not (isinstance(url, str) and isinstance(package, str)):
        raise deps.DepError(f"--from is for a package from an index; {name} is not one")
    try:
        lines = [x for x in ix.Index(url, fetch=False).versions(package) if str(x.vers) == version]
    except (ix.IndexReadError, ValueError) as err:
        raise deps.DepError(f"{package}: cannot read the local copy of its index: {err}") from err
    line = next((x for x in lines if locked._stored({"tree": x.tree}) is not None), None)
    if line is None:
        raise deps.DepError(f"{package} {version}: " + ("its tree is not in the store" if lines else
                                                       "not in the local copy of its index"))
    out = copy.deepcopy(lock)
    table, key = g.keys[id]
    entry = {k: v for k, v in e.items() if k != "sha"}
    out[table][key] = {**entry, "version": str(line.vers), "commit": line.commit, "tree": line.tree}
    return out


def _renames(prj, args) -> int:
    """pkg renames: the project's references to cells a dependency renamed that its locked version no longer has
    (renamerefs.plan); --rewrite rewrites them. Exit 1 when some are listed and not rewritten."""
    import json

    from undine.store import deps, renamerefs
    from undine.store import resolve
    spec = prj.library_specs().get(args.name) if args.name is not None else None
    if args.name is not None and not (isinstance(spec, dict) and deps.is_dep(spec)):
        # a package another brought in (no project.json entry) is one too, by its local name in the lock
        g = resolve.lock_graph(deps.read_lock(prj.path) or {})
        if args.name not in {n for i in g.entries for n in g.names_of(i)}:
            raise deps.DepError(f"{args.name} is not a dependency of {prj.name}")
    if args.from_version is not None and args.name is None:
        raise deps.DepError("--from is for one NAME")
    before = _from_lock(prj, args.name, args.from_version) if args.from_version is not None else None
    p = renamerefs.plan(prj, [args.name] if args.name else None, before=before)
    rows = renamerefs.apply_direct(prj, p, "user", "pkg renames --rewrite") if args.rewrite and p.refs else []
    if args.json:
        print(json.dumps({**p.public(), **({"rewritten": rows} if rows else {})}, indent=2))
        return 1 if p.refs and not rows else 0
    if not p.refs and not p.unknown and not p.other:
        print("no reference to a renamed cell")
        return 0
    from undine.store.renamerefs import _clean
    for r in p.refs:
        print(_clean(f"{r.lib}/{r.cell} {r.instance}: {sym_ref(r.dep, r.old)} -> {sym_ref(r.dep, r.new)} "
                     f"(version {r.version})"))
    if rows:
        print(f"rewrote {len(p.refs)} reference(s) in {', '.join(sorted({f'{r.lib}/{r.cell}' for r in p.refs}))}")
    elif p.refs:
        frm = f" --from {args.from_version}" if args.from_version else ""
        print(f"`python -m undine pkg renames {prj.name}{' ' + args.name if args.name else ''}{frm} --rewrite` "
              "rewrites them")
    for u in _clean(p.unknown):
        print(f"~ {sym_ref(u['dep'], u['from'])}: renamed to {u['to']}, which {u['dep']} lacks: not rewritten")
    for o in _clean(p.other):
        print(f"~ {o['lib']}/{o['cell']} ({o['where']}): {o['text']}")
    return 1 if p.refs and not rows else 0


def _outdated(prj, args) -> int:
    from undine.store import deps, resolve
    from undine.store import index as ix
    from undine.store.semver import Req, Version
    lock = deps.read_lock(prj.path) or {}
    g = resolve.lock_graph(lock)
    specs = prj.library_specs()
    rows, fetched = [], set()
    for id, e in sorted(g.entries.items()):
        url = e.get("index")
        if not isinstance(url, str):
            continue
        idx = ix.Index(url)
        if not args.offline and url not in fetched:
            idx.update()
            fetched.add(url)
        vs = [v for v in idx.versions(e["package"]) if not v.yanked]
        table, key = g.keys[id]
        req = Req.parse(specs[key].get("version", "*")) if table == "libraries" and key in specs else None
        have = Version.parse(e["version"])
        ok = next((v.vers for v in vs if req is None or req.matches(v.vers)), None)
        newest = vs[0].vers if vs else None
        if (ok is not None and ok > have) or (newest is not None and newest > have):
            rows.append((e["package"], str(have), str(ok or "-") if req else "-", str(newest or "-"),
                         "direct" if table == "libraries" else "via " + ", ".join(
                             g.entries[r].get("package") or g.keys[r][1] for r in g.requirers(id))))
    if not rows:
        print("every package from an index is at its newest version")
        return 0
    print(f"{'package':<20} {'locked':<10} {'accepted':<10} {'newest':<10}")
    for p, have, ok, newest, how in rows:
        print(f"{p:<20} {have:<10} {ok:<10} {newest:<10} {how}")
    print(f"`python -m undine pkg update {prj.name}` moves each to the newest its requirement accepts")
    return 0


def _label(e: dict, key: str) -> str:
    if e.get("package"):
        src = "" if isinstance(e.get("index"), str) else f" (git {str(e.get('commit') or '-')[:12]})"
        return f"{e['package']} {e.get('version') or '-'}{src}"
    return f"{key} (git {str(e.get('commit') or '-')[:12]})"


def _tree(prj) -> int:
    from undine.store import deps, resolve
    g = resolve.lock_graph(deps.read_lock(prj.path))
    print(prj.name)

    def walk(id: str, local: str, depth: int, seen: frozenset) -> None:
        e = g.entries[id]
        alias = f"{local} = " if e.get("package") and local != e.get("package") else ""
        again = " (*)" if id in seen else ""
        print(f"{'    ' * depth}{'└── '}{alias}{_label(e, g.keys[id][1])}{again}")
        if id in seen:
            return
        for n, t in sorted(g.deps.get(id, {}).items()):
            walk(t, n, depth + 1, seen | {id})
    for key, id in g.direct.items():
        walk(id, key, 0, frozenset())
    return 0


def _why(prj, package: str) -> int:
    from undine.store import deps, resolve
    g = resolve.lock_graph(deps.read_lock(prj.path))
    ids = [i for i, e in g.entries.items() if e.get("package") == package or g.keys[i][1] == package]
    if not ids:
        print(f"error: {deps.LOCK} locks no package {package}")
        return 1
    for id in ids:
        for chain in g.chains(id):
            print(g.chain_text(prj.name, chain))
    return 0


# ------------------------------------------------------------------ licences and vendoring


def _sync(prj, args) -> int:
    from undine.__main__ import _sync as lib_sync
    from undine.store import vendor
    if not args.from_vendor:
        lib_sync(prj, args)
        return 0
    r = vendor.sync_from_vendor(prj, args.from_vendor)
    for x in r["imported"]:
        print(f"{x['name']}: {x['action']}" + (f" from vendor/{x['dir']}" if x["dir"] else ""))
    for x in r["sync"]:
        print(f"{x['name']}: {x['action']} {(x['commit'] or '-')[:12]}")
        if x.get("warning"):
            print(f"~ {x['warning']}")
    return 0


def _licenses(prj, args) -> int:
    import json

    from undine.store import vendor
    data = vendor.licenses(prj)
    if args.json:
        print(json.dumps(data, indent=2, sort_keys=True))
        return 0
    rows = [(r.get("package") or r["name"], r.get("version") or f"git {str(r.get('commit'))[:12]}",
             r.get("license") or "not recorded",
             r.get("license_from") or (", ".join(r["license_files"]) if r.get("license_files") else "-"),
             r.get("note")) for r in data["entries"]]
    if not rows:
        print("no dependency is locked")
    w = max([len(r[0]) for r in rows] + [10])
    for name, version, lic, where, note in rows:
        print(f"{name:<{w}}  {version:<16} {lic:<20} {where}" + (f"  ({note})" if note else ""))
    p = data["pdk"]
    if p:
        print(f"PDK {p.get('id')}: {p.get('license') or 'not recorded'}"
              + (f" ({p['license_from']})" if p.get("license_from") else ""))
    return 0


def _vendor(prj, args) -> int:
    from undine.store import vendor

    def confirm(names: list[str]) -> bool:
        print(f"not in the store or installed: {', '.join(names)}")
        if args.yes:
            return True
        try:
            return input("fetch them from their repositories? [y/N] ").strip().lower() in ("y", "yes")
        except EOFError:
            return False
    r = vendor.vendor(prj, args.dir, offline=args.offline, confirm=confirm)
    for x in r["entries"]:
        print(f"{x['dir']}: {x['files']} files, {x['bytes']} bytes")
    unknown = [e.get("package") or e["name"] for e in r["licenses"]["entries"] if not e.get("license")]
    print(f"wrote {r['dir']} ({len(r['entries'])} trees, vendor.json, LICENSES.json, LICENSES.md)")
    if unknown:
        print(f"~ no licence recorded for {', '.join(unknown)}: see their licence files in LICENSES.md")
    return 0


def _index_add(args, store) -> int:
    import json

    from undine.store import deps
    from undine.store import index as ix
    if not args.project:
        if ix.add_configured(args.name, args.url):
            print(f"{args.name} = {args.url} added to {ix.home() / 'config.toml'} [indexes]")
        else:
            print(f"{args.name} is {args.url} already")
        return 0
    prj = store.get(args.project)
    if not ix._NICK.match(args.name or ""):
        raise ix.IndexReadError(f"{args.name!r}: not a nickname (lower-case letters, digits, _ and -)")
    url = ix._check_url(args.url)
    with deps.meta_lock(prj.path):
        prj.meta = json.loads((prj.path / "project.json").read_text())     # as it is now, under the lock
        have = ix.project_indexes(prj.meta)
        if have.get(args.name) == url:
            print(f"{args.name} is {url} already in {prj.name}'s project.json")
            return 0
        if args.name in have:
            raise ix.IndexReadError(f"project.json: indexes.{args.name} is {have[args.name]} already: edit it to "
                                    "change it")
        prj.meta.setdefault("indexes", {})[args.name] = url
        prj.save()
    print(f"{args.name} = {url} added to {prj.name}'s project.json indexes")
    return 0


def _migrate(prj, args) -> int:
    from undine.pdks import pdkops
    from undine.store import deps
    lock = deps.read_lock(prj.path)
    if not lock or deps.lock_format(lock) < 2:
        deps.migrate(prj, args.name, index=args.index, dry=True)    # refused before the lock is converted
        up = pdkops.upgrade(prj)                         # the one way to format 2 (lib lock --format 2 does the same)
        print(f"{deps.LOCK}: format {up.get('format', 2)}")
    r = deps.migrate(prj, args.name, index=args.index)
    print(f"{args.name}: now {r['package']} {r['version']} from {r['index']}, requirement ={r['version']} "
          f"(`python -m undine pkg update {prj.name} {args.name} --version ^{r['version']}` loosens it)")
    if r["dropped_files"]:
        shown = ", ".join(r["dropped_files"][:10]) + (f" and {len(r['dropped_files']) - 10} more"
                                                      if len(r["dropped_files"]) > 10 else "")
        print(f"  no longer installed (outside the manifest's [files] include): {shown}")
    for u in r.get("used_by", []):
        print(f"  used by  {u}")
    return 0


# ------------------------------------------------------------------ publishing


def _init(src, args) -> int:
    from undine.store import manifest as mf
    from undine.store import pkgsource
    p = src.lib.path / mf.MANIFEST
    if p.is_symlink():
        raise pkgsource.PackageSourceError(f"{p} is a symbolic link: a manifest is a regular file; remove the link")
    if p.exists() and not args.force:
        raise pkgsource.PackageSourceError(f"{p} exists: edit it, or give --force to write a new one over it")
    d = pkgsource.draft(src, name=args.name, version=args.version, license=args.license,
                        repository=args.repository)
    p.write_text(mf.render(d.manifest, d.notes))
    print(f"wrote {p}")
    for key, value in d.guessed:
        print(f"  {key:<16} {value}")
    for n in d.notes:
        print(f"  # {n}")
    for w in d.warnings:
        print(f"~ {w}")
    return 0


def _pack(src, args) -> int:
    import hashlib

    from undine.store import index as ix
    from undine.store import manifest as mf
    from undine.store import pkgsource
    if bool(args.check) != bool(args.check_url):
        raise pkgsource.PackageSourceError("--check FILE and --check-url URL go together: the line links the "
                                           "report at the URL by the SHA-256 of the file")
    check = None
    if args.check:
        from pathlib import Path
        check = {"url": args.check_url, "sha256": hashlib.sha256(Path(args.check).read_bytes()).hexdigest()}
        if (why := ix.check_problem(check)) is not None:
            raise pkgsource.PackageSourceError(f"--check-url: check {why}")
    tag, commit = pkgsource.at_tag(src)
    url = ix.url_of(args.index, src.prj.meta)
    t = pkgsource.tree(str(src.top), commit, src.subdir, tag)
    mf.check_files(src.manifest, list(t.files), src.where, strict=True)     # a waiver for a cell it lacks
    print(ix.line_text(pkgsource.line_for(src, commit, t, url, check)))
    return 0


def _check(src, args) -> int:
    import json
    import sys
    from pathlib import Path

    from undine.store import checkreport, pkgsource, semvercheck
    from undine.store import index as ix
    m = pkgsource.need_manifest(src)
    tag, commit = pkgsource.at_tag(src)
    url = ix.url_of(args.index, src.prj.meta)
    try:
        semvercheck.given(args.previous, m.version)          # refused before anything runs
    except semvercheck.PreviousError as e:
        print(f"error: {e}")
        return 1
    runs = None
    hold = None
    if not args.no_run:
        from undine.checks import pkgcheck                   # KLayout, the server: not for --no-run or other commands
        opts = pkgcheck.Options(offline=args.offline, fresh=args.fresh, index_url=url,
                                progress=lambda s: print(s, file=sys.stderr, flush=True))
        if args.jobs:
            opts.jobs = args.jobs
        if args.timeout:
            opts.timeout_s = args.timeout

        def runs(src_, tree, cells, problems):
            return pkgcheck.run(src_, tree, cells, problems, opts)
        hold = pkgcheck.exclusive(pkgcheck.check_dir_of(src), f"{m.name} {m.version}")
    try:
        with hold if hold is not None else _nothing():
            report = checkreport.build(src, tag, commit, index_url=url, offline=args.offline, runs=runs,
                                       previous=args.previous, previous_report=Path(args.previous_report)
                                       if args.previous_report else None)
    except semvercheck.PreviousError as e:
        print(f"error: {e}")
        return 1
    except KeyboardInterrupt:
        print("interrupted: the runs were stopped; no report written")
        return 130
    if args.out:
        path = Path(args.out)
    else:                                                # a link on the way to it is refused, nothing written
        path = checkreport.check_dir(src) / checkreport.FILE
    sha = checkreport.write(path, report)
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    pkg = report["package"]
    print(f"{m.name} {m.version} at {tag} ({commit[:12]}), tree {pkg['tree'] or '-'}")
    f = report["files"]
    print(f"  files    {f['count']}, {f['bytes']} bytes" + (f", the largest {f['largest']['path']} "
                                                            f"({f['largest']['bytes']})" if f["largest"] else ""))
    print(f"  license  {report['license']['expression'] or '-'}")
    for d in report["dependencies"]:
        print(f"  needs    {d['package']} {d['req']}" + (f" -> {d['resolved']}" if d.get("resolved") else "")
              + (f" (checked with {d['checked_with']['version']})" if d.get("checked_with") else ""))
    code = report["code"]
    flagged = sum(1 for b in code["blocks"] if b["refused"]) + sum(1 for x in code["rtl"] if x["refused"])
    print(f"  code     {len(code['blocks'])} block(s), {len(code['rtl'])} RTL file(s), {flagged} the trust rule "
          "refuses")
    _semver_lines(report["semver"])
    rs = report["runs"]
    if rs.get("state") != "not_run":
        width = min(24, max((len(c) for c in report["cells"]), default=0))
        for c, e in report["cells"].items():
            print(f"  cell     {c:<{width}}  {_cell_line(e)}")
        print(f"  runs     {rs['state']}: {rs.get('new', 0)} new, {rs.get('reused', 0)} reused, jobs in "
              f"{rs.get('jobs_dir')}")
    for w in report["warnings"]:
        print(f"~ {w['check']}: " + (f"{w['cell']}: " if w.get("cell") else "") + w["message"])
    for p in report["problems"]:
        print(f"! {p['check']}: " + (f"{p['cell']}: " if p.get("cell") else "") + p["message"])
    print(f"wrote {path} (sha256 {sha}): {'passes' if report['passed'] else 'does not pass'}")
    return 0 if report["passed"] else 1


def _semver_lines(sv: dict) -> None:
    """The semver summary: the previous version and the verdict, at most 10 changes, the spec results changed."""
    prev = sv.get("previous")
    if prev is None:
        print(f"  semver   error: {sv.get('why')}" if sv.get("state") == "error" else
              f"  semver   no previous version ({sv.get('why')})")
        return
    where = prev["source"] + (f", {prev['tag']}" if prev.get("tag") else "")
    print(f"  semver   after {prev['version']} ({where}): needs {sv.get('required')}, raises {sv.get('actual')}"
          + (f" ({sv['why']})" if sv.get("state") == "error" and sv.get("why") else ""))
    changes = sv.get("changes") or []
    for c in changes[:10]:
        print(f"           {c['impact']:<9} {c['cell'] + ': ' if c['cell'] else ''}{c['detail']}")
    if len(changes) > 10:
        print(f"           and {len(changes) - 10} more (semver.changes)")
    if sv.get("specs_changed"):
        print(f"  specs    {len(sv['specs_changed'])} result(s) changed since {prev['version']}")


def _nothing():
    import contextlib
    return contextlib.nullcontext()


def _cell_line(e: dict) -> str:
    """One cell's checks in a line: `symbol ok  netlist ok  drc ok (klayout 0, magic 0; 1 waived)  lvs match  specs
    3/3 met`; '-' for a check that does not apply."""
    if e.get("generated"):
        return "a generated PCell variant: checked where it is placed"
    if e.get("placed"):
        return "a layout cell another cell places: checked where it is placed"

    def state(x: dict, ok: str, bad: str) -> str:
        if not x.get("applies"):
            return "-"
        if x.get("state") == "not_run":
            return "not run"
        if x.get("state") != "done":
            return "error"
        return ok if x.get("passed") else bad
    drc = e["drc"]
    d = state(drc, "ok", f"{drc.get('counted')}")
    if drc.get("applies") and drc.get("checkers"):
        per = ", ".join(f"{k['checker']} {k['counted'] if k.get('counted') is not None else k.get('state')}"
                        for k in drc["checkers"])
        nw = sum(1 for w in drc.get("waived") or [] if w.get("matched"))
        d += f" ({per}" + (f"; {nw} waived" if nw else "") + ")"
    sp = e["specs"]
    res = sp.get("results") or []
    specs = state(sp, "", "") if not res else f"{sum(1 for x in res if x['status'] == 'met')}/{len(res)} met"
    return "  ".join([f"symbol {state(e['symbol'], 'ok', 'mismatch')}", f"netlist {state(e['netlist'], 'ok', 'error')}",
                      f"drc {d}", f"lvs {state(e['lvs'], 'match', 'mismatch')}", f"specs {specs or '-'}"])


# ------------------------------------------------------------------ publish and yank


def _ask(w, yes: bool) -> bool:
    """A write of publish or yank, shown and asked y/N (decision 25): --yes runs it; without a terminal it is refused
    (no environment variable and no agent tool can say yes); EOF is no."""
    import sys

    from undine.store import publish
    print(f"will run: {w.command}")
    if yes:
        return True
    if not sys.stdin.isatty():
        raise publish.Declined(f"{w.what} is a person's decision: run this in a terminal, or pass --yes; it was not "
                               "run")
    try:
        answer = input(f"{w.what}? [y/N] ")
    except EOFError:
        answer = ""
    return answer.strip().lower() in ("y", "yes")


def _publish(src, args) -> int:
    import shutil
    import tempfile
    from pathlib import Path

    from undine.store import publish

    def run_check() -> int:                 # pkg check as the command runs it, into the default report
        return _check(src, argparse.Namespace(no_run=False, jobs=None, timeout=None, fresh=False, index=args.index,
                                              offline=False, previous=None, previous_report=None, out=None,
                                              json=False))
    tmp = Path(tempfile.mkdtemp(prefix="undine-publish-"))
    try:
        plan = publish.prepare_publish(src, index=args.index, check_file=Path(args.check) if args.check else None,
                                       check_url=args.check_url, push_url=args.push_url, run_check=run_check,
                                       gh=publish.find_gh(), tmp=tmp, out=print)
        return _deliver(plan, args)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _yank(args, meta: dict) -> int:
    import shutil
    import tempfile
    from pathlib import Path

    from undine.store import publish
    name, vers = publish.parse_spec(args.package)
    tmp = Path(tempfile.mkdtemp(prefix="undine-yank-"))
    try:
        plan = publish.prepare_yank(name, vers, index=args.index, meta=meta, undo=args.undo, reason=args.reason,
                                    push_url=args.push_url, gh=publish.find_gh(), tmp=tmp)
        return _deliver(plan, args)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _deliver(plan, args) -> int:
    """Prints the plan, runs its writes (each asked), and says where the pull request is or how to open one."""
    from undine.store import publish
    print(plan.title)
    width = max(len(k) for k, _ in plan.rows) if plan.rows else 0
    for k, v in plan.rows:
        print(f"  {k:<{width}}  {v}")
    for w in plan.warnings:
        print(f"~ {w}")
    if args.dry_run:
        print("--- pull request body ---")
        print(plan.body.rstrip("\n"))
        print("--- end of the pull request body ---")
    r = publish.carry_out(plan, lambda w: _ask(w, args.yes), args.dry_run, print)
    if args.dry_run:
        print("--dry-run: nothing was uploaded, pushed or opened")
        return 0
    if r.pr_url and r.pr_url == plan.pr_url:
        print(f"the pull request {r.pr_url} is open already")
    elif r.pr_url:
        print(f"opened {r.pr_url}")
    else:
        # a push this run made has printed `pushed BRANCH to URL` already (carry_out): not said twice
        where = (f"open a pull request from {plan.branch}" if not plan.pushed
                 else f"the branch is at {plan.branch} in {plan.push_url}: open a pull request from it")
        print(f"{where} into {plan.base} of {plan.index_url}" + (f" ({plan.compare_url})" if plan.compare_url else ""))
    return 0
