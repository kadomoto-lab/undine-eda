"""Phase 5 of docs/design/packages.md, publishing: `pkg init` (a manifest drafted from a project library), `pkg pack`
(the index line of a tagged release) and `pkg check` (the check report: the checks that need no PDK, and the runs'
part with no tools: the passing rule, waivers, the scratch project, the lock of one check at a time; the runs with
the real tools are test_pkg_check_runs.py). Every repository and index is local, under the test's temporary
directory; nothing touches GitHub or the network."""
import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_pkg_index import SYM, World, _commit, _git, _project, _tools_here  # noqa: E402,F401
from undine import pkgcli  # noqa: E402
from undine.store import cas, cellpath, checkreport, deps, gitsrc, pkgsource  # noqa: E402
from undine.store import index as ix  # noqa: E402
from undine.store import manifest as mf  # noqa: E402
from undine.store.project import ProjectStore  # noqa: E402

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="needs git")

PDK_COMMIT = "8afc8346a57fe1ab7934ba5a6056ea8b43078e71"
HEAD = "v {xschem version=3.4.5 file_version=1.2}\nG {}\nK {}\nV {}\nS {}\nE {}\n"


@pytest.fixture(autouse=True)
def _store(fresh_store):
    return fresh_store


def _cli(store, *argv) -> int:
    parser = argparse.ArgumentParser()
    pkgcli.add_parser(parser.add_subparsers(dest="cmd"))
    return pkgcli.run(parser.parse_args(["pkg", *argv]), ProjectStore(store.root, {}))


def _sch(*placed: str) -> str:
    return HEAD + "".join(f"C {{{s}}} {i * 100} 0 0 0 {{name=x{i}}}\n" for i, s in enumerate(placed))


def _pin_pdk(prj) -> None:
    lock = deps.read_lock(prj.path)
    lock["pdk"] = {"id": "sky130A@8afc8346a57f", "family": "sky130", "variant": "sky130A", "commit": PDK_COMMIT}
    deps.write_lock(prj.path, lock)


def _library(tmp_path: Path, cells: dict[str, str] | None = None, lib: str = "analog_ip"):
    """A project p whose library `lib` (libs/<lib>) holds cells, the project a git repository with a remote origin;
    returns (store, project, library directory)."""
    store, prj = _project(tmp_path)
    _pin_pdk(prj)
    d = prj.create_library(lib).path
    for name, text in (cells or {"inv.sch": _sch("devices/res.sym"), "inv.sym": SYM, "unit.sch": _sch()}).items():
        cs = cellpath.flat_cell_of(name)            # a cell's file goes into its folder: inv.sch -> inv/inv.sch
        f = cellpath.cell_file(d, *cs) if cs is not None else d / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
    _git(prj.path, "init", "-q")
    _git(prj.path, "remote", "add", "origin", "https://example.org/me/analog_ip.git")
    (prj.path / ".gitignore").write_text(".undine/\n")
    return store, prj, d


def _release(prj, version: str | None = None, tag: str | None = None) -> str:
    _git(prj.path, "add", "-A")
    _git(prj.path, "commit", "-qm", f"release {version or ''}")
    if tag:
        _git(prj.path, "tag", tag)
    return _git(prj.path, "rev-parse", "HEAD")


def _manifest(d: Path, text: str) -> None:
    (d / mf.MANIFEST).write_text(text)


def _basic(name="analog_ip", version="1.0.0", repository=None, more="") -> str:
    repo = f'repository = "{repository}"\n' if repository else ""
    return (f'[package]\nname = "{name}"\nversion = "{version}"\nlicense = "Apache-2.0"\n{repo}'
            f'[pdk]\nfamily = "sky130"\nvariants = ["sky130A"]\ncommits = ["{PDK_COMMIT}"]\n'
            f'built_with = "{PDK_COMMIT}"\n[exports]\ncells = ["inv"]\n[files]\ninclude = ["*/*.sch", "*/*.sym"]\n{more}')


# ------------------------------------------------------------------ pkg init


def test_init_writes_a_manifest_that_parses_and_names_the_project_pdk_commit(tmp_path, capsys):
    w = World(tmp_path)
    w.default()
    w.publish("bias_gen", "0.3.2", cells=["bias_gen_cell"])
    store, prj, d = _library(tmp_path, {"inv.sym": SYM, "comp.sym": SYM, "unit.sch": _sch(),
                                        "inv.sch": _sch("bias/bias_gen_cell/bias_gen_cell.sym", "devices/res.sym",
                                                        "sar/sar_cell/sar_cell.sym", "analog_ip/unit/unit.sym")})
    deps.add(prj, "bias", None, package="bias_gen", version="~0.3")
    _pin_pdk(prj)
    prj = store.get("p")
    prj.meta["libraries"]["sar"] = {"git": "https://example.org/sar.git", "rev": "v1.0.0"}
    prj.save()
    assert _cli(store, "init", str(d)) == 0
    out = capsys.readouterr().out
    m = mf.from_dir(d, "t")
    assert (m.name, str(m.version), m.license, m.repository) == ("analog_ip", "0.1.0", None,
                                                                 "https://example.org/me/analog_ip.git")
    assert m.exports == ("comp", "inv") and m.include == mf.DEFAULT_INCLUDE
    assert (m.pdk.family, m.pdk.variants, m.pdk.commits, m.pdk.built_with) == ("sky130", ("sky130A",), (PDK_COMMIT,),
                                                                              PDK_COMMIT)
    assert m.dependencies == {"bias": mf.IndexDep("bias", "bias_gen", "^0.3.2")}
    text = (d / mf.MANIFEST).read_text()
    assert "# sar: a git dependency (https://example.org/sar.git @ v1.0.0): a published package depends only" in text
    for said in ("wrote ", "name             analog_ip (the library's name)", "version          0.1.0",
                 "repository       https://example.org/me/analog_ip.git (git remote origin)",
                 "exports.cells    comp, inv (the cells that have a symbol)",
                 f"pdk              sky130 sky130A, built_with and commits {PDK_COMMIT}",
                 "dependencies.bias bias_gen ^0.3.2 (placed: bias_gen_cell)", "~ no license: publishing needs one"):
        assert said in out, out
    assert _cli(store, "init", "p/analog_ip") == 1
    assert "undine-package.toml exists: edit it, or give --force" in capsys.readouterr().out
    assert _cli(store, "init", "p/analog_ip", "--force", "--name", "ip2", "--version", "2.0.0", "--license",
                "MIT OR Apache-2.0", "--repository", "https://example.org/x.git") == 0
    out = capsys.readouterr().out
    m = mf.from_dir(d, "t")
    assert (m.name, str(m.version), m.license, m.repository) == ("ip2", "2.0.0", "MIT OR Apache-2.0",
                                                                 "https://example.org/x.git")
    assert "~ the schematics place the library's own cells as analog_ip/... (unit)" in out
    assert _cli(store, "init", str(d), "--force", "--license", "MIT and ISC") == 1
    assert "--license: 'MIT and ISC' is not an SPDX expression" in capsys.readouterr().out
    assert _cli(store, "init", str(d), "--force", "--name", "Bad-Name") == 1
    assert "'Bad-Name' is not a package name" in capsys.readouterr().out


def test_init_refuses_a_dependency_or_a_directory_that_is_no_library(tmp_path, capsys):
    w = World(tmp_path)
    w.default()
    w.publish("bias_gen", "0.3.2")
    store, prj, d = _library(tmp_path)
    deps.add(prj, "bias", None, package="bias_gen")
    assert _cli(store, "init", str(prj.path / deps.DEPS / "bias")) == 1
    assert "p/bias is a dependency installed from elsewhere" in capsys.readouterr().out
    assert _cli(store, "init", str(prj.path / "libs")) == 1
    assert "not a library of project p (its own libraries: analog_ip)" in capsys.readouterr().out
    assert _cli(store, "init", str(tmp_path)) == 1
    assert "no project.json in it or above it" in capsys.readouterr().out
    assert _cli(store, "init", "p/nope") == 1
    assert "project p has no library nope" in capsys.readouterr().out


# ------------------------------------------------------------------ tag and pack


def test_tag_name_v_version_in_a_repository_of_two_packages(tmp_path, capsys):
    store, prj, d = _library(tmp_path)
    _manifest(d, _basic(repository=str(prj.path)))
    _release(prj, tag="v1.0.0")
    src = pkgsource.locate(str(d), store)
    assert (src.top.resolve(), src.subdir) == (prj.path.resolve(), "libs/analog_ip")
    assert pkgsource.tag_of(src) == "v1.0.0"
    assert pkgsource.at_tag(src)[0] == "v1.0.0"
    other = prj.create_library("bias_gen").path
    cellpath.ensure_dir(other, "b").joinpath("b.sym").write_text(SYM)
    _manifest(other, '[package]\nname = "bias_gen"\nversion = "0.3.0"\n')
    _release(prj)
    src = pkgsource.locate(str(d), store)
    assert pkgsource.tag_of(src) == "analog_ip-v1.0.0"
    assert _cli(store, "pack", str(d)) == 1
    assert "p/analog_ip: no tag analog_ip-v1.0.0: tag the release commit (`git tag analog_ip-v1.0.0`)" in \
        capsys.readouterr().out
    _git(prj.path, "tag", "-a", "-m", "release", "analog_ip-v1.0.0")              # an annotated tag works too
    assert _cli(store, "pack", str(d)) == 0
    assert json.loads(capsys.readouterr().out)["vers"] == "1.0.0"
    assert pkgsource.tag_of(pkgsource.locate(str(other), store)) == "bias_gen-v0.3.0"


def test_pack_refuses_a_dirty_package_or_a_head_that_is_not_the_tag(tmp_path, capsys):
    store, prj, d = _library(tmp_path)
    _manifest(d, _basic(repository=str(prj.path)))
    assert _cli(store, "pack", str(d)) == 1
    assert "p/analog_ip: the repository has no commit yet" in capsys.readouterr().out
    _release(prj, tag="v1.0.0")
    (prj.path / "project.json").write_text((prj.path / "project.json").read_text() + "\n")   # outside: not looked at
    (prj.path / "notes.txt").write_text("x")
    assert _cli(store, "pack", str(d)) == 0
    capsys.readouterr()
    (d / "inv" / "inv.sym").write_text(SYM + "* edited\n")
    assert _cli(store, "pack", str(d)) == 1
    assert "uncommitted changes under libs/analog_ip: libs/analog_ip/inv/inv.sym: commit them" in capsys.readouterr().out
    _git(prj.path, "checkout", "--", "libs/analog_ip/inv/inv.sym")
    (d / "scratch.txt").write_text("x")                                      # untracked, not even in the include set
    assert _cli(store, "pack", str(d)) == 1
    assert "libs/analog_ip/scratch.txt" in capsys.readouterr().out
    (d / "scratch.txt").unlink()
    (d / "inv" / "inv.sym").write_text(SYM + "* fixed\n")
    _release(prj)
    assert _cli(store, "pack", str(d)) == 1
    assert "tag v1.0.0 is " in capsys.readouterr().out
    _manifest(d, _basic(version="1.0.1", repository=None))
    _release(prj, tag="v1.0.1")
    assert _cli(store, "pack", str(d)) == 1
    assert "package.repository: missing" in capsys.readouterr().out
    shutil.rmtree(prj.path / ".git")
    assert _cli(store, "pack", str(d)) == 1
    assert "is not in a git repository" in capsys.readouterr().out


def test_pack_prints_a_line_parse_line_accepts_with_the_tree_blob_tree_gives(tmp_path, capsys):
    w = World(tmp_path)
    w.default()
    other = World(tmp_path, "acme")
    store, prj, d = _library(tmp_path, {"inv.sch": _sch(), "inv.sym": SYM, "big.oas": "x" * 10, "README.md": "r"})
    prj.meta["indexes"] = {"acme": str(other.index)}
    prj.save()
    _manifest(d, _basic(repository=str(prj.path), more='[dependencies]\nsar = "^1.2"\n'
                                                       'tech = { version = "^2", index = "acme" }\n'))
    commit = _release(prj, tag="v1.0.0")
    report = tmp_path / "undine-check.json"
    report.write_bytes(b'{"format": 1}')
    url = "https://example.org/releases/download/v1.0.0/undine-check.json"
    assert _cli(store, "pack", str(d), "--check", str(report), "--check-url", url) == 0
    text = capsys.readouterr().out.strip()
    line = ix.parse_line(text, "pack", str(w.index))
    with cas.store_lock(shared=True):
        files = gitsrc.blob_tree(str(prj.path), commit, "libs/analog_ip", "include")
    assert (line.name, str(line.vers), line.git, line.subdir, line.commit) == ("analog_ip", "1.0.0", str(prj.path),
                                                                               "libs/analog_ip", commit)
    assert line.tree == cas.tree_hash(files) and set(files) == {"inv/inv.sch", "inv/inv.sym", mf.MANIFEST}
    assert line.size == sum((d / p).stat().st_size for p in files)
    assert line.pdk == {"family": "sky130", "variants": ["sky130A"], "commits": [PDK_COMMIT], "built_with": PDK_COMMIT}
    assert [(x.local, str(x.req), x.index) for x in line.deps] == [("sar", "^1.2", None),
                                                                     ("tech", "^2", str(other.index))]
    assert line.check == {"url": url, "sha256": hashlib.sha256(report.read_bytes()).hexdigest()}
    assert (line.exports, line.license, line.yanked) == (("inv",), "Apache-2.0", False)
    assert text == ix.line_text(line)
    assert _cli(store, "pack", str(d), "--index", "acme") == 0     # for acme: tech is acme's own, sar is acme's too
    line = ix.parse_line(capsys.readouterr().out.strip(), "pack")
    assert [(x.local, x.index) for x in line.deps] == [("sar", None), ("tech", None)]
    assert line.check is None
    assert _cli(store, "pack", str(d), "--check", str(report)) == 1
    assert "--check FILE and --check-url URL go together" in capsys.readouterr().out
    assert _cli(store, "pack", str(d), "--check", str(report), "--check-url", "http://x/r.json") == 1
    assert "not an https URL" in capsys.readouterr().out


# ------------------------------------------------------------------ the check report


def _report_of(prj, name="analog_ip", version="1.0.0") -> dict:
    return json.loads((prj.path / ".undine" / "check" / f"{name}-{version}" / checkreport.FILE).read_text())


def _problems(rep: dict, check: str) -> list[str]:
    return [p["message"] for p in rep["problems"] if p["check"] == check]


def test_report_verify_refuses_a_changed_byte_a_wrong_commit_or_tree_or_a_failing_report():
    line = ix.parse_line(json.dumps({"name": "analog_ip", "vers": "1.0.0", "git": "https://e.org/a.git",
                                     "commit": "c" * 40, "tree": "sha256:" + "d" * 64}), "x")
    rep = {"format": 1, "kind": "undine-check", "package": {"name": "analog_ip", "version": "1.0.0",
                                                            "commit": "c" * 40, "tree": "sha256:" + "d" * 64},
           "warnings": [], "problems": [], "passed": True}
    data = checkreport.dumps(rep)
    sha = hashlib.sha256(data).hexdigest()
    assert checkreport.verify(data, line, sha) == [] and checkreport.verify(data, line, None) == []
    changed = data.replace(b'"analog_ip"', b'"analog_iq"', 1)
    got = checkreport.verify(changed, line, sha)
    assert got[0].startswith("the report's SHA-256 is ") and "the report is for name 'analog_iq'" in got[1]
    for key, value, want in (("commit", "e" * 40, "c" * 40), ("tree", "sha256:" + "0" * 64, "sha256:" + "d" * 64),
                             ("version", "1.0.1", "1.0.0")):
        other = checkreport.dumps({**rep, "package": {**rep["package"], key: value}})
        assert checkreport.verify(other, line, None) == [f"the report is for {key} {value!r}, the line names "
                                                          f"{want!r}"]
    failing = checkreport.dumps({**rep, "passed": False, "problems": [{"check": "runs", "message": "not run"}]})
    assert checkreport.verify(failing, line, None) == ["the report does not pass: 1 problem(s), the first: not run"]
    lying = checkreport.dumps({**rep, "problems": [{"check": "x", "message": "y"}]})
    assert checkreport.verify(lying, line, None) == ["the report says it passes but lists problems"]
    assert "format is 2" in checkreport.verify(checkreport.dumps({**rep, "format": 2}), line, None)[0]
    assert "kind is 'x'" in checkreport.verify(checkreport.dumps({**rep, "kind": "x"}), line, None)[0]
    assert checkreport.verify(b"not json", line, None)[0].startswith("the report is not JSON")


def test_check_no_run_writes_the_report_under_the_project_bound_to_the_commit_and_tree(tmp_path, capsys):
    w = World(tmp_path)
    w.default()
    w.publish("bias_gen", "0.3.2", cells=["bias_gen_cell"])
    store, prj, d = _library(tmp_path, {"inv.sch": _sch("bias/bias_gen_cell/bias_gen_cell.sym", "devices/res.sym"),
                                        "inv.sym": SYM, "inv.oas": "oas", "unit_cap.oas": "oas"})
    deps.add(prj, "bias", None, package="bias_gen", version="~0.3")
    _pin_pdk(prj)
    _manifest(d, _basic(repository=str(prj.path), more=(
        '[dependencies]\nbias = { package = "bias_gen", version = "^0.3" }\n'
        '[checks]\ndrc = { deck = "sky130A_mr.drc", options = { density = false } }\n'
        'waive = [{ cell = "unit_cap", rules = ["m1.2"], reason = "abutment cell: clean once arrayed" }]\n'))
              .replace('include = ["*/*.sch", "*/*.sym"]', 'include = ["*/*.sch", "*/*.sym", "*/*.oas"]'))
    commit = _release(prj, tag="v1.0.0")
    assert _cli(store, "check", str(d), "--no-run") == 1                     # not run: it cannot pass
    out = capsys.readouterr().out
    rep = _report_of(prj)
    with cas.store_lock(shared=True):
        tree = cas.tree_hash(gitsrc.blob_tree(str(prj.path), commit, "libs/analog_ip", "include"))
    assert (rep["format"], rep["kind"], rep["passed"]) == (1, "undine-check", False)
    assert rep["package"] == {"name": "analog_ip", "version": "1.0.0", "repository": "<repository>",
                              "subdir": "libs/analog_ip", "tag": "v1.0.0", "commit": commit, "tree": tree}
    assert rep["runs"] == {"state": "not_run", "why": "--no-run"}
    assert (rep["semver"]["state"], rep["semver"]["passed"]) == ("first", True)       # semver needs no run
    assert [p["check"] for p in rep["problems"]] == ["runs"]
    assert rep["pdk"] == {"family": "sky130", "variants": ["sky130A"], "built_with": PDK_COMMIT,
                          "project": PDK_COMMIT}
    assert rep["license"] == {"expression": "Apache-2.0", "ok": True, "ids": ["Apache-2.0"]}
    assert rep["dependencies"] == [{"name": "bias", "package": "bias_gen", "req": "^0.3", "index": "<local index>",
                                    "resolved": "0.3.2"}]
    assert rep["publisher_project"] == {"name": "p", "lib": "analog_ip",
                                        "jobs_dir": ".undine/check/analog_ip-1.0.0/work/runs"}
    assert set(rep["cells"]) == {"inv", "unit_cap"}
    inv, cap = rep["cells"]["inv"], rep["cells"]["unit_cap"]
    assert (inv["exported"], inv["views"], inv["lvs"]["applies"], cap["exported"]) == (
        True, ["schematic", "symbol", "layout"], True, False)
    assert cap["drc"] == {"state": "not_run", "applies": True, "deck": "sky130A_mr.drc", "options": {"density": False},
                          "job": None, "reused": False, "total": None, "counted": None, "passed": False,
                          "violations": [], "checkers": [],
                          "waived": [{"rule": "m1.2", "reason": "abutment cell: clean once arrayed", "count": None,
                                      "counts": {}, "matched": None}]}
    assert (cap["generated"], cap["testbench"], cap["symbol"]["applies"], cap["specs"]["why"]) == (
        None, False, False, "not exported")
    assert cap["lvs"]["why"] == "no schematic" and inv["drc"]["waived"] == []
    assert rep["files"]["count"] == 5 and rep["files"]["over"] == []
    data = (prj.path / ".undine" / "check" / "analog_ip-1.0.0" / checkreport.FILE).read_bytes()
    assert str(tmp_path).encode() not in data and str(Path.home()).encode() + b"/" not in data
    assert f"wrote {prj.path / '.undine' / 'check' / 'analog_ip-1.0.0' / checkreport.FILE} (sha256 " \
           f"{hashlib.sha256(data).hexdigest()}): does not pass" in out
    assert "! runs: DRC, LVS, the symbol and netlist checks and the specs were not run (--no-run)" in out
    assert pkgsource.dirty(pkgsource.locate(str(d), store)) == []               # the report is outside the package
    line = ix.parse_line(json.dumps({"name": "analog_ip", "vers": "1.0.0", "git": str(prj.path), "commit": commit,
                                     "tree": tree}), "x")
    assert checkreport.verify(data, line, hashlib.sha256(data).hexdigest()) == [
        "the report does not pass: 1 problem(s), the first: DRC, LVS, the symbol and netlist checks and the specs "
        "were not run (--no-run): a report passes only with them"]
    out_file = tmp_path / "elsewhere.json"
    assert _cli(store, "check", str(d), "--no-run", "--offline", "--out", str(out_file)) == 1
    assert json.loads(out_file.read_text())["warnings"][0]["message"].startswith(
        "not checked (--offline) that <repository> serves v1.0.0")


def test_a_file_over_the_limit_and_a_git_dependency_are_problems(tmp_path, monkeypatch, capsys):
    store, prj, d = _library(tmp_path, {"inv.sch": _sch(), "inv.sym": SYM, "big.sch": _sch() + "* " + "x" * 2000})
    _manifest(d, _basic(repository=str(prj.path), more='[dependencies]\n'
                                                       'sar = { git = "https://example.org/sar.git", rev = "v1" }\n')
              .replace('license = "Apache-2.0"\n', 'license = "Apache 2.0"\n'))
    _release(prj, tag="v1.0.0")
    monkeypatch.setenv("UNDINE_PKG_FILE_MAX", "1000")
    assert _cli(store, "check", str(d), "--no-run") == 1
    rep = _report_of(prj)
    assert _problems(rep, "files") == [f"big/big.sch: {(d / 'big' / 'big.sch').stat().st_size} bytes, more than the 1000 a package "
                                       "file may have (UNDINE_PKG_FILE_MAX)"]
    assert rep["files"]["largest"]["path"] == "big/big.sch" and rep["files"]["limit"] == 1000
    assert _problems(rep, "dependencies") == ["sar is a git dependency: a published package depends only on packages "
                                              "from an index: publish it to one and name it by version"]
    assert _problems(rep, "license")[0].startswith("'Apache 2.0' is not an SPDX expression")
    assert rep["license"]["ok"] is False
    _manifest(d, _basic(version="1.0.1", repository=str(prj.path)).replace(PDK_COMMIT + '"\n[exports]',
                                                                           "1" * 40 + '"\n[exports]', 1)
              .replace(f'commits = ["{PDK_COMMIT}"]', f'commits = ["{"1" * 40}"]'))
    shutil.rmtree(d / "big")
    cellpath.ensure_dir(d, "lfs").joinpath("lfs.sch").write_text("version https://git-lfs.github.com/spec/v1\noid sha256:" + "0" * 64 + "\nsize 9\n")
    _release(prj, tag="v1.0.1")
    monkeypatch.delenv("UNDINE_PKG_FILE_MAX")
    assert _cli(store, "check", str(d), "--no-run") == 1
    rep = _report_of(prj, version="1.0.1")
    assert "lfs/lfs.sch is a Git LFS pointer, not the file" in _problems(rep, "files")[0]
    assert rep["package"]["tree"] is None and str(tmp_path) not in json.dumps(rep)
    assert _problems(rep, "pdk") == [f"the project's PDK is {PDK_COMMIT[:12]}, pdk.built_with is {'1' * 12}: check "
                                     "on the PDK the package names (set-pdk), or change built_with"]


def test_a_package_placing_an_undeclared_local_name_is_refused(tmp_path, capsys):
    w = World(tmp_path)
    w.default()
    repo, commit = w.package("bias_gen", "0.3.2", None, ["bias_gen_cell", "inner"],
                             pdk='[exports]\ncells = ["bias_gen_cell"]\n')
    with cas.store_lock(shared=True):
        gitsrc.fetch(str(repo), None, "v0.3.2")
        files = gitsrc.blob_tree(str(repo), commit, None, "include")
    w.append({"name": "bias_gen", "vers": "0.3.2", "git": str(repo), "commit": commit, "tree": cas.tree_hash(files),
              "exports": ["bias_gen_cell"]})
    store, prj, d = _library(tmp_path, {"inv.sym": SYM, "unit.sym": SYM,
                                        "inv.sch": _sch("bias/inner/inner.sym", "foo/x/x.sym",
                                                        "analog_ip/unit/unit.sym", "plain.sym",
                                                        "ip/unit/unit.sym")})
    deps.add(prj, "bias", None, package="bias_gen")
    _pin_pdk(prj)
    _manifest(d, _basic(name="ip", repository=str(prj.path),
                        more='[dependencies]\nbias = { package = "bias_gen", version = "^0.3" }\n'))
    _release(prj, tag="v1.0.0")
    assert _cli(store, "check", str(d), "--no-run") == 1
    rep = _report_of(prj, name="ip")
    names = _problems(rep, "local_names")
    assert names[0].startswith("the schematics place the library's own cells as analog_ip/... (unit in inv): a "
                               "consumer installs the package as ip")
    assert names[1].startswith("foo is placed (x in inv) but is neither the package, a declared dependency nor a "
                               "PDK library: add it to [dependencies]")
    assert "PDK is not installed here" in names[1] and len(names) == 2
    warned = {x["check"]: x["message"] for x in rep["warnings"]}
    assert warned["internal_cells"].startswith("places internal cells of bias: inner")
    assert warned["local_names"].startswith("symbols placed with no library part (plain in inv)")


def test_listing_lists_every_code_block_and_rtl_file_and_flags_the_refused(tmp_path):
    from undine.store import trust
    d = tmp_path / "lib"
    (d / "rtl" / "sub").mkdir(parents=True)
    code = ('.include models.spice\n.lib /etc/passwd tt\n.control\nshell ls\npre_osdi x.osdi\nrun\n.endc\n'
            '*# echo hi\n.include $PDK_ROOT/$PDK/libs.tech/ngspice/corners/tt.spice\n')
    cellpath.ensure_dir(d, "tb").joinpath("tb.sch").write_text(HEAD + "C {devices/code_shown.sym} 0 0 0 0 {name=s1 value=\"" + code + "\"}\n")
    cellpath.ensure_dir(d, "evil").joinpath("evil.sym").write_text("v {}\nK {type=subcircuit format=\"tcleval(@x)\"}\n")
    (d / "rtl" / "a.v").write_text('module a; initial $system("ls"); endmodule\n')
    (d / "rtl" / "sub" / "b.sv").write_text("module b; endmodule\n")
    pdk = tmp_path / "pdks" / "sky130A"
    pdk.mkdir(parents=True)
    got = trust.listing(d, allowed=[pdk], env={"PDK_ROOT": str(pdk.parent), "PDK": "sky130A"})
    rows = [(b["file"], b["kind"], b.get("path"), b["refused"]) for b in got["blocks"]]
    assert rows == [("evil/evil.sym", "tcl", None, True),
                    ("tb/tb.sch", "include", "models.spice", False), ("tb/tb.sch", "lib", "/etc/passwd", True),
                    ("tb/tb.sch", "control", None, True), ("tb/tb.sch", "control_line", None, True),
                    ("tb/tb.sch", "include", "$PDK_ROOT/$PDK/libs.tech/ngspice/corners/tt.spice", False)]
    control = next(b for b in got["blocks"] if b["kind"] == "control")
    assert control["commands"] == ["shell", "pre_osdi", "run"] and control["cell"] == "tb"
    assert control["where"] == "tb/tb.sch s1 value"
    assert got["rtl"] == [{"path": "rtl/a.v", "refused": True, "findings": [
                              {"kind": "rtl_system", "line": 1, "text": 'module a; initial $system("ls"); endmodule'}]},
                          {"path": "rtl/sub/b.sv", "refused": False, "findings": []}]
    bare = trust.listing(d)                                                   # no PDK: its path cannot be told
    assert [b["refused"] for b in bare["blocks"] if b.get("path", "").startswith("$PDK_ROOT")] == [True]


# ------------------------------------------------------------------ regressions (review of the first version)

OLD_TABLES = ('[checks]\nlvs = { deck = "x.lvs" }\nwaive = [{ cell = "missing", rules = ["r"] }]\n'
              '[renames]\n"9.0.0" = { a = "b" }\n')


def test_a_package_locked_with_old_checks_tables_still_installs_and_pkg_check_refuses_them(tmp_path, capsys):
    w = World(tmp_path)
    w.default()
    repo, commit = w.package("old_ip", "1.0.0", None, ["old_cell"], pdk=OLD_TABLES)
    with cas.store_lock(shared=True):                     # the consumer's path: blob_tree parses and checks files
        gitsrc.fetch(str(repo), None, "v1.0.0")
        files = gitsrc.blob_tree(str(repo), commit, None, "include")
    w.append({"name": "old_ip", "vers": "1.0.0", "git": str(repo), "commit": commit, "tree": cas.tree_hash(files)})
    w.publish("other", "0.1.0")
    store, prj, d = _library(tmp_path)
    deps.add(prj, "old_ip", None)
    deps.add(store.get("p"), "other", None)                                  # another add reads the locked manifest
    shutil.rmtree(prj.path / deps.DEPS)
    assert {x["name"]: x["action"] for x in deps.sync(store.get("p"))} == {"old_ip": "installed",
                                                                            "other": "installed"}
    assert store.get("p").libraries()["old_ip"].origin == "dep"
    _manifest(d, _basic(repository=str(prj.path), more=OLD_TABLES))
    _release(prj, tag="v1.0.0")
    assert _cli(store, "check", str(d), "--no-run") == 1
    assert "checks.lvs: unknown key" in capsys.readouterr().out
    assert _cli(store, "pack", str(d)) == 1
    assert "checks.lvs: unknown key" in capsys.readouterr().out


def test_a_valid_waiver_for_a_cell_the_tree_lacks_is_a_check_problem_and_refused_by_pack(tmp_path, capsys):
    store, prj, d = _library(tmp_path)
    _manifest(d, _basic(repository=str(prj.path), more='[checks]\nwaive = [{ cell = "gone", rules = ["m1.2"], '
                                                       'reason = "r" }]\n'))
    _release(prj, tag="v1.0.0")
    assert _cli(store, "check", str(d), "--no-run", "--offline") == 1
    assert _problems(_report_of(prj), "checks")[0].endswith("checks.waive[0].cell: gone is not a cell of the "
                                                             "package: a waiver names a cell the package's files "
                                                             "include (its own DRC run); fix the name or drop it")
    assert _cli(store, "pack", str(d)) == 1
    assert "gone is not a cell of the package" in capsys.readouterr().out


def test_init_force_replaces_a_manifest_that_does_not_read(tmp_path, capsys):
    store, prj, d = _library(tmp_path)
    _manifest(d, "[package\nthis is not TOML")
    assert _cli(store, "init", str(d)) == 1
    assert "undine-package.toml exists" in capsys.readouterr().out
    assert _cli(store, "init", str(d), "--force") == 0
    assert mf.from_dir(d, "t").name == "analog_ip"


def test_pack_refuses_a_manifest_that_gitignore_keeps_out_of_the_tag(tmp_path, capsys):
    store, prj, d = _library(tmp_path)
    (prj.path / ".gitignore").write_text(".undine/\nlibs/analog_ip/undine-package.toml\n")
    _manifest(d, _basic(repository=str(prj.path)))
    _release(prj, tag="v1.0.0")
    assert pkgsource.dirty(pkgsource.locate(str(d), store)) == []          # git status does not show it
    for cmd in (["pack", str(d)], ["check", str(d), "--no-run"]):
        assert _cli(store, *cmd) == 1
        assert "libs/analog_ip/undine-package.toml is not committed at v1.0.0 (is it matched by .gitignore?)" in \
            capsys.readouterr().out


def test_listing_reports_a_value_it_cannot_scan_as_unparsed_and_goes_on(tmp_path):
    from undine.store import trust
    d = tmp_path / "lib"
    d.mkdir()
    cellpath.ensure_dir(d, "a").joinpath("a.netlist.yaml").write_text(json.dumps({"instances": {"x1": {"props": {
        "value": ".include /a\x00b", "model": "file=/x\x00y"}}, "x2": {"props": {"value": ".include ok.spice"}}}}))
    got = trust.listing(d)
    rows = [(b["where"], b["kind"], b["refused"]) for b in got["blocks"]]
    assert ("a/a.netlist.yaml x1 value", "unparsed", True) in rows and ("a/a.netlist.yaml x2 value", "include", False) \
        in rows


def test_a_relative_root_does_not_scrub_names_from_the_report(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    store = ProjectStore(Path("."), {})
    prj = store.create("amp")
    assert not prj.path.is_absolute()
    deps.write_lock(prj.path, {**deps.read_lock(prj.path), "format": 2, "pdk": None})
    _pin_pdk(prj)
    d = prj.create_library("amp_lib").path
    cellpath.ensure_dir(d, "inv").joinpath("inv.sch").write_text(_sch())
    (d / "inv" / "inv.sym").write_text(SYM)
    _git(prj.path, "init", "-q")
    (prj.path / ".gitignore").write_text(".undine/\n")
    _manifest(d, _basic(name="amp_lib", repository=str(prj.path.resolve())))
    commit = _release(prj, tag="v1.0.0")
    assert _cli(store, "check", "amp/amp_lib", "--no-run") == 1
    data = (prj.path / ".undine" / "check" / "amp_lib-1.0.0" / checkreport.FILE).read_bytes()
    rep = json.loads(data)
    assert (rep["package"]["name"], rep["publisher_project"]) == ("amp_lib", {
        "name": "amp", "lib": "amp_lib", "jobs_dir": ".undine/check/amp_lib-1.0.0/work/runs"})
    assert rep["package"]["repository"] == "<repository>" and str(tmp_path).encode() not in data
    line = ix.parse_line(json.dumps({"name": "amp_lib", "vers": "1.0.0", "git": "https://e.org/a.git",
                                     "commit": commit, "tree": rep["package"]["tree"]}), "x")
    assert checkreport.verify(data, line, None) == ["the report does not pass: 1 problem(s), the first: DRC, LVS, "
                                                    "the symbol and netlist checks and the specs were not run "
                                                    "(--no-run): a report passes only with them"]


def test_an_index_url_with_a_password_or_a_local_path_is_not_published(tmp_path, capsys):
    store, prj, d = _library(tmp_path)
    prj.meta["indexes"] = {"acme": "https://user:s3cret-TOKEN@example.invalid/idx.git"}
    prj.save()
    _manifest(d, _basic(repository=str(prj.path), more='[dependencies]\n'
                                                       'tech = { version = "^1", index = "acme" }\n'
                                                       'loc = { version = "^1", index = "/srv/private/idx" }\n'))
    _release(prj, tag="v1.0.0")
    assert _cli(store, "check", str(d), "--no-run", "--offline") == 1
    data = (prj.path / ".undine" / "check" / "analog_ip-1.0.0" / checkreport.FILE).read_text()
    assert "s3cret-TOKEN" not in data and "user:" not in data and "/srv/private" not in data
    rep = json.loads(data)
    assert [x["index"] for x in rep["dependencies"]] == ["https://example.invalid/idx.git", "<local index>"]
    assert any("https://example.invalid/idx.git has no local copy" in p for p in _problems(rep, "dependencies"))
    assert checkreport.public_url("ssh://git:pw@host/x.git") == "ssh://host/x.git"
    # the git user alone is everyone's (publish._userinfo): kept, so the report's repository is the line's git
    assert checkreport.public_url("ssh://git@host/x.git") == "ssh://git@host/x.git"
    assert checkreport.public_url("https://git@github.com/o/r.git") == "https://git@github.com/o/r.git"
    assert checkreport.public_url("ssh://gitx@host/x.git") == "ssh://host/x.git"
    assert checkreport._scrub({"repository": "ssh://git@host/x.git", "m": "see ssh://me@host/x"}, []) == \
        {"repository": "ssh://git@host/x.git", "m": "see ssh://host/x"}
    from undine.store import publish, semvercheck
    assert not publish._userinfo("ssh://git@host/x.git") and publish._userinfo("ssh://me@host/x.git")
    assert semvercheck._same_repository("ssh://git@host/x.git", "ssh://host/x")
    assert checkreport.public_url("git@github.com:me/idx.git") == "git@github.com:me/idx.git"
    assert checkreport.public_url("file:///srv/idx") == "<local index>"


@pytest.mark.parametrize("flag, version", [("--skip-worktree", "2.0.0"), ("--skip-worktree", "1.0.0"),
                                           ("--assume-unchanged", "1.0.0")])
def test_pack_and_check_refuse_a_manifest_that_differs_from_the_committed_one(tmp_path, capsys, flag, version):
    store, prj, d = _library(tmp_path)
    _manifest(d, _basic(repository=str(prj.path)))
    _release(prj, tag="v1.0.0")
    rel = f"libs/analog_ip/{mf.MANIFEST}"
    _git(prj.path, "update-index", flag, rel)
    _manifest(d, _basic(version=version, repository=str(prj.path), more='[dependencies]\nsar = "^1.2"\n'))
    if version != "1.0.0":
        _git(prj.path, "commit", "--allow-empty", "-qm", "v2")
        _git(prj.path, "tag", f"v{version}")
    assert _git(prj.path, "status", "--porcelain", "--untracked-files=all") == ""      # git status sees nothing
    for cmd in (["pack", str(d)], ["check", str(d), "--no-run", "--offline"]):
        assert _cli(store, *cmd) == 1
        assert f"{rel} differs from the one committed at v{version}, though git status shows no change" in \
            capsys.readouterr().out
    assert not (prj.path / ".undine" / "check" / f"analog_ip-{version}").exists()


@pytest.mark.parametrize("raw", [".", "..", "~", "./i", "1"])
def test_a_short_relative_index_value_is_published_on_its_row_only(tmp_path, capsys, raw):
    store, prj, d = _library(tmp_path)
    _manifest(d, _basic(repository="https://example.org/me/analog_ip.git",
                        more=f'[dependencies]\nx = {{ index = "{raw}", package = "x_ip", version = "~1.2" }}\n'))
    _release(prj, tag="v1.0.0")
    assert _cli(store, "check", str(d), "--no-run", "--offline") == 1
    rep = _report_of(prj)
    assert (rep["package"]["version"], rep["package"]["tag"], rep["package"]["repository"]) == (
        "1.0.0", "v1.0.0", "https://example.org/me/analog_ip.git")
    assert rep["dependencies"][0]["req"] == "~1.2" and set(rep["cells"]) == {"inv", "unit"}
    assert rep["dependencies"][0]["index"] == ("1" if raw == "1" else "<local index>")
    assert "<local index>" not in json.dumps({k: v for k, v in rep.items() if k != "dependencies"})


# ------------------------------------------------------------------ pkg check runs (no tools: fakes and the pure parts)


def _done(**more) -> dict:
    return {"state": "done", "applies": True, "passed": True, **more}


def _na(why: str, **more) -> dict:
    return {"state": "not_run", "applies": False, "why": why, "passed": True, **more}


def _runner(rows, **more):
    """A stand-in for pkgcheck.run: every cell's rows from rows(cell, entry), the run done."""
    def fake(src, tree, cells, problems, opts):
        return {"state": "done", "started": "2026-11-28T00:00:00Z", "seconds": 1.0,
                "jobs_dir": ".undine/check/analog_ip-1.0.0/work/runs", "new": 3, "reused": 0,
                "parallel": {"layout": 1, "simulations": 1}, "timeout_s": 60.0,
                "pdk": {"id": "sky130A@8afc8346a57f", "commit": PDK_COMMIT, "state": "unverified"}, "deps": [],
                "cells": {c: rows(c, e) for c, e in cells.items()}, "problems": [], "warnings": [], "scratch": None,
                **more}
    return fake


def _clean(c: str, e: dict) -> dict:
    return {"symbol": _done(job="j1", reused=False, problems=[], warnings=[]), "netlist": _done(warnings=[]),
            "specs": _na("no specs in its intent", results=[])} if e["exported"] else {}


def test_check_without_no_run_names_the_pdk_it_lacks_and_does_not_pass(tmp_path, capsys):
    store, prj, d = _library(tmp_path)
    _manifest(d, _basic(repository=str(prj.path)))
    _release(prj, tag="v1.0.0")
    assert _cli(store, "check", str(d), "--offline") == 1
    out = capsys.readouterr().out
    rep = _report_of(prj)
    assert rep["runs"]["state"] == "not_run" and rep["passed"] is False
    assert "the PDK sky130A@8afc8346a57f is not installed here: `python -m undine pdk fetch p` installs it" in \
        rep["runs"]["why"] and _problems(rep, "runs") == [rep["runs"]["why"]]
    assert "later version of Undine" not in out and "! runs: the PDK sky130A@8afc8346a57f" in out


def test_a_clean_report_passes_with_the_runners_results_and_verifies_against_its_line(tmp_path, monkeypatch, capsys):
    from undine.checks import pkgcheck
    store, prj, d = _library(tmp_path)
    _manifest(d, _basic(repository=str(prj.path)))
    commit = _release(prj, tag="v1.0.0")
    monkeypatch.setattr(pkgcheck, "run", _runner(_clean))
    assert _cli(store, "check", str(d)) == 0
    out = capsys.readouterr().out
    path = prj.path / ".undine" / "check" / "analog_ip-1.0.0" / checkreport.FILE
    rep = json.loads(path.read_text())
    assert rep["passed"] is True and rep["problems"] == [] and rep["runs"]["state"] == "done"
    assert rep["runs"]["jobs_dir"] == ".undine/check/analog_ip-1.0.0/work/runs" and "scratch" not in rep["runs"]
    assert rep["cells"]["inv"]["symbol"]["job"] == "j1" and rep["cells"]["unit"]["testbench"] is True
    assert "  cell     inv   symbol ok  netlist ok  drc -  lvs -  specs -" in out
    assert "  runs     done: 3 new, 0 reused, jobs in .undine/check/analog_ip-1.0.0/work/runs" in out
    assert "): passes" in out
    url = "https://example.org/releases/download/v1.0.0/undine-check.json"
    assert _cli(store, "pack", str(d), "--check", str(path), "--check-url", url) == 0
    line = ix.parse_line(capsys.readouterr().out.strip(), "pack")
    data = path.read_bytes()
    assert line.commit == commit and checkreport.verify(data, line, hashlib.sha256(data).hexdigest()) == []


def test_waive_counts_a_rule_on_both_checkers_and_warns_of_one_that_matches_nothing():
    from undine.checks import pkgcheck
    results = [{"checker": "klayout", "deck": "sky130A_mr.drc", "categories": {"m1.1": 3, "m1.2": 0, "m2.1": 1}},
               {"checker": "magic", "deck": "magic drc(full)", "categories": {"met1.1": 2}}]
    known = {"klayout": {"m1.1", "m1.2", "m2.1"}}
    w = [mf.Waiver("bad", ("m1.1", "met1.1", "m2.9", "m1.2"), "abutment cell"), mf.Waiver("other", ("m2.1",), "x")]
    got = pkgcheck.waive(results, w, "bad", known)
    assert (got["total"], got["counted"]) == (6, 1) and got["violations"] == [
        {"checker": "klayout", "rule": "m2.1", "count": 1}]
    by = {x["rule"]: x for x in got["waived"]}
    assert by["m1.1"]["counts"] == {"klayout": 3} and by["met1.1"]["counts"] == {"magic": 2}
    assert by["m1.1"]["reason"] == "abutment cell" and by["m1.1"]["matched"] and not by["m2.9"]["matched"]
    assert got["unmatched"] == ["m2.9", "m1.2"]
    assert got["unmatched_why"]["m2.9"] == ("klayout: no such rule in sky130A_mr.drc; magic: not reported (0 hits or "
                                            "no such rule)")
    assert got["unmatched_why"]["m1.2"].startswith("klayout: 0; ")
    plain = pkgcheck.waive(results, [], "bad", known)
    assert plain["counted"] == 6 and [(v["rule"], v["count"]) for v in plain["violations"]] == [
        ("m1.1", 3), ("met1.1", 2), ("m2.1", 1)]


def test_a_spec_failing_at_one_corner_is_a_problem_and_a_cell_without_specs_is_not(tmp_path, monkeypatch, capsys):
    from undine.checks import pkgcheck
    store, prj, d = _library(tmp_path, {"inv.sch": _sch(), "inv.sym": SYM, "buf.sch": _sch(), "buf.sym": SYM})
    _manifest(d, _basic(repository=str(prj.path)).replace('cells = ["inv"]', 'cells = ["inv", "buf"]'))
    _release(prj, tag="v1.0.0")
    probes = [{"id": "s1", "measure": "v(g).final", "min": None, "max": 0.75, "lib": "analog_ip", "testbench": "tb"},
              {"id": "s2", "measure": "v(top).final", "min": 0.3, "max": None, "lib": "analog_ip", "testbench": "tb"}]
    summary = [{"id": "s1", "status": "not met", "worst": 0.8, "margin": -0.05, "worst_at": {"corner": "ss"},
                "points_met": "1/2"},
               {"id": "s2", "status": "met", "worst": 0.5, "margin": 0.2, "worst_at": {"corner": "tt"},
                "points_met": "2/2", "substitute": {"analog_ip/ctl": "analog_ip/ctl_model"}}]
    res = {"rows": [{"results": {"s1": {"job": "j1"}, "s2": {"job": "j1"}}}, {"results": {"s1": {"job": "j2"}}}]}
    entry = pkgcheck.spec_entry(probes, summary, res)
    assert entry["passed"] is False and entry["results"][0]["runs"] == ["j1", "j2"]
    assert entry["results"][0]["worst_at"] == {"corner": "ss"} and entry["results"][0]["points_met"] == "1/2"

    def rows(c, e):
        return {**_clean(c, e), **({"specs": entry} if c == "inv" else {})}
    monkeypatch.setattr(pkgcheck, "run", _runner(rows))
    assert _cli(store, "check", str(d), "--offline") == 1
    rep = _report_of(prj)
    assert [(p["check"], p.get("cell")) for p in rep["problems"]] == [("specs", "inv")]
    assert _problems(rep, "specs") == ["spec s1 (v(g).final) is not met: worst 0.8 at corner ss, 1/2 points met"]
    assert [w["message"] for w in rep["warnings"] if w["check"] == "specs"] == [
        "spec s2 was measured with stand-ins: analog_ip/ctl -> analog_ip/ctl_model"]
    assert rep["cells"]["buf"]["specs"] == _na("no specs in its intent", results=[])
    assert "specs 1/2 met" in capsys.readouterr().out


def test_the_passing_rule_reads_the_rows_not_the_runner(tmp_path, monkeypatch):
    """A runner that returns failing rows and no problem of its own still gives a report that does not pass: DRC
    violations not waived, a checker that failed, an LVS mismatch with its ERC findings, a symbol mismatch, a netlist
    error; and the views: an exported schematic without symbol (not a testbench) is a problem, a symbol without
    schematic and a layout-only cell warnings, a generated variant neither."""
    from undine.checks import pkgcheck
    store, prj, d = _library(tmp_path, {"inv.sch": _sch("devices/iopin.sym"), "inv.sym": SYM, "inv.oas": "o",
                                        "nosym.sch": _sch("devices/ipin.sym"), "model.sym": SYM, "pad.oas": "o",
                                        "var.oas": "o"})
    _manifest(d, _basic(repository=str(prj.path)).replace('[exports]\ncells = ["inv"]\n', "")
              .replace('include = ["*/*.sch", "*/*.sym"]', 'include = ["*/*.sch", "*/*.sym", "*/*.oas"]'))
    _release(prj, tag="v1.0.0")
    drc = _done(state="done", passed=False, total=5, counted=4, deck="sky130A_mr.drc", options={}, job="k1",
                waived=[], violations=[{"checker": "klayout", "rule": "m1.2", "count": 3},
                                       {"checker": "klayout", "rule": "li.1", "count": 1}],
                checkers=[{"checker": "klayout", "deck": "sky130A_mr.drc", "state": "done", "job": "k1",
                           "counted": 4, "total": 5, "passed": False},
                          {"checker": "magic", "deck": "magic drc(full)", "state": "error", "job": "g1",
                           "error": "the run ended failed (job g1)"}])
    lvs = _done(passed=False, match=False, job="l1", deck="sky130A.lvs", errors=["pin A is not on the layout"],
                circuits_bad=1, warnings=["ERC: 1 body tap abuts a source / drain of another net: x"])

    def rows(c, e):
        if c == "var":
            return {"generated": True, "exported": False, **{k: _na("a PCell variant") for k in checkreport.CHECKS}}
        if c == "inv":
            return {"generated": False, "symbol": _done(passed=False, problems=[{"code": "order", "message":
                                                                                  "pins in another order"}]),
                    "netlist": {"state": "error", "applies": True, "passed": False, "error": "no symbol x.sym"},
                    "drc": drc, "lvs": lvs, "specs": _na("no specs in its intent", results=[])}
        clean = _done(total=0, counted=0, waived=[], violations=[], checkers=[
            {"checker": "klayout", "state": "done", "counted": 0, "total": 0, "passed": True}])
        return {"generated": False, "netlist": _done(warnings=[]), "specs": _na("no specs in its intent", results=[]),
                **({"drc": clean} if "layout" in e["views"] else {})}
    monkeypatch.setattr(pkgcheck, "run", _runner(rows))
    assert _cli(store, "check", str(d), "--offline") == 1
    rep = _report_of(prj)
    got = [(p["check"], p.get("cell"), p["message"]) for p in rep["problems"]]
    assert ("symbol", "nosym", "exported with a schematic but no symbol: a consumer cannot place it: draw its symbol "
            "(sync_symbol makes one from the ports), or leave it out of [exports]") in got
    assert ("symbol", "inv", "the symbol does not match the schematic: pins in another order") in got
    assert ("netlist", "inv", "no symbol x.sym") in got
    assert ("drc", "inv", "magic (magic drc(full)): the run ended failed (job g1)") in got
    assert ("drc", "inv", "4 violation(s) not waived: klayout m1.2 x3, klayout li.1 x1") in got
    assert ("lvs", "inv", "the layout does not match the schematic: pin A is not on the layout (job l1)") in got
    assert len(got) == 6, got
    warned = {(w["check"], w.get("cell")): w["message"] for w in rep["warnings"]}
    assert warned[("symbol", "model")].startswith("exported with a symbol but no schematic")
    assert warned[("symbol", "pad")] == "no symbol: consumers can place it in a layout only"
    assert warned[("lvs", "inv")].startswith("ERC: 1 body tap") and ("symbol", "var") not in warned
    assert rep["cells"]["var"]["exported"] is False and rep["cells"]["var"]["generated"] is True


def test_a_runs_problem_and_an_incomplete_run_fail_and_a_newer_dependency_is_said(tmp_path, monkeypatch):
    from undine.checks import pkgcheck
    store, prj, d = _library(tmp_path)
    _manifest(d, _basic(repository=str(prj.path)))
    _release(prj, tag="v1.0.0")
    monkeypatch.setattr(pkgcheck, "run", _runner(_clean, state="incomplete", why="pkg check --timeout (1 s) was "
                                                 "reached: drc inv", problems=[{"check": "pdk", "message": "x"}]))
    assert _cli(store, "check", str(d), "--offline") == 1
    rep = _report_of(prj)
    assert _problems(rep, "pdk") == ["x"] and _problems(rep, "runs") == [
        "the runs did not all finish (pkg check --timeout (1 s) was reached: drc inv): run pkg check again (finished "
        "runs are reused)"]


def test_ctrl_c_stops_the_runs_and_writes_no_report(tmp_path, monkeypatch, capsys):
    from undine.checks import pkgcheck
    store, prj, d = _library(tmp_path)
    _manifest(d, _basic(repository=str(prj.path)))
    _release(prj, tag="v1.0.0")

    def interrupted(*a):
        raise KeyboardInterrupt
    monkeypatch.setattr(pkgcheck, "run", interrupted)
    assert _cli(store, "check", str(d), "--offline") == 130
    assert "interrupted: the runs were stopped; no report written" in capsys.readouterr().out
    assert not (prj.path / ".undine" / "check" / "analog_ip-1.0.0" / checkreport.FILE).exists()


def test_two_checks_of_one_package_at_once_the_second_is_refused(tmp_path, monkeypatch, capsys):
    from undine.checks import pkgcheck
    store, prj, d = _library(tmp_path)
    _manifest(d, _basic(repository=str(prj.path)))
    _release(prj, tag="v1.0.0")
    monkeypatch.setattr(pkgcheck, "run", _runner(_clean))
    check = prj.path / ".undine" / "check" / "analog_ip-1.0.0"
    with pkgcheck.exclusive(check, "analog_ip 1.0.0"):
        assert _cli(store, "check", str(d), "--offline") == 1
        assert f"error: another pkg check of analog_ip 1.0.0 is running ({check}): wait for it to end" in \
            capsys.readouterr().out
        assert _cli(store, "check", str(d), "--offline", "--no-run") == 1    # --no-run runs nothing: not held
        assert "does not pass" in capsys.readouterr().out
    assert _cli(store, "check", str(d), "--offline") == 0


def _victim(tmp_path: Path) -> Path:
    v = tmp_path / "victim"
    (v / "important").mkdir(parents=True)
    (v / "important" / "f").write_text("keep")
    (v / "runs.txt").write_text("keep")
    return v


def _untouched(v: Path) -> bool:
    return sorted(p.relative_to(v).as_posix() for p in v.rglob("*")) == ["important", "important/f", "runs.txt"]


def test_a_link_where_pkg_check_writes_is_refused_and_what_it_points_to_is_untouched(tmp_path, monkeypatch, capsys):
    from undine.checks import pkgcheck
    store, prj, d = _library(tmp_path)
    _manifest(d, _basic(repository=str(prj.path)))
    commit = _release(prj, tag="v1.0.0")
    monkeypatch.setattr(pkgcheck, "run", _runner(_clean))
    v = _victim(tmp_path)
    undine = prj.path / ".undine"
    undine.mkdir(exist_ok=True)
    # .undine/check, then the version's directory, a link: refused before the lock, the runs or the report
    for link in (undine / "check", undine / "check" / "analog_ip-1.0.0"):
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(v, target_is_directory=True)
        for argv in (("--offline",), ("--offline", "--no-run")):
            assert _cli(store, "check", str(d), *argv) == 1
            out = capsys.readouterr().out
            assert f"error: {link.relative_to(prj.path).as_posix()} is a link or not a directory" in out, out
            assert "nothing was changed" in out and _untouched(v)
        link.unlink()
    # work/ a link: the scratch lists and removes nothing in it
    src = pkgsource.locate(str(d), store)
    tree = pkgsource.tree(str(src.top), commit, src.subdir, "v1.0.0")
    check = pkgcheck.check_dir_of(src)
    check.mkdir(parents=True)
    (check / "work").symlink_to(v, target_is_directory=True)
    with pytest.raises(pkgcheck.ScratchError) as e:
        pkgcheck.scratch(src, tree, check, offline=True)
    assert e.value.check == "runs" and ".undine/check/analog_ip-1.0.0/work is a link" in str(e.value)
    assert _untouched(v)
    (check / "work").unlink()
    (check / "work").mkdir()
    (check / "work" / "runs").symlink_to(v, target_is_directory=True)
    with pytest.raises(pkgcheck.ScratchError):
        pkgcheck.scratch(src, tree, check, offline=True)
    assert _untouched(v)
    (check / "work" / "runs").unlink()
    # the lock file a link: not followed
    (check / pkgcheck.LOCKFILE).symlink_to(v / "lockfile")
    assert _cli(store, "check", str(d), "--offline") == 1
    assert "cannot be opened" in capsys.readouterr().out and _untouched(v)
    (check / pkgcheck.LOCKFILE).unlink()
    assert _cli(store, "check", str(d), "--offline") == 0 and _untouched(v)


def test_the_scratch_project_is_the_tree_at_the_tag_not_the_working_copy(tmp_path):
    from undine.checks import pkgcheck
    store, prj, d = _library(tmp_path, {"inv.sch": _sch(), "inv.sym": SYM, "unit.sch": _sch(), "notes.txt": "n",
                                        "ignored.sch": _sch()})
    (prj.path / ".gitignore").write_text(".undine/\nlibs/analog_ip/ignored/\n")
    _manifest(d, _basic(repository=str(prj.path)))
    commit = _release(prj, tag="v1.0.0")
    src = pkgsource.locate(str(d), store)
    tree = pkgsource.tree(str(src.top), commit, src.subdir, "v1.0.0")
    check = pkgcheck.check_dir_of(src)
    (check / "work" / "runs" / "20261128-1").mkdir(parents=True)
    (check / "work" / "runs" / "20261128-1" / "status.json").write_text("{}")
    (check / "work" / "stale.txt").write_text("from an earlier check")
    (d / "inv" / "inv.sym").write_text(SYM + "* edited, not committed\n")
    (check / "work" / "libs" / "analog_ip" / "old").mkdir(parents=True)
    (check / "work" / "libs" / "analog_ip" / "old" / "old.sym").write_text(SYM)
    sc = pkgcheck.scratch(src, tree, check, offline=True)
    lib = sc.path / "libs" / "analog_ip"
    assert sc.lib_path == lib
    assert (sc.path, sc.lib, sc.deps) == (check / "work", "analog_ip", [])
    assert {p.relative_to(lib).as_posix() for p in lib.rglob("*") if p.is_file()} == set(tree.files)
    assert not (lib / "notes.txt").exists() and not (lib / "ignored").exists()
    for rel, (_, hx) in tree.files.items():
        f = lib / rel
        assert hashlib.sha256(f.read_bytes()).hexdigest() == hx and f.stat().st_nlink == 1
    assert (lib / "inv" / "inv.sym").read_text() == SYM
    meta = json.loads((sc.path / "project.json").read_text())
    assert meta["name"] == "work" and meta["libraries"] == {"analog_ip": "libs/analog_ip"}
    assert not (check / "work" / "stale.txt").exists()
    pkgcheck.scratch(src, tree, check, offline=True)                        # again: the runs stay
    assert (check / "work" / "runs" / "20261128-1" / "status.json").read_text() == "{}"


def test_the_scratch_installs_the_dependency_versions_the_project_locks_from_the_store(tmp_path, monkeypatch):
    from undine.checks import pkgcheck
    w = World(tmp_path)
    w.default()
    w.publish("bias_gen", "0.3.2", cells=["bias_gen_cell"])
    store, prj, d = _library(tmp_path, {"inv.sch": _sch("bias/bias_gen_cell/bias_gen_cell.sym"), "inv.sym": SYM})
    deps.add(prj, "bias", None, package="bias_gen", version="~0.3")
    _pin_pdk(prj)
    w.publish("bias_gen", "0.3.5", cells=["bias_gen_cell"])                  # newer: the index's, not the lock's
    _manifest(d, _basic(repository=str(prj.path), more='[dependencies]\n'
                                                       'bias = { package = "bias_gen", version = "^0.3" }\n'))
    commit = _release(prj, tag="v1.0.0")
    src = pkgsource.locate(str(d), store)
    tree = pkgsource.tree(str(src.top), commit, src.subdir, "v1.0.0")

    def no_fetch(*a, **k):
        raise AssertionError("the scratch fetched")
    monkeypatch.setattr(gitsrc, "fetch", no_fetch)
    sc = pkgcheck.scratch(src, tree, pkgcheck.check_dir_of(src), offline=True)
    locked = deps.read_lock(prj.path)["libraries"]["bias"]
    assert deps.read_lock(sc.path)["libraries"] == {"bias": locked}
    assert sc.deps == [{"name": "bias", "package": "bias_gen", "version": "0.3.2", "tree": locked["tree"]}]
    assert (sc.path / ".undine" / "deps" / "bias" / "bias_gen_cell" / "bias_gen_cell.sym").is_file()
    assert json.loads((sc.path / "project.json").read_text())["libraries"]["bias"] == \
        store.get("p").library_specs()["bias"]
    _manifest(d, _basic(repository=str(prj.path), more='[dependencies]\n'
                                                       'bias = { package = "bias_gen", version = "^0.4" }\n'))
    src = pkgsource.locate(str(d), store)
    with pytest.raises(pkgcheck.ScratchError) as e:
        pkgcheck.scratch(src, tree, pkgcheck.check_dir_of(src), offline=True)
    assert e.value.check == "dependencies" and "bias: the project locks no version that the manifest's requirement " \
        "accepts from its index, and --offline fetches none: run `python -m undine pkg update p`" in str(e.value)


def test_the_report_holds_no_store_pdk_or_environment_path(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace

    from undine.checks import pkgcheck
    from undine.home import store_root
    store, prj, d = _library(tmp_path)
    _manifest(d, _basic(repository=str(prj.path)))
    _release(prj, tag="v1.0.0")
    obj = store_root() / "objects" / "ab" / "cdef"
    monkeypatch.setattr(pkgcheck, "run", _runner(_clean, warnings=[{"check": "x", "message": f"read {obj} once"}]))
    assert _cli(store, "check", str(d), "--offline") == 0
    rep = _report_of(prj)
    assert [w["message"] for w in rep["warnings"] if w["check"] == "x"] == ["read <store>/objects/ab/cdef once"]
    pdk = SimpleNamespace(root=tmp_path / "pdks" / "sky130A")
    subs = checkreport._path_subs(SimpleNamespace(top=None, prj=SimpleNamespace(path=prj.path, pdk=pdk)))
    text = checkreport._scrub(f"{tmp_path / 'pdks'}/sky130A/libs.tech/magic/sky130A.tech and {sys.prefix}/bin/magic",
                              subs)
    assert text.startswith("<pdk root>/sky130A/libs.tech/magic/sky130A.tech and ")
    assert text.endswith(("<undine env>/bin/magic", f"{sys.prefix}/bin/magic"))


def test_a_headless_server_takes_no_job_root(tmp_path):
    from undine.server.api import Server
    from undine.simulation import sim
    srv = Server(tmp_path, {}, [], llm_policy="none", job_root=False)
    try:
        assert srv.jobs.root is None and not (tmp_path / sim.LOCK).exists()
        other = Server(tmp_path, {}, [], llm_policy="none")
        try:
            assert other.jobs.owner is True
        finally:
            other.jobs.shutdown()
    finally:
        srv.jobs.shutdown(stop_jobs=True)


def test_options_read_the_environment_when_made(monkeypatch):
    from undine.checks import pkgcheck
    monkeypatch.setenv(pkgcheck.JOBS_ENV, "3")
    monkeypatch.setenv(pkgcheck.TIMEOUT_ENV, "90")
    o = pkgcheck.Options()
    assert (o.jobs, o.timeout_s) == (3, 90.0)
    monkeypatch.setenv(pkgcheck.JOBS_ENV, "none")
    monkeypatch.setenv(pkgcheck.TIMEOUT_ENV, "-1")
    assert pkgcheck.Options().timeout_s == pkgcheck.TIMEOUT_S and pkgcheck.Options().jobs >= 1


def test_an_intent_whose_specs_are_not_published_is_a_problem(tmp_path, capsys):
    spec = ("version: 1\nitems:\n- id: s1\n  kind: spec\n  text: gain\n  spec: {measure: gain, min: 10, "
            "testbench: analog_ip/tb_inv}\n")
    store, prj, d = _library(tmp_path, {"inv.sch": _sch(), "inv.sym": SYM, "inv.intent.yaml": spec,
                                        "tb_inv.sch": _sch("devices/vsource.sym")})
    _manifest(d, _basic(repository=str(prj.path)))
    _release(prj, tag="v1.0.0")
    assert _cli(store, "check", str(d), "--no-run", "--offline") == 1
    rep = _report_of(prj)
    assert _problems(rep, "specs") == ["its intent has specs (s1) the published files lack: inv/inv.intent.yaml is "
                                       "not in [files].include; add */*.intent.yaml to it (a spec is the contract)"]
    _manifest(d, _basic(version="1.0.1", repository=str(prj.path)).replace(
        'include = ["*/*.sch", "*/*.sym"]', 'include = ["*/*.sch", "*/*.sym", "*/*.intent.yaml"]').replace(
        'cells = ["inv"]', 'cells = ["inv", "tb_inv"]'))
    _release(prj, tag="v1.0.1")
    assert _cli(store, "check", str(d), "--no-run", "--offline") == 1
    rep = _report_of(prj, version="1.0.1")
    assert _problems(rep, "specs") == [] and rep["cells"]["tb_inv"]["testbench"] is True
    assert rep["cells"]["tb_inv"]["symbol"]["why"] == "a testbench: no symbol needed"
    assert not [p for p in rep["problems"] if p.get("cell") == "tb_inv"]


def test_a_run_the_trust_gate_refuses_is_its_rows_error_naming_how_to_trust(tmp_path):
    from types import SimpleNamespace

    from undine.checks import pkgcheck
    from undine.store import trust
    r = object.__new__(pkgcheck._Run)
    r.src, r.opts = SimpleNamespace(prj=SimpleNamespace(name="p")), pkgcheck.Options(jobs=1, timeout_s=10)

    def refused():
        raise trust.UntrustedContent("bias_gen 0.3.2 (bias): bias/x.sch reads /etc/models.spice", name="bias",
                                     package="bias_gen", key="bias_gen@0.3.2", cell="bias/x", findings=[])
    s = {"cell": "inv", "kind": "lvs", "checker": "klayout", "deck": "sky130.lvs", "prepare": refused}
    r.launch(s)
    assert "job" not in s and s["error"] == ("bias_gen 0.3.2 (bias): bias/x.sch reads /etc/models.spice (trust it in "
                                             "the project with `python -m undine lib trust p bias`, or drop the "
                                             "dependency)")
    assert r.lvs_row(s)["state"] == "error" and r.lvs_row(s)["error"] == s["error"]


def test_a_package_named_runs_gets_no_files_of_the_jobs_directory(tmp_path):
    from undine.checks import pkgcheck
    store, prj, d = _library(tmp_path, {"inv.sch": _sch(), "inv.sym": SYM}, lib="runs")
    _manifest(d, _basic(name="runs", repository=str(prj.path)))
    commit = _release(prj, tag="v1.0.0")
    src = pkgsource.locate(str(d), store)
    tree = pkgsource.tree(str(src.top), commit, src.subdir, "v1.0.0")
    check = pkgcheck.check_dir_of(src)
    (check / "work" / "runs").mkdir(parents=True)
    (check / "work" / "runs" / "amp.sym").write_text(SYM)                # what an earlier check left there
    sc = pkgcheck.scratch(src, tree, check, offline=True)
    assert sc.lib_path == check / "work" / "libs" / "runs"
    assert {p.relative_to(sc.lib_path).as_posix() for p in sc.lib_path.rglob("*") if p.is_file()} == set(tree.files)
    from undine.store.project import Project
    assert Project(sc.path, {}).library("runs").path == sc.lib_path


def test_the_scratch_installs_a_dependencys_dependency_the_project_also_declares(tmp_path, monkeypatch):
    from undine.checks import pkgcheck
    w = World(tmp_path)
    w.default()
    w.publish("sar_common", "1.0.0")
    w.publish("bias_gen", "0.3.2", [{"name": "sar_common", "req": "^1.0"}], cells=["bias_gen_cell"])
    store, prj, d = _library(tmp_path, {"inv.sch": _sch("bias/bias_gen_cell/bias_gen_cell.sym"), "inv.sym": SYM})
    deps.add(prj, "sar_common", None, package="sar_common", version="^1.0")
    deps.add(prj, "bias", None, package="bias_gen", version="~0.3")
    _pin_pdk(prj)
    assert "sar_common" in deps.read_lock(prj.path)["libraries"]               # declared directly, not a package row
    _manifest(d, _basic(repository=str(prj.path), more='[dependencies]\n'
                                                       'bias = { package = "bias_gen", version = "^0.3" }\n'))
    commit = _release(prj, tag="v1.0.0")
    src = pkgsource.locate(str(d), store)
    tree = pkgsource.tree(str(src.top), commit, src.subdir, "v1.0.0")

    def no_fetch(*a, **k):
        raise AssertionError("the scratch fetched")
    monkeypatch.setattr(gitsrc, "fetch", no_fetch)
    sc = pkgcheck.scratch(src, tree, pkgcheck.check_dir_of(src), offline=True)
    lock = deps.read_lock(sc.path)
    assert set(lock["libraries"]) == {"bias"} and set(lock["packages"]) == {"sar_common"}
    assert lock["packages"]["sar_common"]["names"] == ["sar_common"]
    assert lock["packages"]["sar_common"]["tree"] == deps.read_lock(prj.path)["libraries"]["sar_common"]["tree"]
    assert (sc.path / ".undine" / "deps" / "bias" / "bias_gen_cell" / "bias_gen_cell.sym").is_file()
    assert (sc.path / ".undine" / "deps" / "sar_common").is_dir()
    assert [x["name"] for x in sc.deps] == ["bias"]


def _layouts(d: Path, meta: list[str], plain: list[str]) -> None:
    """<cell>.oas files in library directory d: the cells of `meta` with a generated PCell's meta information."""
    import klayout.db as kdb

    from undine.layouts import layoutstore, sdl
    ly = kdb.Layout()
    ly.dbu = 0.001
    for name in [*meta, *plain]:
        c = ly.create_cell(name)
        c.shapes(ly.layer(68, 20)).insert(kdb.Box(0, 0, 1000, 1000))
        if name in meta:
            c.add_meta_info(kdb.LayoutMetaInfo(sdl.PCELL_META, "{'pcell': 'mim_cap'}", None, True))
    layoutstore.write(d, ly, {})


def test_a_generated_layout_with_other_views_or_exported_is_checked_and_no_run_knows_the_variants(tmp_path):
    pytest.importorskip("klayout.db")
    from types import SimpleNamespace

    from undine.checks import pkgcheck
    store, prj, d = _library(tmp_path, {"mimcap.sch": _sch("devices/iopin.sym"), "mimcap.sym": SYM})
    _layouts(d, ["var", "mimcap"], ["pad"])
    _manifest(d, _basic(repository=str(prj.path)).replace('[exports]\ncells = ["inv"]\n', "")
              .replace('include = ["*/*.sch", "*/*.sym"]', 'include = ["*/*.sch", "*/*.sym", "*/*.oas"]'))
    _release(prj, tag="v1.0.0")
    assert _cli(store, "check", str(d), "--no-run", "--offline") == 1
    rep = _report_of(prj)
    var, mim, pad = rep["cells"]["var"], rep["cells"]["mimcap"], rep["cells"]["pad"]
    assert var["generated"] is True and var["exported"] is False and var["drc"]["applies"] is False
    assert mim["generated"] is False and mim["exported"] is True and mim["drc"]["applies"] is True
    assert pad["generated"] is False
    warned = {(w["check"], w.get("cell")) for w in rep["warnings"]}
    assert ("symbol", "pad") in warned and ("symbol", "var") not in warned
    # the runs: the variant is left to the cells that place it, the generated layout with a schematic is checked
    import klayout.db as kdb

    from undine.layouts import layoutstore
    ly = kdb.Layout()
    layoutstore.read(d, ly)
    r = object.__new__(pkgcheck._Run)
    r.m, r.warnings = mf.from_dir(d, "test"), []
    r.cells = {c: {"views": e["views"]} for c, e in rep["cells"].items()}
    r.sc = pkgcheck.Scratch(prj.path.parent, "p", prj.path, "analog_ip", [])
    assert r.sc.lib_path == d
    r.srv = SimpleNamespace(db=lambda *a: SimpleNamespace(lock=__import__("threading").Lock(), layout=ly))
    todo, gen = r.layouts()
    assert gen == {"var": checkreport.GENERATED_WHY} and sorted(todo) == ["mimcap", "pad"]
    named = mf.from_dir(d, "test")
    r.m = SimpleNamespace(exports=("var", "mimcap"), checks=named.checks)
    todo, gen = r.layouts()
    assert gen == {} and sorted(todo) == ["mimcap", "pad", "var"]


def _hierarchy(d: Path, parents: dict[str, list[str]], meta: tuple[str, ...] = ()) -> None:
    """<cell>.oas files in library directory d: each cell of `parents` a box, placing the cells it lists; the cells of
    `meta` with a generated PCell's meta information."""
    import klayout.db as kdb

    from undine.layouts import layoutstore, sdl
    ly = kdb.Layout()
    ly.dbu = 0.001
    names = list(dict.fromkeys([*parents, *(k for v in parents.values() for k in v)]))
    made = {n: ly.create_cell(n) for n in names}
    for n, c in made.items():
        c.shapes(ly.layer(68, 20)).insert(kdb.Box(0, 0, 1000, 1000))
        if n in meta:
            c.add_meta_info(kdb.LayoutMetaInfo(sdl.PCELL_META, "{'pcell': 'mim_cap'}", None, True))
    for n, kids in parents.items():
        for i, k in enumerate(kids):
            made[n].insert(kdb.CellInstArray(made[k].cell_index(), kdb.Trans(kdb.Vector(2000 * (i + 1), 0))))
    layoutstore.write(d, ly, {})


def test_a_layout_only_cell_another_cell_places_is_checked_inside_it_and_no_run_knows_it(tmp_path, capsys):
    """A hardened macro's standard cells (one .oas per cell): a layout-only cell another layout cell of the package
    places is checked inside it, not alone, nested too, and not exported without [exports]; a layout-only top and a
    cell with a schematic are checked alone; with [exports] naming one, that one is checked alone."""
    pytest.importorskip("klayout.db")
    from types import SimpleNamespace

    from undine.checks import pkgcheck
    store, prj, d = _library(tmp_path, {"mac.sch": _sch("devices/iopin.sym"), "mac.sym": SYM})
    _hierarchy(d, {"mac": ["sc_inv", "sc_tap"], "sc_inv": ["sc_leaf"], "lone": []})
    _manifest(d, _basic(repository=str(prj.path)).replace('[exports]\ncells = ["inv"]\n', "")
              .replace('include = ["*/*.sch", "*/*.sym"]', 'include = ["*/*.sch", "*/*.sym", "*/*.oas"]'))
    _release(prj, tag="v1.0.0")
    assert _cli(store, "check", str(d), "--no-run", "--offline") == 1
    rep = _report_of(prj)
    cells = rep["cells"]
    for c in ("sc_inv", "sc_tap", "sc_leaf"):
        e = cells[c]
        assert (e["placed"], e["generated"], e["exported"]) == (True, False, False), (c, e)
        assert all(e[k]["applies"] is False and e[k]["why"] == checkreport.PLACED_WHY for k in checkreport.CHECKS)
    for c in ("mac", "lone"):
        assert cells[c]["placed"] is False and cells[c]["exported"] is True and cells[c]["drc"]["applies"] is True
    assert cells["mac"]["lvs"]["applies"] is True
    warned = {(w["check"], w.get("cell")) for w in rep["warnings"]}
    assert ("symbol", "lone") in warned and not {("symbol", c) for c in ("sc_inv", "sc_tap", "sc_leaf")} & warned
    assert pkgcli._cell_line(cells["sc_inv"]) == "a layout cell another cell places: checked where it is placed"
    body = checkreport.summary(rep, {"url": "https://example.org/undine-check.json", "sha256": "0" * 64})
    assert "| `sc_inv` | - | a layout cell another cell places: checked where it is placed |" in body
    # the runs take the same rule: the placed cells left to their parents, the tops checked alone
    import klayout.db as kdb

    from undine.layouts import layoutstore
    ly = kdb.Layout()
    layoutstore.read(d, ly)
    r = object.__new__(pkgcheck._Run)
    r.m, r.warnings = mf.from_dir(d, "test"), []
    r.cells = {c: {"views": e["views"]} for c, e in cells.items()}
    r.sc = pkgcheck.Scratch(prj.path.parent, "p", prj.path, "analog_ip", [])
    r.srv = SimpleNamespace(db=lambda *a: SimpleNamespace(lock=__import__("threading").Lock(), layout=ly))
    todo, inside = r.layouts()
    assert sorted(todo) == ["lone", "mac"] and inside == dict.fromkeys(["sc_inv", "sc_leaf", "sc_tap"],
                                                                         checkreport.PLACED_WHY)
    # an exported cell is checked alone; the cell it places is still checked inside it
    r.m = SimpleNamespace(exports=("mac", "sc_inv"), checks=r.m.checks)
    todo, inside = r.layouts()
    assert sorted(todo) == ["lone", "mac", "sc_inv"] and sorted(inside) == ["sc_leaf", "sc_tap"]
    m = SimpleNamespace(exports=("mac", "sc_inv"))
    views = {c: e["views"] for c, e in cells.items()}
    assert checkreport.checked_inside(ly, views, m, lambda c: c == "sc_tap") == {"sc_leaf": checkreport.PLACED_WHY}


def _runs_of(prj, d: Path, cells: dict, m=None):
    """A pkgcheck._Run on library d's layouts as the scratch project's server would hold them (no tools)."""
    import threading
    from types import SimpleNamespace

    import klayout.db as kdb

    from undine.checks import pkgcheck
    from undine.layouts import layoutstore
    ly = kdb.Layout()
    layoutstore.read(d, ly)
    r = object.__new__(pkgcheck._Run)
    r.m, r.warnings = m or mf.from_dir(d, "test"), []
    r.cells = {c: {"views": e["views"]} for c, e in cells.items()}
    r.sc = pkgcheck.Scratch(prj.path.parent, "p", prj.path, "analog_ip", [])
    r.srv = SimpleNamespace(db=lambda *a: SimpleNamespace(lock=threading.Lock(), layout=ly))
    return r


def test_only_a_parent_of_the_package_that_is_checked_makes_a_cell_placed(tmp_path):
    """A layout cell the package's files leave out (a test top) that places a package cell, and an unused generated
    variant that places one, do not make it placed: no check would reach it there, so it is a top, checked alone, in
    the --no-run report and the runs alike. A cell a used variant places is checked inside the variant's parent."""
    pytest.importorskip("klayout.db")
    store, prj, d = _library(tmp_path, {})
    _hierarchy(d, {"tb_top": ["sc_tb"], "unused_var": ["sc_dead"], "mac": ["used_var"], "used_var": ["sc_deep"]},
               meta=("unused_var", "used_var"))
    _manifest(d, _basic(repository=str(prj.path)).replace('[exports]\ncells = ["inv"]\n', "")
              .replace('include = ["*/*.sch", "*/*.sym"]',
                       'include = ["mac/mac.oas", "unused_var/unused_var.oas", "used_var/used_var.oas", "sc_*/sc_*.oas"]'))
    _release(prj, tag="v1.0.0")
    assert _cli(store, "check", str(d), "--no-run", "--offline") == 1
    rep = _report_of(prj)
    cells = rep["cells"]
    assert "tb_top" not in cells
    for c in ("sc_tb", "sc_dead", "mac"):
        assert (cells[c]["placed"], cells[c]["generated"]) == (False, False), (c, cells[c])
        assert cells[c]["drc"]["applies"] is True and cells[c]["exported"] is True
    assert cells["sc_deep"]["placed"] is True and cells["sc_deep"]["drc"]["why"] == checkreport.PLACED_WHY
    assert cells["unused_var"]["generated"] is True and cells["used_var"]["generated"] is True
    todo, inside = _runs_of(prj, d, cells).layouts()
    assert sorted(todo) == ["mac", "sc_dead", "sc_tb"]
    assert inside == {"unused_var": checkreport.GENERATED_WHY, "used_var": checkreport.GENERATED_WHY,
                      "sc_deep": checkreport.PLACED_WHY}


def test_a_waiver_of_a_cell_checked_inside_its_parents_is_warned_of_and_listed_alike(tmp_path):
    """A waiver applies to the waived cell's own DRC run: one of a placed cell or a generated variant does nothing,
    so pkg check warns to remove it, ran or not, and the --no-run report and the runs keep the same `waived`."""
    pytest.importorskip("klayout.db")
    from types import SimpleNamespace

    store, prj, d = _library(tmp_path, {})
    _hierarchy(d, {"mac": ["sc_inv", "var"]}, meta=("var",))
    _manifest(d, _basic(repository=str(prj.path)).replace('[exports]\ncells = ["inv"]\n', "")
              .replace('include = ["*/*.sch", "*/*.sym"]', 'include = ["*/*.oas"]')
              + '[checks]\nwaive = [{ cell = "sc_inv", rules = ["LU.2", "LU.3"], reason = "taps in the rows" },\n'
                '         { cell = "var", rules = ["m1.2"], reason = "x" }]\n')
    _release(prj, tag="v1.0.0")
    assert _cli(store, "check", str(d), "--no-run", "--offline") == 1
    rep = _report_of(prj)
    cells = rep["cells"]
    dead = [w["message"] for w in rep["warnings"] if w["check"] == "drc"]
    assert sorted(dead) == [f"checks.waive: sc_inv: {r}: {checkreport.PLACED_WHY}; a waiver applies to the cell's "
                            "own DRC run only, so it does nothing here: remove it" for r in ("LU.2", "LU.3")] + \
        [f"checks.waive: var: m1.2: {checkreport.GENERATED_WHY}; a waiver applies to the cell's own DRC run only, "
         "so it does nothing here: remove it"]
    static = {c: cells[c]["drc"]["waived"] for c in ("sc_inv", "var")}
    assert [w["rule"] for w in static["sc_inv"]] == ["LU.2", "LU.3"] and static["sc_inv"][0]["count"] is None
    # the runs give the same entries: go() on the cells checked inside, with no tools
    r = _runs_of(prj, d, cells)
    r.out = {c: {} for c in cells}
    r.opts = SimpleNamespace(progress=lambda *a: None)
    r.layout_checks = lambda todo: [r.out[c].update(drc={}, lvs={}) for c in todo]
    r.specs = lambda c, e: {}
    r.symbol = r.netlist = lambda c, e: {}
    r.go()
    assert {c: r.out[c]["drc"]["waived"] for c in ("sc_inv", "var")} == static
    again = {c: {**cells[c], **r.out[c]} for c in cells}
    rr = checkreport._Report()
    checkreport.judge(rr, again, True)
    assert sorted(w["message"] for w in rr.warnings if w["check"] == "drc") == sorted(dead)
    body = checkreport.summary(rep, {"url": "https://example.org/undine-check.json", "sha256": "0" * 64})
    assert "- `sc_inv`: `LU.2` (-): `taps in the rows`" in body


def test_a_spec_naming_a_cell_with_a_symbol_or_of_another_library_keeps_its_checks(tmp_path, capsys):
    spec = ("version: 1\nitems:\n"
            "- id: s1\n  kind: spec\n  text: a\n  spec: {measure: a, min: 1, testbench: analog_ip/buf}\n"
            "- id: s2\n  kind: spec\n  text: b\n  spec: {measure: b, min: 1, testbench: otherlib/amp}\n"
            "- id: s3\n  kind: spec\n  text: c\n  spec: {measure: c, min: 1, testbench: tb_inv}\n")
    store, prj, d = _library(tmp_path, {"inv.sch": _sch(), "inv.sym": SYM, "inv.intent.yaml": spec,
                                        "buf.sch": _sch("devices/ipin.sym"), "buf.sym": SYM,
                                        "amp.sch": _sch("devices/ipin.sym"),
                                        "tb_inv.sch": _sch("devices/ipin.sym")})
    _manifest(d, _basic(repository=str(prj.path)).replace('cells = ["inv"]', 'cells = ["inv", "buf", "amp", "tb_inv"]')
              .replace('include = ["*/*.sch", "*/*.sym"]', 'include = ["*/*.sch", "*/*.sym", "*/*.intent.yaml"]'))
    _release(prj, tag="v1.0.0")
    assert _cli(store, "check", str(d), "--no-run", "--offline") == 1
    rep = _report_of(prj)
    assert rep["cells"]["buf"]["testbench"] is False and rep["cells"]["buf"]["symbol"]["applies"] is True
    assert rep["cells"]["amp"]["testbench"] is False
    assert rep["cells"]["tb_inv"]["testbench"] is True
    assert ("symbol", "amp") in {(p["check"], p.get("cell")) for p in rep["problems"]}


def test_a_long_message_is_scrubbed_before_it_is_cut(tmp_path):
    from types import SimpleNamespace

    from undine.checks import pkgcheck
    proj = tmp_path / "acme-confidential" / "projects" / "amp"
    src = SimpleNamespace(top=None, prj=SimpleNamespace(path=proj, pdk=None))
    msg = "x" * 162 + f" cannot open {proj}/.undine/check/analog_ip-1.0.0/work/runs/20261128-1/result.lyrdb"
    token = pkgcheck._SUBS.set(checkreport._path_subs(src))
    try:
        got = pkgcheck._short(msg)
    finally:
        pkgcheck._SUBS.reset(token)
    assert "acme" not in got and "cannot open <project>/" in got and got.endswith("...")
    assert len(got) == pkgcheck.MAX_TEXT


def test_a_testbench_the_trust_gate_refuses_fails_its_specs_only(tmp_path, monkeypatch):
    import time
    from types import SimpleNamespace

    from undine.checks import pkgcheck
    from undine.simulation import specs as specsmod
    from undine.store import trust
    probes = [{"id": f"s{i}", "lib": "analog_ip", "testbench": tb, "analysis": {"type": "op"}, "output": None,
               "input": None, "measure": "m", "min": 1, "max": None} for i, tb in ((1, "tb_ok"), (2, "tb_bad"))]
    calls = []

    def run(srv, work, batch, points, wait_s, at=None, fresh=False):
        calls.append(sorted(p["testbench"] for p in batch))
        if any(p["testbench"] == "tb_bad" for p in batch):
            raise trust.UntrustedContent("bias_gen 0.3.2 (bias): bias/x.sch reads /etc/m.spice", name="bias",
                                         package="bias_gen", key="bias_gen@0.3.2", cell="bias/x", findings=[])
        return {"rows": [{"results": {p["id"]: {"job": "j1"} for p in batch}, "runs": [{"job": "j1"}]}],
                "pending": []}
    monkeypatch.setattr(specsmod, "cell_probes", lambda *a: [dict(p) for p in probes])
    monkeypatch.setattr(specsmod, "plan", lambda ps, *a: {"points": [{}], "at": {p["id"]: [0] for p in ps}})
    monkeypatch.setattr(specsmod, "run", run)
    monkeypatch.setattr(specsmod, "summarize", lambda batch, got: [
        {"id": p["id"], "status": "met", "worst": 2.0, "margin": 1.0, "points_met": "1/1"} for p in batch])
    monkeypatch.setattr(pkgcheck._Run, "batches", staticmethod(lambda ps, errors: [ps]))
    r = object.__new__(pkgcheck._Run)
    r.src = SimpleNamespace(prj=SimpleNamespace(name="p"), lib=SimpleNamespace(name="analog_ip"))
    r.opts = pkgcheck.Options(jobs=1, timeout_s=60)
    r.sc = pkgcheck.Scratch(tmp_path, "work", tmp_path / "work", "analog_ip", [])
    r.cells = {"inv": {}, "tb_ok": {}, "tb_bad": {}}
    r.deadline, r.late, r.new, r.reused, r.srv, r.prj = time.time() + 60, [], 0, 0, None, None
    got = r.specs("inv", {"exported": True, "views": ["schematic", "symbol"]})
    by = {x["id"]: x for x in got["results"]}
    assert by["s1"]["status"] == "met" and by["s1"]["runs"] == ["j1"]
    assert by["s2"]["status"] == "error" and "`python -m undine lib trust p bias`" in by["s2"]["error"]
    assert got["passed"] is False and calls == [["tb_bad", "tb_ok"], ["tb_ok"], ["tb_bad"]]
