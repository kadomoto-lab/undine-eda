"""Phase 5 of docs/design/packages.md: the cell-level update report with [renames], and rewriting the references to
renamed cells. `pkg update` reports per cell what changed (renamed, changed with the views that differ and a symbol's
pins, added, removed) and the publisher's spec results that moved, from the check reports the store holds; `--dry-run`
changes nothing; `--rewrite-refs` and `pkg renames --rewrite` rewrite the project's references to renamed cells. The
cell diff (store/celldiff.py) and the reference plan (store/renamerefs.py) are tested on their own too.

Every index and repository is local (World, under the test's directory); a check report's URL is never fetched (the
fetch is replaced, or the report put into the store with checkreport.keep)."""
import copy
import hashlib
import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import cellfiles  # noqa: E402
from test_pkg_index import NOW, World, _commit, _git, _project, _run_cli  # noqa: E402,F401
from undine import tools  # noqa: E402
from undine.schematics import xschem  # noqa: E402
from undine.store import cas, celldiff, checkreport, deps, depreview, gitsrc, renamerefs  # noqa: E402
from undine.store.semver import Version  # noqa: E402

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="needs git")

BANNERS = {"klayout": "KLayout 0.30.12", "xschem": None, "ngspice": None, "magic": None, "netgen": None}
V = "v {xschem version=3.4.5 file_version=1.2}\n"


def _sym(*pins: tuple[str, str, float, float]) -> str:
    """A subcircuit symbol with pins (name, dir, x, y)."""
    out = V + 'K {type=subcircuit\nformat="@name @pinlist @symname"\ntemplate="name=x1"}\n'
    for name, d, x, y in pins:
        out += f"B 5 {x - 2.5} {y - 2.5} {x + 2.5} {y + 2.5} {{name={name} dir={d}}}\n"
    return out


SYM = _sym(("a", "in", -20, 0), ("b", "in", -20, 20), ("out", "out", 20, 0))


@pytest.fixture(autouse=True)
def _store(fresh_store):
    return fresh_store


@pytest.fixture(autouse=True)
def _tools_here(monkeypatch):
    monkeypatch.setattr(tools, "tools_record", lambda: copy.deepcopy(NOW))
    monkeypatch.setattr(tools, "version", lambda n: BANNERS[n])
    monkeypatch.delenv("UNDINE_OFFLINE", raising=False)


def _release(w: World, version: str, files: dict, renames: str = "", report: dict | None = None,
             name: str = "ip", edit=None) -> dict:
    """Version `version` of package `name` in its repository (files written over the previous version's, None
    removes one), tagged and listed in the index; `report`: {cell: [spec results]} of a check report, put into the
    store and linked from the line (its URL is never fetched); `edit`: changes the report's object before it is
    hashed."""
    repo = w.repos / name
    for rel, text in files.items():
        if text is None:
            (repo / cellfiles.rel(rel)).unlink(missing_ok=True)
    manifest = f'[package]\nname = "{name}"\nversion = "{version}"\nlicense = "MIT"\n' + renames
    commit = _commit(repo, {**cellfiles.tree({k: v for k, v in files.items() if v is not None}),
                            "undine-package.toml": manifest},
                     f"{name} {version}", f"v{version}")
    url = str(repo)
    with cas.store_lock(shared=True):
        gitsrc.fetch(url, None, f"v{version}")
        tree = cas.tree_hash(gitsrc.blob_tree(url, commit, None, "include"))
    line = {"name": name, "vers": version, "git": url, "commit": commit, "tree": tree, "deps": [],
            "license": "MIT", "yanked": False}
    if report is not None:
        obj = {"format": 1, "kind": "undine-check", "pdk": {"built_with": "8afc8346a57f" + "0" * 28},
               "package": {"name": name, "version": version, "commit": commit, "tree": tree},
               "cells": {c: {"specs": {"state": "done", "results": rs}} for c, rs in report.items()},
               "problems": [], "passed": True}
        if edit is not None:
            edit(obj)
        body = json.dumps(obj).encode()
        sha = hashlib.sha256(body).hexdigest()
        line["check"] = {"url": f"https://example.invalid/{name}-{version}.json", "sha256": sha}
        line["_report"] = body
    w.append({k: v for k, v in line.items() if k != "_report"})
    return line


def _top(prj, *instances: tuple[str, str]) -> Path:
    """l/top placing each (symbol, instance name)."""
    lib = prj.library("l").path if "l" in prj.library_specs() else prj.create_library("l").path
    text = V + "".join(f"C {{{sym}}} {i * 200} 0 0 0 {{name={n}}}\n" for i, (sym, n) in enumerate(instances))
    cellfiles.at(lib, "top.sch").write_text(text)
    return cellfiles.at(lib, "top.sch")


def _world(tmp_path) -> World:
    w = World(tmp_path)
    w.default()
    return w


def _cli_json(tmp_path, *argv) -> tuple[int, dict]:
    code, out = _run_cli(tmp_path, *argv, "--json")
    return code, json.loads(out[out.index("{"):])


# ------------------------------------------------------------------ pkg update and pkg renames


def test_pkg_update_reports_cells_and_rewrites_with_rewrite_refs(tmp_path):
    w = _world(tmp_path)
    _release(w, "1.0.0", {"comp.sym": SYM, "buf.sym": SYM})
    store, prj = _project(tmp_path)
    assert _run_cli(tmp_path, "pkg", "add", "p", "ip@^1.0")[0] == 0
    sch = _top(store.get("p"), ("ip/comp/comp.sym", "x1"), ("ip/buf/buf.sym", "x2"))
    _release(w, "1.1.0", {"comp.sym": None, "comparator.sym": SYM,
                          "buf.sym": _sym(("a", "in", -20, 0), ("en", "in", -20, 40), ("out", "out", 20, 10))},
             renames='\n[renames]\n"1.1.0" = { comp = "comparator" }\n')
    before = sch.read_text()
    code, out = _run_cli(tmp_path, "pkg", "update", "p", "ip")
    assert code == 0, out
    assert "ip: 1.0.0 -> 1.1.0" in out
    assert "  renamed  comp -> comparator (exported)" in out and "placed by l/top" in out
    assert "  changed  buf: symbol (pins + en, - b, moved out) (exported)" in out
    assert "  used by  l/top (schematic) places buf, comp (renamed comparator)" in out
    assert "~ 1 reference(s) to cells ip renamed (ip/comp/comp.sym is now ip/comparator/comparator.sym): run `python -m undine pkg " \
           "renames p --rewrite` to rewrite them" in out
    assert sch.read_text() == before                                  # nothing rewritten without --rewrite-refs
    code, out = _run_cli(tmp_path, "pkg", "renames", "p")
    assert code == 1 and "l/top x1: ip/comp/comp.sym -> ip/comparator/comparator.sym (version 1.1.0)" in out
    code, out = _run_cli(tmp_path, "pkg", "renames", "p", "--rewrite")
    assert code == 0 and "rewrote 1 reference(s) in l/top" in out
    f = xschem.parse(sch.read_text())
    assert [c.sym for c in f.comps] == ["ip/comparator/comparator.sym", "ip/buf/buf.sym"]
    log = [json.loads(x) for x in (store.get("p").path / "history" / "l.jsonl").read_text().splitlines()]
    [rec] = [r for r in log if r["op"] == "rewrite_refs"]
    assert rec["changeset"] is None and rec["cell"] == "top" and rec["args"]["renames"] == {"ip/comp": "ip/comparator"}
    code, out = _run_cli(tmp_path, "pkg", "renames", "p")
    assert code == 0 and "no reference to a renamed cell" in out


def test_pkg_update_rewrite_refs_and_the_json_report(tmp_path):
    w = _world(tmp_path)
    _release(w, "1.0.0", {"comp.sym": SYM})
    store, prj = _project(tmp_path)
    assert _run_cli(tmp_path, "pkg", "add", "p", "ip@^1.0")[0] == 0
    sch = _top(store.get("p"), ("ip/comp/comp.sym", "x1"))
    _release(w, "1.1.0", {"comp.sym": None, "comparator.sym": SYM},
             renames='\n[renames]\n"1.1.0" = { comp = "comparator" }\n')
    code, out = _cli_json(tmp_path, "pkg", "update", "p", "ip", "--rewrite-refs")
    assert code == 0
    [pkg] = out["review"]["packages"]
    assert pkg["cells"] == [{"cell": "comparator", "do": "renamed", "views": [], "from": "comp", "exported": True,
                             "placed_by": ["l/top"]}]
    assert out["renames"]["refs"][0]["pins_differ"] is False and out["rewritten"][0]["cell"] == "top"
    assert "ip/comparator/comparator.sym" in sch.read_text() and out["review"]["code"] == []      # --json: no code listing


def test_pkg_update_dry_run_changes_nothing(tmp_path):
    w = _world(tmp_path)
    _release(w, "1.0.0", {"comp.sym": SYM})
    store, prj = _project(tmp_path)
    assert _run_cli(tmp_path, "pkg", "add", "p", "ip@^1.0")[0] == 0
    sch = _top(store.get("p"), ("ip/comp/comp.sym", "x1"))
    _release(w, "1.1.0", {"comp.sym": None, "comparator.sym": SYM},
             renames='\n[renames]\n"1.1.0" = { comp = "comparator" }\n')
    P = store.get("p").path

    def state():
        dep = P / ".undine" / "deps" / "ip"
        return ((P / "project.json").read_bytes(), (P / deps.LOCK).read_bytes(), sch.read_bytes(),
                sorted((f.relative_to(dep).as_posix(), f.read_bytes()) for f in dep.rglob("*") if f.is_file()))
    was = state()
    code, out = _run_cli(tmp_path, "pkg", "update", "p", "ip", "--dry-run", "--rewrite-refs")
    assert code == 0, out
    assert "ip: 1.0.0 -> 1.1.0 (dry run: nothing changed)" in out and "renamed  comp -> comparator" in out
    assert "would rewrite 1 reference(s) in l/top (ip/comp/comp.sym -> ip/comparator/comparator.sym)" in out
    assert state() == was


def test_pkg_update_json_is_json_when_there_is_nothing_to_update(tmp_path):
    _world(tmp_path)
    store, prj = _project(tmp_path)
    code, out = _run_cli(tmp_path, "pkg", "update", "p", "--json")
    assert code == 0 and json.loads(out) == []
    code, out = _run_cli(tmp_path, "pkg", "update", "p")
    assert code == 0 and "no package from an index in project.json" in out


def test_renames_are_never_cut(tmp_path):
    w = _world(tmp_path)
    _release(w, "1.0.0", {"comp.sym": SYM})
    store, prj = _project(tmp_path)
    assert _run_cli(tmp_path, "pkg", "add", "p", "ip@^1.0")[0] == 0
    _release(w, "1.1.0", {"comp.sym": None, "zz_comp.sym": SYM, **{f"a{i:02d}.sym": SYM for i in range(40)}},
             renames='\n[renames]\n"1.1.0" = { comp = "zz_comp" }\n')
    code, out = _cli_json(tmp_path, "pkg", "update", "p", "ip", "--dry-run")
    [pkg] = out["review"]["packages"]
    assert pkg["cells"][0]["cell"] == "zz_comp" and pkg["cells"][0]["do"] == "renamed"
    assert len(pkg["cells"]) == depreview.LISTED_CELLS and pkg["cells_more"] == 41 - depreview.LISTED_CELLS
    assert pkg["renamed"] == [{"from": "comp", "to": "zz_comp", "placed": 0}]


def test_renames_compose_across_versions_and_a_downgrade_reports_them_backwards(tmp_path):
    w = _world(tmp_path)
    _release(w, "1.0.0", {"a.sym": SYM})
    store, prj = _project(tmp_path)
    assert _run_cli(tmp_path, "pkg", "add", "p", "ip@=1.0.0")[0] == 0
    _release(w, "1.1.0", {"a.sym": None, "b.sym": SYM}, renames='\n[renames]\n"1.1.0" = { a = "b" }\n')
    _release(w, "1.2.0", {"b.sym": None, "c.sym": SYM},
             renames='\n[renames]\n"1.1.0" = { a = "b" }\n"1.2.0" = { b = "c" }\n')
    code, out = _cli_json(tmp_path, "pkg", "update", "p", "ip", "--version", "^1.0")
    assert code == 0
    [pkg] = out["review"]["packages"]
    assert [(c["cell"], c["do"], c.get("from")) for c in pkg["cells"]] == [("c", "renamed", "a")]
    # back to 1.0.0: the 1.2.0 manifest's renames, inverted
    _top(store.get("p"), ("ip/c/c.sym", "x1"))
    code, out = _cli_json(tmp_path, "pkg", "update", "p", "ip", "--version", "=1.0.0")
    [pkg] = out["review"]["packages"]
    assert [(c["cell"], c["do"], c.get("from")) for c in pkg["cells"]] == [("a", "renamed", "c")]
    assert [(r["from"], r["to"]) for r in out["renames"]["refs"]] == [("c", "a")]    # rewritten after a downgrade too
    # afterwards, from the state alone: 1.0.0's manifest cannot know of a later rename (a changeset's rewrite has
    # the lock before its update, so it can)
    code, out = _run_cli(tmp_path, "pkg", "renames", "p")
    assert code == 0 and "no reference to a renamed cell" in out


def test_after_a_downgrade_the_printed_command_rewrites_the_references(tmp_path):
    """Back from 1.1.0 (comp renamed comparator) to 1.0.0: only 1.1.0's manifest knows the rename, so `pkg update`
    names `pkg renames NAME --from 1.1.0 --rewrite`, which rewrites the references the plain command cannot see."""
    w = _world(tmp_path)
    _release(w, "1.0.0", {"comp.sym": SYM})
    store, prj = _project(tmp_path)
    assert _run_cli(tmp_path, "pkg", "add", "p", "ip@^1.0")[0] == 0
    _release(w, "1.1.0", {"comp.sym": None, "comparator.sym": SYM},
             renames='\n[renames]\n"1.1.0" = { comp = "comparator" }\n')
    assert _run_cli(tmp_path, "pkg", "update", "p", "ip")[0] == 0
    sch = _top(store.get("p"), ("ip/comparator/comparator.sym", "x1"))
    code, out = _run_cli(tmp_path, "pkg", "update", "p", "ip", "--version", "=1.0.0")
    assert code == 0, out
    cmd = "python -m undine pkg renames p ip --from 1.1.0 --rewrite"
    assert f"run `{cmd}` to rewrite them" in out and "pkg renames p --rewrite" not in out
    assert _run_cli(tmp_path, "pkg", "renames", "p")[1].strip().endswith("no reference to a renamed cell")
    code, out = _run_cli(tmp_path, "pkg", "renames", "p", "ip", "--from", "1.1.0")
    assert code == 1 and "l/top x1: ip/comparator/comparator.sym -> ip/comp/comp.sym (version 1.0.0)" in out
    code, out = _run_cli(tmp_path, "pkg", "renames", "p", "ip", "--from", "1.1.0", "--rewrite")
    assert code == 0 and "rewrote 1 reference(s) in l/top" in out
    assert [c.sym for c in xschem.parse(sch.read_text()).comps] == ["ip/comp/comp.sym"]
    code, out = _run_cli(tmp_path, "pkg", "renames", "p", "ip", "--from", "9.9.9")
    assert code != 0 and "9.9.9: not in the local copy of its index" in out
    code, out = _run_cli(tmp_path, "pkg", "renames", "p", "--from", "1.1.0")
    assert code != 0 and "--from is for one NAME" in out


def test_after_a_downgrade_of_a_package_another_brought_in_the_printed_command_rewrites_it(tmp_path):
    """ip has no project.json entry (top brings it in): moving top back takes ip from 1.1.0 (comp renamed
    comparator) to 1.0.0, and the printed `pkg renames p ip --from 1.1.0 --rewrite` takes ip by its name in the
    lock."""
    w = _world(tmp_path)
    _release(w, "1.0.0", {"comp.sym": SYM})
    _release(w, "1.1.0", {"comp.sym": None, "comparator.sym": SYM},
             renames='\n[renames]\n"1.1.0" = { comp = "comparator" }\n')
    w.publish("top", "1.0.0", [{"name": "ip", "req": "=1.0.0"}])
    w.publish("top", "1.1.0", [{"name": "ip", "req": "=1.1.0"}])
    store, prj = _project(tmp_path)
    assert _run_cli(tmp_path, "pkg", "add", "p", "top@^1.1")[0] == 0
    assert "ip" not in store.get("p").library_specs()
    sch = _top(store.get("p"), ("ip/comparator/comparator.sym", "x1"))
    code, out = _run_cli(tmp_path, "pkg", "update", "p", "top", "--version", "=1.0.0")
    assert code == 0, out
    cmd = "python -m undine pkg renames p ip --from 1.1.0 --rewrite"
    assert f"`{cmd}`" in out
    code, out = _run_cli(tmp_path, *cmd.split()[3:])
    assert code == 0 and "rewrote 1 reference(s) in l/top" in out, out
    assert [c.sym for c in xschem.parse(sch.read_text()).comps] == ["ip/comp/comp.sym"]
    code, out = _run_cli(tmp_path, "pkg", "renames", "p", "nothere")
    assert code != 0 and "nothere is not a dependency of p" in out


def test_pkg_renames_finds_references_to_an_intermediate_name(tmp_path):
    """a -> b at 1.1.0, then b -> c at 1.2.0, and the project locks 1.2.0 with no older lock to compare: a schematic
    placing b (placed while 1.1.0 was locked) is found and rewritten too, not only one placing a."""
    w = _world(tmp_path)
    _release(w, "1.0.0", {"a.sym": SYM})
    _release(w, "1.1.0", {"a.sym": None, "b.sym": SYM}, renames='\n[renames]\n"1.1.0" = { a = "b" }\n')
    _release(w, "1.2.0", {"b.sym": None, "c.sym": SYM},
             renames='\n[renames]\n"1.1.0" = { a = "b" }\n"1.2.0" = { b = "c" }\n')
    store, prj = _project(tmp_path)
    assert _run_cli(tmp_path, "pkg", "add", "p", "ip@^1.0")[0] == 0
    sch = _top(store.get("p"), ("ip/b/b.sym", "x1"), ("ip/a/a.sym", "x2"))
    code, out = _run_cli(tmp_path, "pkg", "renames", "p")
    assert code == 1, out
    assert "l/top x1: ip/b/b.sym -> ip/c/c.sym (version 1.2.0)" in out and "l/top x2: ip/a/a.sym -> ip/c/c.sym" in out
    code, out = _run_cli(tmp_path, "pkg", "renames", "p", "--rewrite")
    assert code == 0 and "rewrote 2 reference(s) in l/top" in out, out
    assert [c.sym for c in xschem.parse(sch.read_text()).comps] == ["ip/c/c.sym", "ip/c/c.sym"]


def test_every_name_a_cell_had_maps_to_its_newest():
    from undine.store import manifest as mf
    man = SimpleNamespace(renames={Version.parse("1.1.0"): {"a": "b"}, Version.parse("1.2.0"): {"b": "c"},
                                   Version.parse("2.0.0"): {"c": "d"}})
    assert renamerefs.every_name(man, "1.2.0") == {"a": "c", "b": "c"}
    assert renamerefs.every_name(man, "2.0.0") == {"a": "d", "b": "d", "c": "d"}
    assert renamerefs.every_name(man, "1.0.0") == {}
    # the reports compare two fixed versions: first name to last only
    assert mf.renames_between(man, None, Version.parse("1.2.0")) == {"a": "c"}
    # a name used twice keeps its oldest meaning (--from tells the newer one)
    reused = SimpleNamespace(renames={Version.parse("1.1.0"): {"a": "b"}, Version.parse("1.2.0"): {"a": "x"}})
    assert renamerefs.every_name(reused, "1.2.0") == {"a": "b"}


def test_a_swap_is_said_in_the_package_row(tmp_path):
    """{a = "b", b = "a"}: both names remain, so the cells are changed rows and no reference is rewritten; the row
    says so (renamed_in_place) and the terminal too."""
    w = _world(tmp_path)
    one = _sym(("a", "in", -20, 0))
    two = _sym(("a", "in", -20, 0), ("en", "in", -20, 20))
    _release(w, "1.0.0", {"a.sym": one, "b.sym": two})
    store, prj = _project(tmp_path)
    assert _run_cli(tmp_path, "pkg", "add", "p", "ip@=1.0.0")[0] == 0
    _top(store.get("p"), ("ip/a/a.sym", "x1"))
    _release(w, "1.1.0", {"a.sym": two, "b.sym": one}, renames='\n[renames]\n"1.1.0" = { a = "b", b = "a" }\n')
    code, out = _cli_json(tmp_path, "pkg", "update", "p", "ip", "--version", "^1.0", "--dry-run")
    [pkg] = out["review"]["packages"]
    assert pkg["renamed"] == []
    assert pkg["renamed_in_place"] == [{"from": "a", "to": "b", "placed": 1}, {"from": "b", "to": "a", "placed": 0}]
    code, text = _run_cli(tmp_path, "pkg", "update", "p", "ip", "--version", "^1.0", "--dry-run")
    assert "~ a renamed b, but both names remain (a swap)" in text and "placed by 1 schematic(s)" in text


def test_package_text_in_the_terminal_has_no_control_characters(tmp_path):
    """A pin name with an escape sequence (the package's symbol): the terminal gets it cleaned, as the review keeps
    it."""
    w = _world(tmp_path)
    _release(w, "1.0.0", {"comp.sym": SYM})
    store, prj = _project(tmp_path)
    assert _run_cli(tmp_path, "pkg", "add", "p", "ip@^1.0")[0] == 0
    _top(store.get("p"), ("ip/comp/comp.sym", "x1"))
    _release(w, "1.1.0", {"comp.sym": None, "comparator.sym": SYM + "B 5 0 0 5 5 {name=e\x1b[31mvil dir=in}\n"},
             renames='\n[renames]\n"1.1.0" = { comp = "comparator" }\n')
    code, out = _run_cli(tmp_path, "pkg", "update", "p", "ip")
    assert code == 0, out
    assert "its pins differ from comp's" in out and "\x1b" not in out


def test_pkg_update_fetches_the_reports_and_shows_their_spec_results(tmp_path, monkeypatch):
    w = _world(tmp_path)
    one = _release(w, "1.0.0", {"bandgap.sym": SYM},
                   report={"bandgap": [{"id": "s1", "status": "met", "value": 62.1, "margin": 2.1, "runs": []}]})
    store, prj = _project(tmp_path)
    assert _run_cli(tmp_path, "pkg", "add", "p", "ip@^1.0")[0] == 0
    two = _release(w, "1.1.0", {"bandgap.sym": SYM},
                   report={"bandgap": [{"id": "s1", "status": "met", "value": 61.0, "margin": 1.0, "runs": []}]})
    by_url = {x["check"]["url"]: x["_report"] for x in (one, two)}
    fetched = []

    def fetch(check, **k):
        fetched.append(check["url"])
        return by_url[check["url"]]
    monkeypatch.setattr(checkreport, "fetch", fetch)
    code, out = _run_cli(tmp_path, "pkg", "update", "p", "ip")
    assert code == 0, out
    assert sorted(fetched) == sorted(by_url)
    assert checkreport.in_store(one["check"]) and checkreport.in_store(two["check"])
    assert "  spec     bandgap s1: met 62.1 -> met 61.0" in out


def test_a_report_url_redirects_only_to_https(monkeypatch):
    import urllib.request
    handlers = []

    class Opener:
        def open(self, req, timeout=None):
            raise checkreport.FetchError("stop")
    monkeypatch.setattr(urllib.request, "build_opener", lambda *a: (handlers.extend(a), Opener())[1])
    with pytest.raises(checkreport.FetchError, match="stop"):
        checkreport.fetch({"url": "https://example.invalid/r.json", "sha256": "0" * 64})
    [h] = handlers
    req = urllib.request.Request("https://example.invalid/r.json")
    for to in ("http://example.invalid/r.json", "file:///etc/passwd", "ftp://other.invalid/r.json"):
        with pytest.raises(checkreport.FetchError, match="another scheme"):
            h().redirect_request(req, None, 302, "Found", {}, to)
    for to in ("https://example.invalid/r2.json", "https://other.invalid/r.json"):   # any https host: the SHA-256
        assert h().redirect_request(req, None, 302, "Found", {}, to).full_url == to   # names the bytes


def _github_assets(monkeypatch, body: bytes) -> list[str]:
    """urllib's https answered as GitHub does a release asset's URL: a 302 to another host, which serves the bytes.
    Returns the URLs asked for."""
    import email.message
    import io
    import urllib.request
    import urllib.response
    asked = []

    class Https(urllib.request.HTTPSHandler):
        def https_open(self, req):
            asked.append(req.full_url)
            headers = email.message.Message()
            if req.full_url.startswith("https://github.com/"):
                headers["Location"] = "https://release-assets.githubusercontent.com/github-production-release-asset/1"
                r = urllib.response.addinfourl(io.BytesIO(b""), headers, req.full_url, 302)
            else:
                r = urllib.response.addinfourl(io.BytesIO(body), headers, req.full_url, 200)
            r.msg = "OK"
            return r
    real = urllib.request.build_opener
    monkeypatch.setattr(urllib.request, "build_opener", lambda *a: real(*a, Https))
    return asked


def test_a_github_release_asset_report_is_fetched_through_its_redirect_on_both_sides(monkeypatch):
    """pkg publish links the release asset (publish.asset_url), which GitHub answers with a redirect to another host:
    the consumer's fetch follows it as the index CI's does (publish.fetch_url)."""
    from undine.store import indexcheck, publish
    body = b'{"kind": "undine-check"}'
    asked = _github_assets(monkeypatch, body)
    url = publish.asset_url(SimpleNamespace(slug="me/analog_ip"), "v1.0.0")
    assert url == "https://github.com/me/analog_ip/releases/download/v1.0.0/undine-check.json"
    assert checkreport.fetch({"url": url, "sha256": hashlib.sha256(body).hexdigest()}) == body
    assert asked == [url, "https://release-assets.githubusercontent.com/github-production-release-asset/1"]
    assert publish.fetch_url(url) == body and indexcheck.fetch_report(url) == body


def test_publish_the_index_ci_and_a_consumer_take_reports_of_one_size(monkeypatch):
    """One limit: a report publish accepts and the index CI downloads, the update report can read."""
    from undine.store import indexcheck, publish
    assert publish.MAX_REPORT == indexcheck.REPORT_MAX == checkreport.REPORT_MAX == 16 * 1024 * 1024
    import inspect
    assert inspect.signature(checkreport.fetch).parameters["max_bytes"].default == checkreport.REPORT_MAX
    body = b" " * (6 * 1024 * 1024) + b"{}"                       # over the 5 MB the consumer once took
    _github_assets(monkeypatch, body)
    url = "https://github.com/me/analog_ip/releases/download/v1.0.0/undine-check.json"
    assert checkreport.fetch({"url": url, "sha256": hashlib.sha256(body).hexdigest()}) == body
    h = checkreport.keep(body, {"sha256": hashlib.sha256(body).hexdigest()})
    rep, state = checkreport.stored({"sha256": h}, {})
    assert rep is None and state.startswith("invalid") and "larger than a report may be" not in state


def test_a_large_store_object_named_as_a_report_is_not_hashed(monkeypatch):
    """An index line's check may name any store object (a package's GDS): its size is looked at before its hash."""
    data = b"x" * 11
    h = checkreport.keep(data, {"sha256": hashlib.sha256(data).hexdigest()})
    monkeypatch.setattr(checkreport, "REPORT_MAX", 10)
    monkeypatch.setattr(cas, "check_object", lambda *a, **k: (_ for _ in ()).throw(AssertionError("hashed")))
    assert checkreport.stored({"sha256": h}, {}) == (None, "invalid: larger than a report may be")


def test_spec_results_from_the_two_stored_reports(tmp_path, monkeypatch):
    def fetch(check, **k):
        raise AssertionError("a review never fetches")
    monkeypatch.setattr(checkreport, "fetch", fetch)
    w = _world(tmp_path)
    one = _release(w, "1.0.0", {"bandgap.sym": SYM},
                   report={"bandgap": [{"id": "s1", "status": "met", "value": 62.1, "margin": 2.1, "runs": []},
                                       {"id": "s2", "status": "met", "value": 1.0, "margin": 0.1, "runs": []}]})
    store, prj = _project(tmp_path)
    assert _run_cli(tmp_path, "pkg", "add", "p", "ip@^1.0")[0] == 0
    two = _release(w, "1.1.0", {"bandgap.sym": SYM},
                   report={"bandgap": [{"id": "s1", "status": "met", "value": 61.0, "margin": 1.0, "runs": []},
                                       {"id": "s2", "status": "met", "value": 1.0, "margin": 0.1, "runs": []}]})
    for line in (one, two):
        checkreport.keep(line["_report"], line["check"])
    code, out = _cli_json(tmp_path, "pkg", "update", "p", "ip", "--dry-run", "--no-reports")
    [pkg] = out["review"]["packages"]
    assert pkg["specs_state"] == {"from": "stored", "to": "stored"}
    assert pkg["specs_note"].startswith("the publisher's runs on PDK 8afc8346a57f")
    [cell] = pkg["cells"]                    # its files did not change: a row for the results alone
    assert cell["cell"] == "bandgap" and cell["views"] == []
    assert cell["specs"] == [{"id": "s1", "from": {"status": "met", "value": 62.1, "margin": 2.1},
                              "to": {"status": "met", "value": 61.0, "margin": 1.0}}]
    code, text = _run_cli(tmp_path, "pkg", "update", "p", "ip", "--dry-run", "--no-reports")
    assert "  spec     bandgap s1: met 62.1 -> met 61.0" in text


def test_a_missing_or_foreign_report_is_said_and_never_fetched_by_the_review(tmp_path, monkeypatch):
    fetched = []

    def fetch(check, **k):
        fetched.append(check["url"])
        raise checkreport.FetchError("no network in tests")
    monkeypatch.setattr(checkreport, "fetch", fetch)
    w = _world(tmp_path)
    _release(w, "1.0.0", {"bandgap.sym": SYM})                       # no check linked
    store, prj = _project(tmp_path)
    assert _run_cli(tmp_path, "pkg", "add", "p", "ip@^1.0")[0] == 0
    two = _release(w, "1.1.0", {"bandgap.sym": SYM + "* x\n"}, report={"bandgap": []})
    code, out = _cli_json(tmp_path, "pkg", "update", "p", "ip", "--dry-run", "--no-reports")
    assert out["review"]["packages"][0]["specs_state"] == {"from": "no_link", "to": "not_in_store"}
    assert fetched == []                                              # --no-reports, and the review: no fetch
    code, text = _run_cli(tmp_path, "pkg", "update", "p", "ip", "--dry-run")
    assert fetched == [two["check"]["url"]]                            # the command line tries, best effort
    assert "~ ip 1.1.0: check report not fetched: no network in tests" in text
    assert "specs    no check report of 1.1.0 in the store" in text
    # a report of another tree, kept under the line's SHA-256 (as if the line said so): invalid
    other = json.loads(two["_report"])
    other["package"]["tree"] = "sha256:" + "0" * 64
    data = json.dumps(other).encode()
    entry = {"package": "ip", "version": "1.1.0", "commit": two["commit"], "tree": two["tree"]}
    check = {"sha256": hashlib.sha256(data).hexdigest()}
    checkreport.keep(data, check)
    rep, state = checkreport.stored(check, entry)
    assert rep is None and state.startswith("invalid: the report is for tree")
    assert checkreport.stored(None, entry) == (None, "no_link")


def test_a_report_s_text_and_a_pdk_of_another_type_do_not_reach_the_terminal_or_fail_the_review(tmp_path):
    """A stored report whose problem quotes an escape sequence and a long text (the state quotes it), and one whose
    pdk is a string: the state is cleaned and bounded, and the review is made."""
    w = _world(tmp_path)
    one = _release(w, "1.0.0", {"bandgap.sym": SYM}, report={"bandgap": []}, edit=lambda b: b.update(pdk="x"))
    store, prj = _project(tmp_path)
    assert _run_cli(tmp_path, "pkg", "add", "p", "ip@^1.0")[0] == 0
    two = _release(w, "1.1.0", {"bandgap.sym": SYM + "* 2\n"}, report={"bandgap": []},
                   edit=lambda b: b.update(passed=False, problems=[{"message": "\x1b]0;owned\x07" + "y" * 100000}]))
    for line in (one, two):
        checkreport.keep(line["_report"], line["check"])
    code, out = _cli_json(tmp_path, "pkg", "update", "p", "ip", "--dry-run", "--no-reports")
    assert code == 0, out
    [pkg] = out["review"]["packages"]
    assert pkg["specs_state"]["from"] == "stored"
    st = pkg["specs_state"]["to"]
    assert st.startswith("invalid") and "\x1b" not in st and "\x07" not in st and len(st) <= depreview.TEXT
    assert pkg["specs_note"].startswith("the publisher's runs on PDK unknown")
    code, text = _run_cli(tmp_path, "pkg", "update", "p", "ip", "--dry-run", "--no-reports")
    assert "\x1b" not in text and "y" * 1000 not in text and "the check report of 1.1.0 is invalid" in text


def test_fetching_a_report_wants_https_and_its_sha256(monkeypatch):
    with pytest.raises(checkreport.FetchError, match="https only"):
        checkreport.fetch({"url": "http://example.invalid/r.json", "sha256": "0" * 64})
    with pytest.raises(checkreport.FetchError, match="https only"):
        checkreport.fetch({"url": "file:///etc/passwd", "sha256": "0" * 64})

    class Resp:
        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n):
            return self.body[:n]

    import urllib.request

    class Opener:
        def open(self, req, timeout=None):
            assert req.full_url == "https://example.invalid/r.json"
            return Resp(b"{}")
    monkeypatch.setattr(urllib.request, "build_opener", lambda *a: Opener())
    with pytest.raises(checkreport.FetchError, match="has SHA-256"):
        checkreport.fetch({"url": "https://example.invalid/r.json", "sha256": "0" * 64})
    assert checkreport.fetch({"url": "https://example.invalid/r.json",
                              "sha256": hashlib.sha256(b"{}").hexdigest()}) == b"{}"
    with pytest.raises(checkreport.FetchError, match="larger"):
        checkreport.fetch({"url": "https://example.invalid/r.json", "sha256": "0" * 64}, max_bytes=1)
    with pytest.raises(ValueError):
        checkreport.keep(b"{}", {"sha256": "0" * 64})


# ------------------------------------------------------------------ the cell diff


def _side(files: dict[str, bytes]) -> celldiff.Side:
    files = cellfiles.tree(files)                      # a cell's files are in its folder: buf/buf.sym
    hexes = {p: hashlib.sha256(b).hexdigest() for p, b in files.items()}
    by = {p: b for p, b in files.items()}
    return celldiff.Side(hexes, lambda p, cap: by.get(p) if len(by.get(p, b"")) <= cap else None)


def test_symbol_pin_changes_are_named():
    a = _side({"buf.sym": SYM.encode()})
    b = _side({"buf.sym": _sym(("a", "in", -20, 0), ("en", "in", -20, 40), ("out", "inout", 20, 10)).encode()})
    [row] = celldiff.cells(a, b, {})
    assert row["views"] == ["symbol"]
    assert row["symbol"] == {"added": ["en"], "removed": ["b"], "moved": ["out"],
                             "dir": [{"pin": "out", "from": "out", "to": "inout"}]}
    assert celldiff.pins_text(row["symbol"]) == "pins + en, - b, moved out, out inout (was out)"


def test_a_renamed_and_changed_cell_lists_only_what_differs():
    sch = V + "C {devices/res.sym} 0 0 0 0 {name=R1 value=1k}\n"
    a = _side({"comp.sym": SYM.encode(), "comp.sch": sch.encode(), "comp.intent.yaml":
               b"version: 1\nitems:\n  - {id: s1, kind: spec, text: g, spec: {measure: m, min: 1}}\n"})
    b = _side({"comparator.sym": SYM.encode(), "comparator.sch": sch.replace("1k", "2k").encode(),
               "comparator.intent.yaml": b"version: 1\nitems:\n  - {id: s1, kind: spec, text: g, spec: {measure: m, "
                                         b"min: 2}}\n  - {id: s2, kind: spec, text: h, spec: {measure: n, max: 1}}\n"})
    [row] = celldiff.cells(a, b, {"comp": "comparator"}, ("comparator",))
    assert (row["cell"], row["do"], row["from"], row["exported"]) == ("comparator", "renamed", "comp", True)
    assert row["views"] == ["intent", "schematic"] and "symbol" not in row
    assert row["intent"] == {"specs_added": ["s2"], "specs_removed": [], "specs_changed": ["s1"]}
    # a rename the new tree does not carry out (the old name is still there) is no rename
    rows = celldiff.cells(a, _side({"comp.sym": SYM.encode(), "comparator.sym": SYM.encode()}), {"comp": "comparator"})
    assert [(r["cell"], r["do"]) for r in rows] == [("comp", "mod"), ("comparator", "add")]


def _oas(cell: str, box: tuple[int, int, int, int]) -> bytes:
    import tempfile

    import klayout.db as kdb
    ly = kdb.Layout()
    c = ly.create_cell(cell)
    c.shapes(ly.layer(68, 20)).insert(kdb.Box(*box))
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "x.oas"
        ly.write(str(p))
        return p.read_bytes()


def test_a_renamed_layout_is_compared_with_its_cell_renamed():
    pytest.importorskip("klayout.db")
    a = _side({"comp.sym": SYM.encode(), "comp.oas": _oas("comp", (0, 0, 100, 100))})
    same = _side({"comparator.sym": SYM.encode(), "comparator.oas": _oas("comparator", (0, 0, 100, 100))})
    moved = _side({"comparator.sym": SYM.encode(), "comparator.oas": _oas("comparator", (0, 0, 200, 100))})
    ren = {"comp": "comparator"}
    assert a.files["comp/comp.oas"] != same.files["comparator/comparator.oas"]           # the bytes differ: the name is in them
    [row] = celldiff.cells(a, same, ren)
    assert row["views"] == [] and "layout" not in row                  # a pure rename
    [row] = celldiff.cells(a, moved, ren)
    assert row["views"] == ["layout"] and row["layout"] == {"changed": True}
    [row] = celldiff.cells(a, same, ren, same_layout=None)              # not compared here: said so
    assert row["views"] == [] and row["layout"]["changed"] is None and "geometry" in row["layout"]["why"]


def _man(renames: dict) -> SimpleNamespace:
    return SimpleNamespace(renames={Version.parse(v): t for v, t in renames.items()})


def test_an_intent_file_that_cannot_be_read_compares_as_unknown():
    good = b"items:\n- {id: s1, kind: spec, value: 1}\n"
    assert celldiff.intent_specs(good, b"items:\n- {id: s1, kind: spec, value: 2}\n")["specs_changed"] == ["s1"]
    for bad in (b"items: 5\n", b"views: {v: {items: 5}}\n", b"views: 3\n", b"{\"items\": 7}",
                b"a: &x [1, 2]\nb: &y [*x, *x]\nitems: [*y]\n"):
        assert celldiff.intent_specs(good, bad) is None, bad


def test_renames_between_composes_swaps_and_inverts():
    m = _man({"1.1.0": {"a": "b"}, "1.2.0": {"b": "c"}})
    assert celldiff.renames_between(None, m, "1.0.0", "1.2.0") == {"a": "c"}
    assert celldiff.renames_between(None, m, "1.1.0", "1.2.0") == {"b": "c"}
    assert celldiff.renames_between(m, None, "1.2.0", "1.0.0") == {"c": "a"}          # a downgrade, inverted
    swap = _man({"1.1.0": {"a": "b", "b": "a"}})
    assert celldiff.renames_between(None, swap, "1.0.0", "1.1.0") == {"a": "b", "b": "a"}
    back = _man({"1.1.0": {"a": "b"}, "1.2.0": {"b": "a"}})                         # and back again: nothing
    assert celldiff.renames_between(None, back, "1.0.0", "1.2.0") == {}
    assert celldiff.renames_between(None, m, "not a version", "1.2.0") == {}


# ------------------------------------------------------------------ what a rewrite leaves alone


def test_a_removed_cell_is_exported_as_the_old_manifest_says():
    a = _side({"old.sym": SYM.encode(), "keep.sym": SYM.encode()})
    b = _side({"keep.sym": SYM.encode(), "new.sym": SYM.encode()})
    rows = {r["cell"]: r for r in celldiff.cells(a, b, {}, ("keep", "new"), old_exports=("old", "keep"))}
    assert (rows["old"]["do"], rows["old"]["exported"]) == ("del", True)
    assert rows["new"]["exported"] is True
    rows = {r["cell"]: r for r in celldiff.cells(a, b, {}, ("keep", "new"), old_exports=("keep",))}
    assert rows["old"]["exported"] is False


def test_oplog_appends_from_two_processes_keep_one_seq_order(tmp_path):
    """Two OpLogs of one file (a server's and the command line's: their thread locks are not shared) never give
    two records the same seq: append holds an flock on the file from reading the last seq to the write."""
    import threading

    from undine.store.oplog import OpLog
    path = tmp_path / "history" / "l.jsonl"
    logs = [OpLog(path), OpLog(path)]

    def run(log):
        for i in range(50):
            log.append({"op": "x", "args": {"i": i}})
    ts = [threading.Thread(target=run, args=(log,)) for log in logs]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    seqs = [json.loads(line)["seq"] for line in path.read_text().splitlines()]
    assert sorted(seqs) == list(range(1, 101))


def test_the_command_line_rewrite_is_refused_while_a_dependency_operation_runs(tmp_path):
    w = _world(tmp_path)
    _release(w, "1.0.0", {"comp.sym": SYM})
    store, prj = _project(tmp_path)
    assert _run_cli(tmp_path, "pkg", "add", "p", "ip@^1.0")[0] == 0
    sch = _top(store.get("p"), ("ip/comp/comp.sym", "x1"))
    _release(w, "1.1.0", {"comp.sym": None, "comparator.sym": SYM},
             renames='\n[renames]\n"1.1.0" = { comp = "comparator" }\n')
    assert _run_cli(tmp_path, "pkg", "update", "p", "ip")[0] == 0
    p = renamerefs.plan(store.get("p"))
    assert len(p.refs) == 1
    before = sch.read_text()
    with deps._deps_lock(store.get("p").path):
        with pytest.raises(deps.DepsBusy):
            renamerefs.apply_direct(store.get("p"), p, "user", "rewrite")
    assert sch.read_text() == before
    assert len(renamerefs.apply_direct(store.get("p"), p, "user", "rewrite")) == 1
    assert "ip/comparator/comparator.sym" in sch.read_text()


def _two_placing(tmp_path):
    w = _world(tmp_path)
    _release(w, "1.0.0", {"comp.sym": SYM})
    store, prj = _project(tmp_path)
    assert _run_cli(tmp_path, "pkg", "add", "p", "ip@^1.0")[0] == 0
    a = _top(store.get("p"), ("ip/comp/comp.sym", "x1"))
    b = cellfiles.at(a.parent.parent, "top2.sch")
    b.write_text(a.read_text())
    _release(w, "1.1.0", {"comp.sym": None, "comparator.sym": SYM},
             renames='\n[renames]\n"1.1.0" = { comp = "comparator" }\n')
    assert _run_cli(tmp_path, "pkg", "update", "p", "ip")[0] == 0
    return store, a, b, store.get("p").path / "history" / "l.jsonl"


def test_a_failed_command_line_rewrite_keeps_another_processs_log_records(tmp_path, monkeypatch):
    """The second schematic's record fails after a server appended to the same log: both schematics go back and only
    the rewrite's own record leaves the log; the server's stays."""
    from undine.store.oplog import OpLog
    store, a, b, log = _two_placing(tmp_path)
    was = (a.read_text(), b.read_text())
    real, calls = OpLog.append, []

    def append(self, rec):
        calls.append(rec["op"])
        if len(calls) == 2:
            real(OpLog(self.path), {"op": "server_edit", "cell": "other", "view": "schematic"})
            raise OSError("disk full")
        return real(self, rec)
    monkeypatch.setattr(OpLog, "append", append)
    p = renamerefs.plan(store.get("p"))
    assert len(p.refs) == 2
    with pytest.raises(OSError, match="disk full"):
        renamerefs.apply_direct(store.get("p"), p, "user", "rewrite")
    assert (a.read_text(), b.read_text()) == was
    ops = [json.loads(x)["op"] for x in log.read_text().splitlines()] if log.is_file() else []
    assert "server_edit" in ops and "rewrite_refs" not in ops


def test_a_schematic_changed_under_the_command_line_rewrite_refuses_it(tmp_path, monkeypatch):
    store, a, b, log = _two_placing(tmp_path)
    real = renamerefs.rewritten

    def rewritten(text, refs):                           # another writer saves top2 after it was read
        if refs[0].cell == "top2":
            b.write_text(b.read_text() + "* server\n")
        return real(text, refs)
    monkeypatch.setattr(renamerefs, "rewritten", rewritten)
    p = renamerefs.plan(store.get("p"))
    with pytest.raises(deps.DepsBusy, match="changed while"):
        renamerefs.apply_direct(store.get("p"), p, "user", "rewrite")
    assert "ip/comp/comp.sym" in a.read_text() and b.read_text().endswith("* server\n")
    ops = [json.loads(x)["op"] for x in log.read_text().splitlines()] if log.is_file() else []
    assert "rewrite_refs" not in ops


def test_a_failed_command_line_rewrite_keeps_what_another_writer_wrote_since(tmp_path, monkeypatch):
    """The second schematic's record fails after another process (a server's adopt) wrote the first schematic over
    the rewrite: that schematic is left as the other writer wrote it, the one only the rewrite wrote goes back."""
    from undine.store.oplog import OpLog
    store, a, b, log = _two_placing(tmp_path)          # written in order: l/top (a), then l/top2 (b)
    was_b = b.read_text()
    real, calls = OpLog.append, []

    def append(self, rec):
        calls.append(rec["op"])
        if len(calls) == 2:
            a.write_text(a.read_text() + "* adopt\n")
            raise OSError("disk full")
        return real(self, rec)
    monkeypatch.setattr(OpLog, "append", append)
    p = renamerefs.plan(store.get("p"))
    with pytest.raises(OSError, match="disk full"):
        renamerefs.apply_direct(store.get("p"), p, "user", "rewrite")
    assert a.read_text().endswith("* adopt\n") and b.read_text() == was_b


def test_rewrite_leaves_dependencies_embedded_symbols_and_other_references(tmp_path):
    w = _world(tmp_path)
    _release(w, "1.0.0", {"comp.sym": SYM, "user.sch": V + "C {ip/comp/comp.sym} 0 0 0 0 {name=x9}\n"})
    store, prj = _project(tmp_path)
    assert _run_cli(tmp_path, "pkg", "add", "p", "ip@^1.0")[0] == 0
    sch = _top(store.get("p"), ("ip/comp/comp.sym", "x1"))
    lib = sch.parent.parent
    # an embedded instance of the old symbol, and an intent naming the old cell
    emb = sch.read_text() + "C {ip/comp/comp.sym} 400 0 0 0 {name=x3 embed=true}\n[\n" + SYM[len(V):] + "]\n"
    sch.write_text(emb)
    cellfiles.at(lib, "tb.intent.yaml").write_text("version: 1\nitems:\n  - {id: s1, kind: spec, text: t, spec: {measure: m, "
                                        "min: 1, substitute: {ip/comp: l/comp_ideal}}}\n")
    _release(w, "1.1.0", {"comp.sym": None, "comparator.sym": SYM,
                          "user.sch": V + "C {ip/comparator/comparator.sym} 0 0 0 0 {name=x9}\n"},
             renames='\n[renames]\n"1.1.0" = { comp = "comparator" }\n')
    assert _run_cli(tmp_path, "pkg", "update", "p", "ip")[0] == 0
    p = renamerefs.plan(store.get("p"))
    assert [(r.cell, r.instance) for r in p.refs] == [("top", "x1")]          # not the embedded x3
    assert p.other == [{"lib": "l", "cell": "tb", "where": "intent",
                        "text": "names ip/comp, which is ip/comparator now: edit it"}]
    code, out = _run_cli(tmp_path, "pkg", "renames", "p", "--rewrite")
    assert code == 0 and "~ l/tb (intent): names ip/comp" in out
    f = xschem.parse(sch.read_text())
    assert [(c.sym, c.embedded is not None) for c in f.comps] == [("ip/comparator/comparator.sym", False), ("ip/comp/comp.sym", True)]
    assert "substitute: {ip/comp: l/comp_ideal}" in cellfiles.at(lib, "tb.intent.yaml").read_text()
    # nothing left to rewrite: the intents and layouts are not read again (`other` only beside a reference)
    assert renamerefs.plan(store.get("p")).other == []
    dep = store.get("p").path / ".undine" / "deps" / "ip" / "user" / "user.sch"
    assert "ip/comparator/comparator.sym" in dep.read_text()                     # the dependency's own, as installed


def test_rename_to_a_cell_the_package_lacks_is_not_rewritten(tmp_path):
    w = _world(tmp_path)
    _release(w, "1.0.0", {"comp.sym": SYM})
    store, prj = _project(tmp_path)
    assert _run_cli(tmp_path, "pkg", "add", "p", "ip@^1.0")[0] == 0
    sch = _top(store.get("p"), ("ip/comp/comp.sym", "x1"))
    _release(w, "1.1.0", {"comp.sym": None, "other.sym": SYM}, renames='\n[renames]\n"1.1.0" = { comp = "zzz" }\n')
    assert _run_cli(tmp_path, "pkg", "update", "p", "ip")[0] == 0
    p = renamerefs.plan(store.get("p"))
    assert p.refs == [] and p.unknown == [{"dep": "ip", "from": "comp", "to": "zzz",
                                           "why": "the package has no cell zzz"}]
    before = sch.read_text()
    code, out = _run_cli(tmp_path, "pkg", "renames", "p", "--rewrite")
    assert code == 0 and "renamed to zzz, which ip lacks: not rewritten" in out and sch.read_text() == before


def test_an_update_refuses_a_lock_entry_whose_local_name_is_a_path(tmp_path):
    """undine.lock comes from a git pull or a clone: a package it locks under a local name that is a path (here
    ../../../../secret) would have the update report compare the files of a directory outside .undine/deps/ (and
    name them). The update is refused before anything is fetched, dry or not; nothing outside is read or changed."""
    w = _world(tmp_path)
    _release(w, "1.0.0", {"comp.sym": SYM})
    _release(w, "1.1.0", {"comp.sym": None, "comparator.sym": SYM})
    w.publish("top", "1.0.0", [{"name": "ip", "req": "=1.0.0"}])
    w.publish("top", "1.1.0", [{"name": "ip", "req": "=1.1.0"}])
    store, prj = _project(tmp_path)
    assert _run_cli(tmp_path, "pkg", "add", "p", "top@^1.1")[0] == 0
    p = store.get("p")
    outside = tmp_path / "secret"
    outside.mkdir()
    (outside / "private.txt").write_text("x")
    rel = "../../../../secret"
    assert (p.path / deps.DEPS / rel).resolve() == outside.resolve()
    lock = deps.read_lock(p.path)
    lock["packages"]["ip"]["names"] = [rel]
    deps.write_lock(p.path, lock)
    before = (p.path / "undine.lock").read_text(), (p.path / "project.json").read_text()
    for dry in (True, False):
        with pytest.raises(deps.DepError) as e:
            deps.update(store.get("p"), "top", version="=1.0.0", dry=dry)
        assert "packages has an entry 'ip' whose key or local name is not a library name" in str(e.value), e.value
        assert "private.txt" not in str(e.value)
    assert ((p.path / "undine.lock").read_text(), (p.path / "project.json").read_text()) == before
    assert sorted(x.name for x in outside.iterdir()) == ["private.txt"]
    assert sorted(x.name for x in (p.path / deps.DEPS).iterdir() if not x.name.startswith(".")) == ["ip", "top"]
