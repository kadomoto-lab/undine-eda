"""Phase 5 of docs/design/packages.md, the semver report of `pkg check` (store/semvercheck.py, store/semverdiff.py,
layouts/layoutpins.py): the previous version (the index's, the release tags', --previous), what changed in the exported
cells since, the part of the version that needs raising, and the spec results that changed. Every repository and index
is local, under the test's temporary directory; nothing touches GitHub or the network. The layout tests need KLayout's
Python module."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_pkg_index import World, _git, _tools_here  # noqa: E402,F401
from test_pkg_publish import (PDK_COMMIT, _clean, _cli, _done, _library, _manifest, _problems,  # noqa: E402
                              _release, _report_of, _runner, _sch)
from undine.store import cas, cellpath, checkreport, gitsrc, semvercheck  # noqa: E402
from undine.store import index as ix  # noqa: E402

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="needs git")


@pytest.fixture(autouse=True)
def _store(fresh_store):
    return fresh_store


def _sym(*pins, template: str = "") -> str:
    """An Xschem symbol whose pins (name, x, y[, dir]) are layer-5 boxes."""
    out = "v {xschem version=3.4.5 file_version=1.2}\nG {}\nK {type=subcircuit\nformat=\"@name @pinlist @symname\"\n" \
          + (f"template=\"{template}\"\n" if template else "") + "}\nV {}\nS {}\nE {}\n"
    for p in pins:
        name, x, y, d = (*p, "inout")[:4]
        out += f"B 5 {x - 2.5} {y - 2.5} {x + 2.5} {y + 2.5} {{name={name} dir={d}}}\n"
    return out


def _mf(version: str, exports: tuple | None = ("inv",), more: str = "", include=("*/*.sch", "*/*.sym", "*/*.oas"),
        repo: str = "") -> str:
    return (f'[package]\nname = "analog_ip"\nversion = "{version}"\nlicense = "Apache-2.0"\nrepository = "{repo}"\n'
            f'[pdk]\nfamily = "sky130"\nvariants = ["sky130A"]\ncommits = ["{PDK_COMMIT}"]\n'
            f'built_with = "{PDK_COMMIT}"\n'
            + ("" if exports is None else f'[exports]\ncells = [{", ".join(json.dumps(c) for c in exports)}]\n')
            + f'[files]\ninclude = [{", ".join(json.dumps(i) for i in include)}]\n{more}')


INV = {"inv.sym": _sym(("a", -40, 0, "in"), ("y", 40, 0, "out")), "inv.sch": _sch()}


def _at(d: Path, name: str) -> Path:
    """Where the file `name` of a cell (inv.sym) goes in library d: its cell folder (inv/inv.sym), made."""
    cs = cellpath.flat_cell_of(name)
    p = cellpath.cell_file(d, *cs) if cs is not None else d / name
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _lib(tmp_path, files=None):
    files = dict(files or INV)
    store, prj, d = _library(tmp_path, {k: v for k, v in files.items() if isinstance(v, str)})
    for k, v in files.items():
        if isinstance(v, bytes):
            _at(d, k).write_bytes(v)
    return store, prj, d


def _version(prj, d, version: str, files: dict | None = None, gone=(), tag: str | None = None, **mf_args) -> str:
    """Writes the files (removes `gone`), the manifest at `version`, commits and tags v<version> (moved when it
    exists); returns the commit."""
    for name, text in (files or {}).items():
        p = _at(d, name)
        p.write_bytes(text) if isinstance(text, bytes) else p.write_text(text)
    for name in gone:
        _at(d, name).unlink()
    _manifest(d, _mf(version, repo=str(prj.path), **mf_args))
    commit = _release(prj, version)
    _git(prj.path, "tag", "-f", tag or f"v{version}")
    return commit


def _check(store, prj, d, version: str, *more) -> dict:
    _cli(store, "check", str(d), "--no-run", "--offline", *more)
    return _report_of(prj, version=version)


def _kinds(sv: dict) -> list[tuple[str, str, str]]:
    return [(c["cell"], c["kind"], c["needs"]) for c in sv["changes"]]


# ------------------------------------------------------------------ the previous version


def test_a_first_release_passes_semver_and_names_why(tmp_path, capsys):
    store, prj, d = _lib(tmp_path)
    _version(prj, d, "1.0.0")
    rep = _check(store, prj, d, "1.0.0")
    sv = rep["semver"]
    assert (sv["state"], sv["previous"], sv["passed"], sv["changes"]) == ("first", None, True, [])
    assert sv["why"] == "the index and the repository's tags list no version below 1.0.0"
    assert [p["check"] for p in rep["problems"]] == ["runs"]
    assert "  semver   no previous version (the index and the repository's tags list no version below 1.0.0)" in \
        capsys.readouterr().out


def test_a_check_without_dependencies_fetches_no_remote_index(tmp_path, monkeypatch):
    store, prj, d = _lib(tmp_path)
    _version(prj, d, "1.0.0")
    _version(prj, d, "1.0.1")

    def no_fetch(self):
        raise AssertionError(f"fetched {self.url}")
    monkeypatch.setattr(ix.Index, "update", no_fetch)
    assert _cli(store, "check", str(d), "--no-run") == 1                   # the default index: GitHub's URL
    rep = _report_of(prj, version="1.0.1")
    assert rep["semver"]["previous"]["source"] == "tag" and rep["semver"]["passed"] is True
    assert any(w["message"].startswith("the index https://") and "has no local copy here (`python -m undine pkg "
               "index update` fetches it)" in w["message"] for w in rep["warnings"] if w["check"] == "semver")
    assert [p["check"] for p in rep["problems"]] == ["runs"]


def test_an_scp_style_index_with_no_copy_is_remote_and_not_fetched(tmp_path, monkeypatch):
    store, prj, d = _lib(tmp_path)
    _version(prj, d, "1.0.0")
    _version(prj, d, "1.0.1")

    def no_fetch(self):
        raise AssertionError(f"fetched {self.url}")
    monkeypatch.setattr(ix.Index, "update", no_fetch)
    monkeypatch.setenv("GIT_SSH_COMMAND", "false")
    assert _cli(store, "check", str(d), "--no-run", "--index", "git@example.invalid:acme/undine-index.git") == 1
    rep = _report_of(prj, version="1.0.1")
    assert rep["semver"]["previous"]["source"] == "tag" and rep["semver"]["passed"] is True
    assert any(w["message"].startswith("the index git@example.invalid:acme/undine-index.git has no local copy here")
               for w in rep["warnings"] if w["check"] == "semver")


def _line(prj, version: str, commit: str, **more) -> dict:
    with cas.store_lock(shared=True):
        gitsrc.fetch(str(prj.path), None, commit, commit)
        tree = cas.tree_hash(gitsrc.blob_tree(str(prj.path), commit, "libs/analog_ip", "include"))
    return {"name": "analog_ip", "vers": version, "git": str(prj.path), "commit": commit, "tree": tree,
            "subdir": "libs/analog_ip", "license": "Apache-2.0", **more}


def test_semver_previous_is_the_index_newest_lower_version_not_yanked(tmp_path, capsys):
    w = World(tmp_path)
    w.default()
    store, prj, d = _lib(tmp_path)
    c100 = _version(prj, d, "1.0.0")
    w.append(_line(prj, "1.0.0", c100))
    c110 = _version(prj, d, "1.1.0", {"inv.sym": _sym(("a", -40, 0, "in"))})
    w.append(_line(prj, "1.1.0", c110, yanked=True))
    w.append(_line(prj, "1.3.0", c100))
    w.append(_line(prj, "1.2.0-rc.1", c100))
    w.append({**_line(prj, "1.1.5", c100), "git": "https://example.org/someone/else.git"})
    _version(prj, d, "1.2.0", {"inv.sym": INV["inv.sym"]})
    assert _cli(store, "check", str(d), "--no-run") == 1
    out = capsys.readouterr().out
    rep = _report_of(prj, version="1.2.0")
    sv = rep["semver"]
    assert sv["previous"] == {"version": "1.0.0", "source": "index", "commit": c100, "tree": _line(prj, "1.0.0",
                                                                                                    c100)["tree"],
                              "tag": None, "index": "<local index>"}
    assert cas.read_tree(sv["previous"]["tree"]) is not None
    assert (sv["state"], sv["changes"], sv["required"], sv["actual"], sv["next"], sv["passed"]) == (
        "done", [], "patch", "minor", "1.0.1", True)
    assert "the index lists analog_ip 1.1.5 from another repository (https://example.org/someone/else.git): not " \
           "compared with it (the index's name rule decides who may publish a name)" in \
        [x["message"] for x in rep["warnings"] if x["check"] == "semver"]
    assert "  semver   after 1.0.0 (index): needs patch, raises minor" in out
    # --previous: a yanked line of the index, none, a version no one has, one not below
    rep = _check(store, prj, d, "1.2.0", "--previous", "1.1.0")
    sv = rep["semver"]
    assert (sv["previous"]["version"], sv["previous"]["source"]) == ("1.1.0", "option")
    assert _kinds(sv) == [("inv", "symbol_pin_added", "major")] and sv["passed"] is False
    rep = _check(store, prj, d, "1.2.0", "--previous", "none")
    assert (rep["semver"]["state"], rep["semver"]["why"], rep["semver"]["passed"]) == ("first", "--previous none", True)
    path = prj.path / ".undine" / "check" / "analog_ip-1.2.0" / checkreport.FILE
    path.unlink()
    capsys.readouterr()
    assert _cli(store, "check", str(d), "--no-run", "--previous", "1.0.5") == 1
    assert capsys.readouterr().out.strip() == ("error: --previous 1.0.5: neither the index <local index> nor the "
                                               "repository's tags (v1.0.5, analog_ip-v1.0.5) have it")
    assert _cli(store, "check", str(d), "--no-run", "--previous", "1.2.0") == 1
    assert capsys.readouterr().out.strip() == "error: --previous 1.2.0 is not below this version 1.2.0"
    assert _cli(store, "check", str(d), "--no-run", "--previous", "1.2") == 1
    assert capsys.readouterr().out.startswith("error: --previous: '1.2' is not semver")
    assert not path.exists()


def test_a_previous_tree_that_differs_from_its_index_line_is_a_problem(tmp_path, capsys):
    w = World(tmp_path)
    w.default()
    store, prj, d = _lib(tmp_path)
    c100 = _version(prj, d, "1.0.0")
    w.append(_line(prj, "1.0.0", c100, tree="sha256:" + "0" * 64))
    _version(prj, d, "1.0.1")
    assert _cli(store, "check", str(d), "--no-run") == 1
    rep = _report_of(prj, version="1.0.1")
    got = _line(prj, "1.0.0", c100)["tree"]
    want = (f"the index line of analog_ip 1.0.0 names tree sha256:{'0' * 64}, its repository serves {got} at "
            f"{c100[:12]}: the previous version cannot be compared")
    assert _problems(rep, "semver") == [want]
    assert (rep["semver"]["state"], rep["semver"]["why"], rep["semver"]["passed"]) == ("error", want, False)
    assert f"  semver   error: {want}" in capsys.readouterr().out


def test_semver_previous_falls_back_to_the_release_tags_before_the_package_is_in_an_index(tmp_path):
    store, prj, d = _lib(tmp_path)
    _at(d, "inv.sym").write_text(INV["inv.sym"])
    _git(prj.path, "add", "-A")
    _git(prj.path, "commit", "-qm", "no manifest yet")
    _git(prj.path, "tag", "v0.9.5")                                  # holds no manifest of the package
    _version(prj, d, "0.8.0")
    other = prj.create_library("other").path
    _at(other, "x.sym").write_text(_sym(("p", 0, 0)))
    (other / "undine-package.toml").write_text('[package]\nname = "other"\nversion = "5.0.0"\n')
    _version(prj, d, "0.9.0", tag="analog_ip-v0.9.0")
    _git(prj.path, "tag", "other-v5.0.0")
    _version(prj, d, "1.0.0", tag="analog_ip-v1.0.0")
    rep = _check(store, prj, d, "1.0.0")
    sv = rep["semver"]
    assert (sv["previous"]["version"], sv["previous"]["source"], sv["previous"]["tag"]) == ("0.9.0", "tag",
                                                                                            "analog_ip-v0.9.0")
    assert sv["previous"]["index"] is None
    assert "tag v0.9.5 holds no manifest of analog_ip at libs/analog_ip: skipped" in \
        [w["message"] for w in rep["warnings"]]
    _git(prj.path, "tag", "-d", "analog_ip-v0.9.0")
    sv = _check(store, prj, d, "1.0.0")["semver"]
    assert (sv["previous"]["version"], sv["previous"]["tag"]) == ("0.8.0", "v0.8.0")


def test_a_tag_holding_another_version_of_the_package_is_no_baseline(tmp_path, capsys):
    store, prj, d = _lib(tmp_path)
    _version(prj, d, "0.9.0")
    c100 = _version(prj, d, "1.0.0")
    _git(prj.path, "tag", "v1.5.0", c100)                             # a stray tag on the 1.0.0 commit
    _version(prj, d, "1.6.0")
    rep = _check(store, prj, d, "1.6.0")
    sv = rep["semver"]
    assert (sv["previous"]["version"], sv["previous"]["source"], sv["previous"]["tag"]) == ("1.0.0", "tag", "v1.0.0")
    assert (sv["actual"], sv["next"]) == ("minor", "1.0.1")
    assert "tag v1.5.0 holds analog_ip 1.0.0, not 1.5.0: skipped" in \
        [w["message"] for w in rep["warnings"] if w["check"] == "semver"]
    (prj.path / ".undine" / "check" / "analog_ip-1.6.0" / checkreport.FILE).unlink()
    capsys.readouterr()
    assert _cli(store, "check", str(d), "--no-run", "--offline", "--previous", "1.5.0") == 1
    assert "error: --previous 1.5.0: neither the index" in capsys.readouterr().out


def test_an_index_that_cannot_be_read_is_named_by_no_local_path_in_the_report(tmp_path):
    store, prj, d = _lib(tmp_path)
    c100 = _version(prj, d, "1.0.0")
    _version(prj, d, "1.0.1")
    plain = tmp_path / "srv-plain-index"                              # no git repository: its fetch fails
    plain.mkdir()
    twice = World(tmp_path, "srv-twice-index")                        # a package file that does not parse
    twice.append(_line(prj, "1.0.0", c100))
    twice.append(_line(prj, "1.0.0", c100))
    for index in (plain, twice.index):
        _cli(store, "check", str(d), "--no-run", "--index", str(index))
        rep = _report_of(prj, version="1.0.1")
        assert rep["semver"]["previous"]["source"] == "tag" and rep["semver"]["passed"] is True
        got = [w["message"] for w in rep["warnings"] if w["check"] == "semver"]
        assert any(m.startswith("the index <local index> cannot be read (") for m in got), got
        data = (prj.path / ".undine" / "check" / "analog_ip-1.0.1" / checkreport.FILE).read_bytes()
        assert b"srv-" not in data and str(tmp_path).encode() not in data, got


def test_a_version_the_index_lists_only_as_yanked_is_not_the_baseline_through_its_tag(tmp_path):
    w = World(tmp_path)
    w.default()
    store, prj, d = _lib(tmp_path)
    _version(prj, d, "0.9.0")
    c100 = _version(prj, d, "1.0.0")
    w.append(_line(prj, "1.0.0", c100, yanked=True))
    _version(prj, d, "1.0.1", {"inv.sym": _sym(("a", -40, 0, "in"))})
    assert _cli(store, "check", str(d), "--no-run") == 1
    rep = _report_of(prj, version="1.0.1")
    sv = rep["semver"]
    assert (sv["previous"]["version"], sv["previous"]["source"], sv["previous"]["tag"]) == ("0.9.0", "tag", "v0.9.0")
    assert sv["passed"] is True
    assert "tag v1.0.0 is of analog_ip 1.0.0, which the index lists as yanked: skipped" in \
        [x["message"] for x in rep["warnings"] if x["check"] == "semver"]
    _git(prj.path, "tag", "-d", "v0.9.0")                             # no other lower version: a first release
    sv = _check(store, prj, d, "1.0.1")["semver"]
    assert (sv["state"], sv["previous"], sv["passed"]) == ("first", None, True)
    sv = _check(store, prj, d, "1.0.1", "--previous", "1.0.0")["semver"]  # named: the yanked line is compared
    assert _kinds(sv) == [("inv", "symbol_pin_removed", "major")] and sv["passed"] is False


def test_the_previous_tree_comes_from_the_index_line_repository_when_the_publisher_lacks_the_commit(tmp_path):
    w = World(tmp_path)
    w.default()
    store, prj, d = _lib(tmp_path)
    _version(prj, d, "0.9.0")
    other = tmp_path / "upstream"
    subprocess.run(["git", "clone", "-q", str(prj.path), str(other)], check=True, capture_output=True)
    rel = d.relative_to(prj.path)
    (other / rel / "undine-package.toml").write_text(_mf("1.0.0", repo=str(other)))
    (other / rel / "inv" / "inv.sym").write_text(_sym(("a", -40, 0, "in"), ("y", 40, 0, "out"), ("en", 0, 40, "in")))
    _git(other, "commit", "-qam", "1.0.0 upstream")
    c100 = _git(other, "rev-parse", "HEAD")
    with cas.store_lock(shared=True):
        gitsrc.fetch(str(other), None, c100, c100)
        tree = cas.tree_hash(gitsrc.blob_tree(str(other), c100, "libs/analog_ip", "include"))
    w.append({"name": "analog_ip", "vers": "1.0.0", "git": str(other), "commit": c100, "tree": tree,
              "subdir": "libs/analog_ip", "license": "Apache-2.0"})
    _manifest(d, _mf("1.0.1", repo=str(other)))
    _release(prj, "1.0.1")
    _git(prj.path, "tag", "v1.0.1")
    with pytest.raises(subprocess.CalledProcessError):
        _git(prj.path, "cat-file", "-e", f"{c100}^{{commit}}")      # the working repository lacks the commit
    _cli(store, "check", str(d), "--no-run")
    sv = _report_of(prj, version="1.0.1")["semver"]
    assert (sv["previous"]["version"], sv["previous"]["source"], sv["previous"]["commit"]) == ("1.0.0", "index", c100)
    assert sv["previous"]["tree"] == tree and cas.read_tree(tree) is not None  # read from the line's repository
    assert _kinds(sv) == [("inv", "symbol_pin_removed", "major")] and sv["passed"] is False


def _dep_manifest(version: str, prj, index: str) -> str:
    return _mf(version, repo=str(prj.path), more=f'[dependencies]\ntech = {{ version = "^1", index = "{index}" }}\n')


def test_semver_reads_the_index_copy_the_dependencies_updated_and_says_when_they_could_not_read_it(tmp_path,
                                                                                                 monkeypatch):
    w = World(tmp_path)
    w.default()
    store, prj, d = _lib(tmp_path)
    c100 = _version(prj, d, "1.0.0")
    w.append(_line(prj, "1.0.0", c100))
    _manifest(d, _dep_manifest("1.0.1", prj, str(w.index)))
    _release(prj, "1.0.1")
    _git(prj.path, "tag", "v1.0.1")
    updates = []
    real = ix.Index.update

    def counted(self):
        updates.append(self.url)
        return real(self)
    monkeypatch.setattr(ix.Index, "update", counted)
    _cli(store, "check", str(d), "--no-run")
    sv = _report_of(prj, version="1.0.1")["semver"]
    assert sv["previous"]["source"] == "index" and len(updates) == 1     # the dependencies' copy, not updated again
    other = World(tmp_path, "other-index")                              # --offline, no copy: unread by both
    _manifest(d, _dep_manifest("1.0.1", prj, str(other.index)))
    _release(prj, "1.0.1")
    _git(prj.path, "tag", "-f", "v1.0.1")
    rep = _check(store, prj, d, "1.0.1", "--index", str(other.index))
    assert rep["semver"]["previous"]["source"] == "tag"
    assert "the index <local index> could not be read (see dependencies): the previous version is taken from the " \
           "repository's tags, and a version published but not tagged there is missed" in \
        [x["message"] for x in rep["warnings"] if x["check"] == "semver"]


def test_offline_without_an_index_copy_takes_the_tags_with_a_warning(tmp_path):
    w = World(tmp_path)
    w.default()
    store, prj, d = _lib(tmp_path)
    c100 = _version(prj, d, "1.0.0")
    w.append(_line(prj, "1.0.0", c100))
    _version(prj, d, "1.0.1")
    rep = _check(store, prj, d, "1.0.1")
    assert rep["semver"]["previous"]["source"] == "tag"
    assert "the index <local index> has no local copy (--offline): the previous version is taken from the " \
           "repository's tags, and a version published but not tagged there is missed" in \
        [x["message"] for x in rep["warnings"] if x["check"] == "semver"]
    ix.Index(str(w.index)).update()                                   # a copy: --offline reads it
    assert _check(store, prj, d, "1.0.1")["semver"]["previous"]["source"] == "index"


def test_a_version_whose_tree_cannot_be_read_has_semver_state_error_and_no_second_problem(tmp_path, capsys):
    store, prj, d = _lib(tmp_path)
    _version(prj, d, "1.0.0")
    _version(prj, d, "1.0.1", {"lfs.sch": "version https://git-lfs.github.com/spec/v1\noid sha256:" + "0" * 64
                               + "\nsize 9\n"})
    capsys.readouterr()
    rep = _check(store, prj, d, "1.0.1")
    assert "  semver   error: this version's tree could not be read (see files)" in capsys.readouterr().out
    assert rep["package"]["tree"] is None
    assert (rep["semver"]["state"], rep["semver"]["why"], rep["semver"]["passed"]) == (
        "error", "this version's tree could not be read (see files)", False)
    assert _problems(rep, "semver") == [] and _problems(rep, "files")


# ------------------------------------------------------------------ symbols and cells


def test_a_removed_symbol_pin_needs_a_major_version(tmp_path, monkeypatch, capsys):
    from undine.checks import pkgcheck
    store, prj, d = _lib(tmp_path)
    _version(prj, d, "1.0.0")
    _version(prj, d, "1.0.1", {"inv.sym": _sym(("a", -40, 0, "in"))})
    monkeypatch.setattr(pkgcheck, "run", _runner(_clean))
    assert _cli(store, "check", str(d), "--offline") == 1
    out = capsys.readouterr().out
    rep = _report_of(prj, version="1.0.1")
    sv = rep["semver"]
    assert sv["changes"] == [{"cell": "inv", "kind": "symbol_pin_removed", "view": "symbol",
                              "detail": "symbol pin y removed", "impact": "breaking", "needs": "major", "was": None}]
    assert (sv["state"], sv["actual"], sv["required"], sv["next"], sv["passed"]) == ("done", "patch", "major",
                                                                                    "2.0.0", False)
    assert _problems(rep, "semver") == ["1.0.1 after 1.0.0 (tag) raises the patch part, but the changes need a major "
                                        "version (2.0.0): inv: symbol pin y removed: raise [package] version, or undo "
                                        "the change"]
    assert "  semver   after 1.0.0 (tag, v1.0.0): needs major, raises patch" in out
    assert "           breaking  inv: symbol pin y removed" in out
    _git(prj.path, "tag", "-d", "v1.0.1")
    _version(prj, d, "2.0.0")
    assert _cli(store, "check", str(d), "--offline") == 0
    sv = _report_of(prj, version="2.0.0")["semver"]
    assert (sv["actual"], sv["required"], sv["passed"]) == ("major", "major", True)


def test_before_1_0_a_breaking_change_needs_the_minor_part(tmp_path):
    store, prj, d = _lib(tmp_path)
    _version(prj, d, "0.3.0")
    _version(prj, d, "0.3.1", {"inv.sym": _sym(("a", -40, 0, "in"))})
    rep = _check(store, prj, d, "0.3.1")
    assert _problems(rep, "semver") == ["0.3.1 after 0.3.0 (tag) raises the patch part, but the changes need a minor "
                                        "version (0.4.0) (breaking before 1.0: the minor part): inv: symbol pin y "
                                        "removed: raise [package] version, or undo the change"]
    _git(prj.path, "tag", "-d", "v0.3.1")
    _version(prj, d, "0.4.0")
    sv = _check(store, prj, d, "0.4.0")["semver"]
    assert (sv["required"], sv["actual"], sv["passed"]) == ("minor", "minor", True)
    _version(prj, d, "0.0.3", {"inv.sym": INV["inv.sym"]})            # 0.0.z: every change needs only a patch
    _version(prj, d, "0.0.4", {"inv.sym": _sym(("a", -40, 0, "in"))})
    sv = _check(store, prj, d, "0.0.4", "--previous", "0.0.3")["semver"]
    assert (_kinds(sv), sv["required"], sv["passed"]) == ([("inv", "symbol_pin_removed", "patch")], "patch", True)


def test_symbol_pins_renamed_moved_or_added_are_breaking_and_a_direction_change_is_a_fix(tmp_path):
    store, prj, d = _lib(tmp_path, {**INV, "inv.sym": _sym(("a", -40, 0, "in"), ("y", 40, 0, "out"),
                                                           template="name=x1 W=1")})
    _version(prj, d, "1.0.0")
    _version(prj, d, "1.0.1", {"inv.sym": _sym(("A", -40, 0, "in"), ("y", 40, 20, "inout"), ("en", 0, 40, "in"),
                                               template="name=x1")})
    sv = _check(store, prj, d, "1.0.1")["semver"]
    assert [(c["kind"], c["detail"]) for c in sv["changes"]] == [
        ("symbol_pin_renamed", "symbol pin a renamed to A"),
        ("symbol_pin_moved", "symbol pin y moved from (40, 0) to (40, 20): wires drawn to it no longer reach it"),
        ("symbol_pin_direction", "symbol pin y is now inout (was out)"),
        ("symbol_pin_added", "symbol pin en added: it floats where the symbol is already placed"),
        ("symbol_param_removed", "symbol parameter(s) W removed from its template: instances that set them break")]
    assert {c["needs"] for c in sv["changes"] if c["kind"] != "symbol_pin_direction"} == {"major"}
    _version(prj, d, "1.0.2", {"inv.sym": _sym(("A", -40, 0, "in"), ("y", 40, 20, "out"), ("en", 0, 40, "in"),
                                               template="name=x1") + "T {inv} 0 -30 0 0 0.3 0.3 {}\n",
                               "inv.sch": _sch("devices/res.sym")})
    sv = _check(store, prj, d, "1.0.2")["semver"]
    assert [(c["kind"], c["impact"], c["needs"]) for c in sv["changes"]] == [
        ("symbol_pin_direction", "fix", "patch"), ("schematic_changed", "fix", "patch")]
    assert sv["passed"] is True
    _version(prj, d, "1.0.3", {"inv.sym": _sym(("A", -40, 0, "in"), ("y", 40, 20, "out"), ("en", 0, 40, "in"),
                                               template="name=x1") + "T {inverter} 0 -30 0 0 0.3 0.3 {}\n"})
    assert _kinds(_check(store, prj, d, "1.0.3")["semver"]) == [("inv", "symbol_changed", "patch")]


def test_a_renamed_cell_with_renames_is_reported_as_renamed_and_needs_a_minor_version(tmp_path):
    comp = _sym(("inp", -40, -10), ("inn", -40, 10), ("out", 40, 0))
    store, prj, d = _lib(tmp_path, {**INV, "comp.sym": comp, "comp.sch": _sch()})
    _version(prj, d, "1.0.0", exports=("inv", "comp"))
    renames = '[renames]\n"1.1.0" = { comp = "comparator", gone = "nothing" }\n'
    _version(prj, d, "1.1.0", {"comparator.sym": comp, "comparator.sch": _sch()}, gone=("comp.sym", "comp.sch"),
             exports=("inv", "comparator"), more=renames)
    rep = _check(store, prj, d, "1.1.0")
    sv = rep["semver"]
    assert sv["changes"] == [{"cell": "comparator", "kind": "renamed", "view": None,
                              "detail": "comp renamed to comparator ([renames])", "impact": "addition",
                              "needs": "minor", "was": "comp"}]
    assert sv["renames"] == {"comp": "comparator", "gone": "nothing"} and sv["passed"] is True
    msgs = [w["message"] for w in rep["warnings"] if w["check"] == "semver"]
    assert '[renames] "1.1.0".gone: version 1.0.0 has no cell gone' in msgs
    assert '[renames] "1.1.0".gone: this version has no cell nothing' in msgs
    # without the entry: removed (major) and added (minor)
    _version(prj, d, "1.1.0", exports=("inv", "comparator"))
    sv = _check(store, prj, d, "1.1.0")["semver"]
    assert _kinds(sv) == [("comp", "removed", "major"), ("comparator", "added", "minor")] and sv["passed"] is False
    # pins compared across the rename
    _version(prj, d, "1.1.0", {"comparator.sym": _sym(("inp", -40, -10), ("inn", -40, 10))},
             exports=("inv", "comparator"), more=renames.replace(", gone = \"nothing\"", ""))
    sv = _check(store, prj, d, "1.1.0")["semver"]
    assert _kinds(sv) == [("comparator", "renamed", "minor"), ("comparator", "symbol_pin_removed", "major")]
    assert sv["required"] == "major" and sv["passed"] is False


def test_a_new_exported_cell_needs_a_minor_version_and_an_internal_one_nothing(tmp_path):
    store, prj, d = _lib(tmp_path)
    _version(prj, d, "1.0.0")
    _version(prj, d, "1.0.1", {"buf.sym": _sym(("a", 0, 0)), "buf.sch": _sch(), "helper.sch": _sch()},
             exports=("inv", "buf"))
    rep = _check(store, prj, d, "1.0.1")
    assert _kinds(rep["semver"]) == [("buf", "added", "minor")]
    assert _problems(rep, "semver")[0].startswith("1.0.1 after 1.0.0 (tag) raises the patch part, but the changes "
                                                  "need a minor version (1.1.0): buf: exported cell buf added")
    _git(prj.path, "tag", "-d", "v1.0.1")
    _version(prj, d, "1.1.0", exports=("inv", "buf"))
    sv = _check(store, prj, d, "1.1.0")["semver"]
    assert (sv["required"], sv["actual"], sv["passed"]) == ("minor", "minor", True)


def test_an_exported_cell_removed_or_unexported_needs_a_major_version(tmp_path):
    store, prj, d = _lib(tmp_path, {**INV, "buf.sym": _sym(("a", 0, 0)), "buf.sch": _sch()})
    _version(prj, d, "1.0.0", exports=("inv", "buf"))
    _version(prj, d, "1.0.1", gone=("buf.sym", "buf.sch"))
    assert _kinds(_check(store, prj, d, "1.0.1")["semver"]) == [("buf", "removed", "major")]
    _version(prj, d, "1.0.2", {"buf.sym": _sym(("a", 0, 0)), "buf.sch": _sch()}, exports=("inv",))
    sv = _check(store, prj, d, "1.0.2", "--previous", "1.0.0")["semver"]
    assert _kinds(sv) == [("buf", "unexported", "major")] and sv["passed"] is False


def test_an_exported_cell_whose_schematic_is_removed_needs_a_major_version(tmp_path):
    store, prj, d = _lib(tmp_path)
    _version(prj, d, "1.0.0")
    _version(prj, d, "1.0.1", gone=("inv.sch",))
    sv = _check(store, prj, d, "1.0.1")["semver"]
    assert [(c["kind"], c["view"], c["impact"], c["needs"]) for c in sv["changes"]] == [
        ("schematic_removed", "schematic", "breaking", "major")]
    assert sv["passed"] is False
    _version(prj, d, "2.0.0", {"inv.sch": _sch()})                       # added back: a fix
    assert _kinds(_check(store, prj, d, "2.0.0")["semver"]) == [("inv", "schematic_changed", "patch")]


def test_a_symbol_or_layout_removed_is_breaking_and_one_added_an_addition(tmp_path):
    store, prj, d = _lib(tmp_path, {**INV, "inv.oas": "one"})
    _version(prj, d, "1.0.0")
    _version(prj, d, "1.0.1", gone=("inv.sym", "inv.oas"))
    sv = _check(store, prj, d, "1.0.1")["semver"]
    assert _kinds(sv) == [("inv", "symbol_removed", "major"), ("inv", "layout_removed", "major")]
    _version(prj, d, "2.0.0", {"inv.sym": INV["inv.sym"], "inv.oas": "one"})
    sv = _check(store, prj, d, "2.0.0")["semver"]
    assert _kinds(sv) == [("inv", "symbol_added", "minor"), ("inv", "layout_added", "minor")]
    assert (sv["previous"]["version"], sv["passed"]) == ("1.0.1", True)


def test_a_cell_exported_now_needs_a_minor_version(tmp_path):
    store, prj, d = _lib(tmp_path, {**INV, "buf.sym": _sym(("a", 0, 0)), "buf.sch": _sch()})
    _version(prj, d, "1.0.0")
    _version(prj, d, "1.1.0", exports=("inv", "buf"))
    sv = _check(store, prj, d, "1.1.0")["semver"]
    assert _kinds(sv) == [("buf", "exported", "minor")] and sv["passed"] is True


def test_a_pdk_variant_dropped_is_breaking(tmp_path):
    store, prj, d = _lib(tmp_path)
    _version(prj, d, "1.0.0")
    _manifest(d, _mf("1.0.0", repo=str(prj.path)).replace('variants = ["sky130A"]', 'variants = ["sky130A", "sky130B"]'))
    _release(prj, "1.0.0")
    _git(prj.path, "tag", "-f", "v1.0.0")
    _version(prj, d, "1.0.1")
    assert _kinds(_check(store, prj, d, "1.0.1")["semver"]) == [("", "pdk_variant_removed", "major")]


def test_layouts_without_klayout_are_a_problem(tmp_path, monkeypatch):
    store, prj, d = _lib(tmp_path, {**INV, "inv.oas": "one"})
    _version(prj, d, "1.0.0")
    _version(prj, d, "1.0.1", {"inv.oas": "two"})
    monkeypatch.setitem(sys.modules, "klayout.db", None)
    rep = _check(store, prj, d, "1.0.1")
    assert _problems(rep, "semver") == ["KLayout's Python module is not available here: the layouts of inv cannot be "
                                        "compared"]
    assert (rep["semver"]["state"], rep["semver"]["passed"]) == ("error", False)


# ------------------------------------------------------------------ spec results


def _spec(value, status="met"):
    return {"id": "gain", "measure": "gain", "status": status, "value": value, "margin": 1.0, "runs": []}


def test_spec_results_that_changed_are_listed(tmp_path, monkeypatch):
    from undine.checks import pkgcheck
    before = {"inv": {"specs": {"results": [_spec(40.0), {"id": "bw", "status": "met", "value": 1e6}]}}}
    after = {"inv": {"specs": {"results": [_spec(41.0), {"id": "pm", "status": "not met", "value": 30,
                                                         "secret": "/home/x"}]}}}
    assert semvercheck.specs_changed(before, after) == [
        {"cell": "inv", "id": "bw", "before": {"status": "met", "value": 1e6, "margin": None}, "after": None},
        {"cell": "inv", "id": "gain", "before": {"status": "met", "value": 40.0, "margin": 1.0},
         "after": {"status": "met", "value": 41.0, "margin": 1.0}},
        {"cell": "inv", "id": "pm", "before": None, "after": {"status": "not met", "value": 30, "margin": None}}]
    assert semvercheck.specs_changed({"comp": before["inv"]}, before, {"comp": "inv"}) == []
    moved = {"inv": {"specs": {"results": [{**_spec(40.0), "margin": 2.0}]}}}   # the limit moved: the margin alone
    assert semvercheck.specs_changed({"inv": {"specs": {"results": [_spec(40.0)]}}}, moved) == [
        {"cell": "inv", "id": "gain", "before": {"status": "met", "value": 40.0, "margin": 1.0},
         "after": {"status": "met", "value": 40.0, "margin": 2.0}}]
    store, prj, d = _lib(tmp_path)
    _version(prj, d, "1.0.0")
    value = {"v": 40.0}

    def rows(c, e):
        return {**_clean(c, e), "specs": _done(results=[_spec(value["v"])])} if c == "inv" else {}
    monkeypatch.setattr(pkgcheck, "run", _runner(rows))
    assert _cli(store, "check", str(d), "--offline") == 0
    first = prj.path / ".undine" / "check" / "analog_ip-1.0.0" / checkreport.FILE
    _version(prj, d, "1.0.1")
    value["v"] = 39.5
    assert _cli(store, "check", str(d), "--offline") == 0
    sv = _report_of(prj, version="1.0.1")["semver"]
    assert sv["specs"] == {"state": "done", "report": "local"}
    assert sv["specs_changed"] == [{"cell": "inv", "id": "gain", "before": {"status": "met", "value": 40.0,
                                                                            "margin": 1.0},
                                    "after": {"status": "met", "value": 39.5, "margin": 1.0}}]
    given = tmp_path / "given.json"
    rep = json.loads(first.read_text())
    rep["cells"]["inv"]["specs"]["results"][0]["value"] = 38.0
    given.write_text(json.dumps(rep))
    assert _cli(store, "check", str(d), "--offline", "--previous-report", str(given)) == 0
    sv = _report_of(prj, version="1.0.1")["semver"]
    assert sv["specs"]["report"] == "option" and sv["specs_changed"][0]["before"]["value"] == 38.0
    for key, other in (("version", "0.9.0"), ("commit", "0" * 40)):     # another version or commit: not used
        given.write_text(json.dumps({**rep, "package": {**rep["package"], key: other}}))
        assert _cli(store, "check", str(d), "--offline", "--previous-report", str(given)) == 0
        out = _report_of(prj, version="1.0.1")
        assert out["semver"]["specs"] == {"state": "done", "report": "local"}, key   # the project's own instead
        assert (f"the previous report <--previous-report given.json> is not used: it is for {key} {other!r}, the "
                f"previous version's is {sv['previous'][key]!r}") in [w["message"] for w in out["warnings"]], key
    rep["package"]["tree"] = "sha256:" + "1" * 64
    first.write_text(json.dumps(rep))
    assert _cli(store, "check", str(d), "--offline") == 0
    out = _report_of(prj, version="1.0.1")
    assert out["semver"]["specs"] == {"state": "no_previous_report", "report": None}
    assert (f"the previous report <repository>/.undine/check/analog_ip-1.0.0/{checkreport.FILE} is not used: it is for "
            f"tree 'sha256:{'1' * 64}', the previous version's is '{sv['previous']['tree']}'") in \
        [w["message"] for w in out["warnings"]]


def test_a_swap_pairs_spec_results_as_the_changes_do(tmp_path, monkeypatch):
    """[renames] {inv = "buf", buf = "inv"}: both names stay cells, so compare (and the update report) compare each
    as itself; the spec results are paired the same way, not inv's old results under buf."""
    from undine.checks import pkgcheck
    store, prj, d = _lib(tmp_path, {**INV, "buf.sym": INV["inv.sym"], "buf.sch": _sch()})
    _version(prj, d, "1.0.0", exports=("inv", "buf"))
    value = {"inv": 40.0, "buf": 50.0}

    def rows(c, e):
        return {**_clean(c, e), "specs": _done(results=[_spec(value[c])])} if c in value else {}
    monkeypatch.setattr(pkgcheck, "run", _runner(rows))
    assert _cli(store, "check", str(d), "--offline") == 0
    _version(prj, d, "1.1.0", exports=("inv", "buf"), more='[renames]\n"1.1.0" = { inv = "buf", buf = "inv" }\n')
    assert _cli(store, "check", str(d), "--offline") == 0
    rep = _report_of(prj, version="1.1.0")
    sv = rep["semver"]
    assert sv["renames"] == {"inv": "buf", "buf": "inv"} and not any(c["kind"] == "renamed" for c in sv["changes"])
    assert sv["specs"] == {"state": "done", "report": "local"} and sv["specs_changed"] == []
    assert "_paired" not in json.dumps(rep)
    value["buf"] = 49.0                                         # buf's own results changed: said under buf
    assert _cli(store, "check", str(d), "--offline") == 0
    assert [(x["cell"], x["before"]["value"], x["after"]["value"])
            for x in _report_of(prj, version="1.1.0")["semver"]["specs_changed"]] == [("buf", 50.0, 49.0)]


def test_a_linked_previous_report_is_not_read(tmp_path, monkeypatch):
    from undine.checks import pkgcheck
    store, prj, d = _lib(tmp_path)
    _version(prj, d, "1.0.0")

    def rows(c, e):
        return {**_clean(c, e), "specs": _done(results=[_spec(40.0)])} if c == "inv" else {}
    monkeypatch.setattr(pkgcheck, "run", _runner(rows))
    assert _cli(store, "check", str(d), "--offline") == 0
    first = prj.path / ".undine" / "check" / "analog_ip-1.0.0"
    elsewhere = tmp_path / "elsewhere"
    shutil.move(str(first), str(elsewhere))
    first.symlink_to(elsewhere, target_is_directory=True)              # the directory a link
    _version(prj, d, "1.0.1")
    assert _cli(store, "check", str(d), "--offline") == 0
    rep = _report_of(prj, version="1.0.1")
    assert rep["semver"]["specs"] == {"state": "no_previous_report", "report": None}
    assert "the previous version's report is not read: .undine/check/analog_ip-1.0.0 is a link or not a directory" \
        in [w["message"] for w in rep["warnings"] if w["check"] == "semver"]
    first.unlink()
    first.mkdir()
    (first / checkreport.FILE).symlink_to(elsewhere / checkreport.FILE)  # the file a link
    assert _cli(store, "check", str(d), "--offline") == 0
    rep = _report_of(prj, version="1.0.1")
    assert rep["semver"]["specs"] == {"state": "no_previous_report", "report": None}
    assert (f"the previous report <repository>/.undine/check/analog_ip-1.0.0/{checkreport.FILE} is not used: it is a "
            "link") in [w["message"] for w in rep["warnings"] if w["check"] == "semver"]
    (first / checkreport.FILE).unlink()
    shutil.copy(elsewhere / checkreport.FILE, first / checkreport.FILE)  # a real file: read
    assert _cli(store, "check", str(d), "--offline") == 0
    assert _report_of(prj, version="1.0.1")["semver"]["specs"] == {"state": "done", "report": "local"}


def test_the_semver_report_holds_no_machine_path(tmp_path):
    w = World(tmp_path)
    w.default()
    store, prj, d = _lib(tmp_path)
    c100 = _version(prj, d, "1.0.0")
    w.append(_line(prj, "1.0.0", c100))
    _version(prj, d, "1.0.1", {"inv.sym": _sym(("a", -40, 0, "in"))})
    assert _cli(store, "check", str(d), "--no-run") == 1
    rep = _report_of(prj, version="1.0.1")
    assert rep["semver"]["previous"]["index"] == "<local index>"
    data = (prj.path / ".undine" / "check" / "analog_ip-1.0.1" / checkreport.FILE).read_bytes()
    assert str(tmp_path).encode() not in data and b"_prev" not in data


def test_a_previous_report_named_outside_the_project_puts_no_path_in_the_report(tmp_path, monkeypatch):
    from undine.checks import pkgcheck
    store, prj, d = _lib(tmp_path)
    _version(prj, d, "1.0.0")

    def rows(c, e):
        return {**_clean(c, e), "specs": _done(results=[_spec(40.0)])} if c == "inv" else {}
    monkeypatch.setattr(pkgcheck, "run", _runner(rows))
    assert _cli(store, "check", str(d), "--offline") == 0
    _version(prj, d, "1.0.1")
    ci = tmp_path / "srv" / "ci-artifacts"
    ci.mkdir(parents=True)
    other = ci / "old.json"
    other.write_text(json.dumps({"package": {"name": "analog_ip", "version": "1.0.0", "commit": "0" * 40}}))
    out = prj.path / ".undine" / "check" / "analog_ip-1.0.1" / checkreport.FILE
    for given, want in ((ci / "missing.json", "--previous-report missing.json: no such file"),
                        (other, "the previous report <--previous-report old.json> is not used: it is for commit ")):
        assert _cli(store, "check", str(d), "--offline", "--previous-report", str(given)) == 0
        rep = _report_of(prj, version="1.0.1")
        assert any(w["message"].startswith(want) for w in rep["warnings"] if w["check"] == "semver"), want
        assert rep["semver"]["specs"]["report"] == "local"
        assert b"ci-artifacts" not in out.read_bytes()


def test_the_name_v_tag_wins_over_the_v_tag_of_one_version(tmp_path):
    store, prj, d = _lib(tmp_path)
    _version(prj, d, "1.0.0")
    named = _version(prj, d, "1.0.0", {"inv.sym": _sym(("a", -40, 0, "in"), ("y", 40, 0, "out"), ("en", 0, 40))},
                     tag="analog_ip-v1.0.0")
    _version(prj, d, "1.0.1", {"inv.sym": INV["inv.sym"]})              # as v1.0.0: the en pin gone since the other
    sv = _check(store, prj, d, "1.0.1")["semver"]
    assert (sv["previous"]["tag"], sv["previous"]["commit"]) == ("analog_ip-v1.0.0", named)
    assert _kinds(sv) == [("inv", "symbol_pin_removed", "major")]


def test_a_problem_lists_three_changes_and_counts_the_rest(tmp_path):
    store, prj, d = _lib(tmp_path, {**INV, "inv.sym": _sym(*[(n, i * 20, 0) for i, n in enumerate("abcde")])})
    _version(prj, d, "1.0.0")
    _version(prj, d, "1.0.1", {"inv.sym": _sym(("z", 0, 40))})
    got = _problems(_check(store, prj, d, "1.0.1"), "semver")
    assert len(got) == 1 and got[0].endswith("inv: symbol pin a removed; inv: symbol pin b removed; inv: symbol pin c "
                                             "removed and 3 more: raise [package] version, or undo the change"), got


def test_an_index_line_of_an_unreachable_repository_is_read_from_the_publishers_own_offline(tmp_path, monkeypatch):
    url = "https://example.invalid/acme/analog_ip.git"
    w = World(tmp_path)
    w.default()
    store, prj, d = _lib(tmp_path)
    c100 = _version(prj, d, "1.0.0")
    line = {**_line(prj, "1.0.0", c100), "git": url}
    w.append(line)
    ix.Index(str(w.index)).update()
    _at(d, "inv.sym").write_text(_sym(("a", -40, 0, "in")))
    _manifest(d, _mf("1.0.2", repo=url))
    _release(prj, "1.0.2")
    _git(prj.path, "tag", "v1.0.2")
    assert cas.read_tree(line["tree"]) is None                          # the store has no record of the tree
    real = gitsrc.fetch

    def fetch(u, *a, **k):
        assert "example.invalid" not in str(u), "fetched the line's repository"
        return real(u, *a, **k)
    monkeypatch.setattr(gitsrc, "fetch", fetch)
    monkeypatch.setenv("GIT_SSH_COMMAND", "false")
    sv = _check(store, prj, d, "1.0.2")["semver"]
    assert (sv["previous"]["version"], sv["previous"]["source"], sv["previous"]["commit"]) == ("1.0.0", "index", c100)
    assert sv["previous"]["tree"] == line["tree"]
    assert _kinds(sv) == [("inv", "symbol_pin_removed", "major")]


def test_a_store_record_whose_objects_are_gone_is_read_again(tmp_path):
    w = World(tmp_path)
    w.default()
    store, prj, d = _lib(tmp_path)
    c100 = _version(prj, d, "1.0.0")
    line = _line(prj, "1.0.0", c100)
    w.append(line)
    ix.Index(str(w.index)).update()
    with cas.store_lock(shared=True):
        files = gitsrc.blob_tree(str(prj.path), c100, "libs/analog_ip", "include")
        assert cas.write_tree(files) == line["tree"]
    cas.object_path(files["inv/inv.sym"][1]).unlink()                      # as a gc that left the record
    _version(prj, d, "1.0.1", {"inv.sym": _sym(("a", -40, 0, "in"), ("y", 40, 0, "out"), template="name=x1")})
    sv = _check(store, prj, d, "1.0.1")["semver"]
    assert sv["previous"]["source"] == "index"
    assert _kinds(sv) == [("inv", "symbol_changed", "patch")] and sv["passed"] is True
    assert sv["changes"][0]["detail"] == "the symbol changed, its pins did not"
    assert cas.object_path(files["inv/inv.sym"][1]).is_file()


def test_a_symbol_whose_store_object_cannot_be_read_is_breaking():
    from undine.store import semverdiff
    from undine.store.semver import Version
    a = semverdiff.Side(Version.parse("1.0.0"), {"inv/inv.sym": ("100644", "a" * 64)}, None)
    b = semverdiff.Side(Version.parse("1.0.1"), {"inv/inv.sym": ("100644", "b" * 64)}, None)
    rows, _, _ = semverdiff.compare(a, b)
    assert [(c.kind, c.impact, c.detail) for c in rows] == [
        ("symbol_changed", "breaking", "the symbol changed (it cannot be read or does not parse)")]


# ------------------------------------------------------------------ layouts (KLayout)


MET1, MET1_PIN, MET1_LABEL = (68, 20), (68, 16), (68, 5)
MET2, MET2_PIN, MET2_LABEL = (69, 20), (69, 16), (69, 5)


def _oas(cell: str, shapes=(), texts=(), children=(), ghosts=()) -> bytes:
    """The OASIS bytes of one cell file: boxes (layer, box in um), texts (layer, string, x, y in um), children
    (cell name, x, y) placed as empty cells (the package's own file defines them), those named in `ghosts` placed
    undefined (no file defines them)."""
    kdb = pytest.importorskip("klayout.db")
    import tempfile
    ly = kdb.Layout()
    ly.dbu = 0.001
    c = ly.create_cell(cell)
    for ld, box in shapes:
        c.shapes(ly.layer(*ld)).insert(kdb.DBox(*box))
    for ld, s, x, y in texts:
        c.shapes(ly.layer(*ld)).insert(kdb.DText(s, x, y))
    for name, x, y in children:
        k = ly.cell(name) or ly.create_cell(name)
        k.ghost_cell = name in ghosts
        c.insert(kdb.DCellInstArray(k.cell_index(), kdb.DTrans(kdb.DVector(x, y))))
    with tempfile.TemporaryDirectory() as t:
        p = Path(t) / f"{cell}.oas"
        ly.write(str(p))
        return p.read_bytes()


BASE = [(MET1, (0, 0, 1, 1)), (MET1_PIN, (0, 0, 0.5, 0.5)), (MET2, (0, 0.6, 0.4, 1))]
LABELS = [(MET1_LABEL, "y", 0.25, 0.25), (MET2_LABEL, "a", 0.2, 0.8)]


def _laid(tmp_path):
    pytest.importorskip("klayout.db")
    store, prj, d = _lib(tmp_path, {**INV, "inv.oas": _oas("inv", BASE, LABELS)})
    _version(prj, d, "1.0.0")
    return store, prj, d


def test_a_moved_layout_pin_needs_a_major_version(tmp_path):
    store, prj, d = _laid(tmp_path)
    cases = [
        ("layout_pin_moved", [(MET1, (0, 0, 1, 1)), (MET1_PIN, (0.5, 0.5, 1, 1)), (MET2, (0, 0.6, 0.4, 1))],
         [(MET1_LABEL, "y", 0.75, 0.75), LABELS[1]]),
        ("layout_pin_layer", BASE + [(MET2, (0.6, 0, 1, 0.4))], [(MET2_LABEL, "y", 0.8, 0.2), LABELS[1]]),
        ("layout_pin_removed", BASE, LABELS[1:]),
    ]
    for kind, shapes, texts in cases:
        _version(prj, d, "1.0.1", {"inv.oas": _oas("inv", shapes, texts)})
        rep = _check(store, prj, d, "1.0.1")
        assert _kinds(rep["semver"]) == [("inv", kind, "major")], (kind, rep["semver"]["changes"])
        assert rep["semver"]["passed"] is False and _problems(rep, "semver"), kind
    _git(prj.path, "tag", "-d", "v1.0.1")
    _version(prj, d, "2.0.0")
    sv = _check(store, prj, d, "2.0.0")["semver"]
    assert _kinds(sv) == [("inv", "layout_pin_removed", "major")] and sv["passed"] is True


def test_a_changed_bounding_box_is_breaking_and_another_layout_change_a_patch(tmp_path):
    store, prj, d = _laid(tmp_path)
    _version(prj, d, "1.0.1", {"inv.oas": _oas("inv", BASE + [(MET1, (2, 2, 3, 3))], LABELS)})
    sv = _check(store, prj, d, "1.0.1")["semver"]
    assert _kinds(sv) == [("inv", "layout_bbox", "major")]
    assert sv["changes"][0]["detail"] == "the layout's outline is (0, 0; 3, 3) (was (0, 0; 1, 1))"
    for what, shapes, texts, more in (
            ("a shape inside", BASE + [(MET2, (0.1, 0.6, 0.2, 0.7))], LABELS, {}),
            ("the label moved within its pin", BASE, [(MET1_LABEL, "y", 0.3, 0.3), LABELS[1]], {}),
            ("a comment text outside", BASE, LABELS + [((236, 0), "note", 5, 5)], {}),
            ("a wire joining a pin with no .pin layer", BASE + [(MET2, (0.4, 0.6, 1, 0.7))], LABELS, {}),
            ("an internal subcell redrawn", BASE, LABELS, {"sub": ((MET1, (0.1, 0.1, 0.2, 0.2)),)})):
        files = {"inv.oas": _oas("inv", shapes, texts, [("sub", 0, 0)] if more else ())}
        for name, sub in more.items():
            files[f"{name}.oas"] = _oas(name, sub)
        _version(prj, d, "1.0.1", files)
        sv = _check(store, prj, d, "1.0.1", "--previous", "1.0.0")["semver"]
        assert _kinds(sv) == [("inv", "layout_changed", "patch")], (what, sv["changes"])
        assert sv["passed"] is True, what


def test_an_internal_cell_redrawn_changes_its_exported_parent(tmp_path):
    pytest.importorskip("klayout.db")
    sub = _oas("sub", [(MET1, (0.1, 0.1, 0.2, 0.2))])
    store, prj, d = _lib(tmp_path, {**INV, "inv.oas": _oas("inv", BASE, LABELS, [("sub", 0, 0)]), "sub.oas": sub})
    _version(prj, d, "1.0.0")
    _version(prj, d, "1.0.1", {"sub.oas": _oas("sub", [(MET1, (0.1, 0.1, 0.3, 0.3))])})
    sv = _check(store, prj, d, "1.0.1")["semver"]
    assert _kinds(sv) == [("inv", "layout_changed", "patch")]
    _version(prj, d, "1.0.2", {"sub.oas": _oas("sub", [(MET1, (0.1, 0.1, 1.5, 0.3))])})
    assert _kinds(_check(store, prj, d, "1.0.2")["semver"]) == [("inv", "layout_bbox", "major")]


def test_a_new_layout_pin_needs_a_minor_version(tmp_path):
    store, prj, d = _laid(tmp_path)
    _version(prj, d, "1.0.1", {"inv.oas": _oas("inv", BASE + [(MET1_PIN, (0.6, 0.0, 1.0, 0.4))],
                                               LABELS + [(MET1_LABEL, "en", 0.8, 0.2)])})
    rep = _check(store, prj, d, "1.0.1")
    assert _kinds(rep["semver"]) == [("inv", "layout_pin_added", "minor")] and rep["semver"]["next"] == "1.1.0"
    assert rep["semver"]["passed"] is False
    _git(prj.path, "tag", "-d", "v1.0.1")
    _version(prj, d, "1.1.0")
    assert _check(store, prj, d, "1.1.0")["semver"]["passed"] is True


PRB = (235, 4)


def test_the_outline_is_the_prboundary_when_the_cell_draws_one(tmp_path):
    pytest.importorskip("klayout.db")
    base = BASE + [(PRB, (0, 0, 1.5, 1.5))]
    store, prj, d = _lib(tmp_path, {**INV, "inv.oas": _oas("inv", base, LABELS)})
    _version(prj, d, "1.0.0")
    _version(prj, d, "1.0.1", {"inv.oas": _oas("inv", base + [(MET1, (1.2, 1.2, 1.8, 1.8))], LABELS)})
    sv = _check(store, prj, d, "1.0.1")["semver"]                      # metal past the boundary: the outline holds
    assert _kinds(sv) == [("inv", "layout_changed", "patch")] and sv["passed"] is True
    _version(prj, d, "1.0.2", {"inv.oas": _oas("inv", BASE + [(PRB, (0, 0, 2, 1.5))], LABELS)})
    sv = _check(store, prj, d, "1.0.2", "--previous", "1.0.0")["semver"]
    assert _kinds(sv) == [("inv", "layout_bbox", "major")]
    assert sv["changes"][0]["detail"] == "the layout's outline is (0, 0; 2, 1.5) (was (0, 0; 1.5, 1.5))"


def test_a_subcells_prboundary_is_no_outline_of_the_cell_placing_it(tmp_path):
    kdb = pytest.importorskip("klayout.db")
    from undine.layouts import layoutpins
    ly = kdb.Layout()
    ly.dbu = 0.001
    top, sub = ly.create_cell("top"), ly.create_cell("sub")
    for ld, box in BASE:
        top.shapes(ly.layer(*ld)).insert(kdb.DBox(*box))
    sub.shapes(ly.layer(*PRB)).insert(kdb.DBox(0, 0, 0.5, 0.5))
    sub.shapes(ly.layer(*MET1)).insert(kdb.DBox(0.1, 0.1, 0.4, 0.4))
    top.insert(kdb.DCellInstArray(sub.cell_index(), kdb.DTrans()))
    assert layoutpins.outline(ly, sub, PRB) == (0.0, 0.0, 0.5, 0.5)
    assert layoutpins.outline(ly, top, PRB) == (0.0, 0.0, 1.0, 1.0)  # the drawn shapes', the subcell's boundary too
    top.shapes(ly.layer(*MET1)).insert(kdb.DBox(2, 2, 3, 3))
    assert layoutpins.outline(ly, top, PRB) == (0.0, 0.0, 3.0, 3.0)  # growth past it is seen
    top.shapes(ly.layer(*PRB)).insert(kdb.DBox(0, 0, 1.5, 1.5))
    assert layoutpins.outline(ly, top, PRB) == (0.0, 0.0, 1.5, 1.5)  # its own boundary rules


def test_a_layout_that_cannot_be_read_is_a_problem_naming_no_temporary_path(tmp_path):
    store, prj, d = _laid(tmp_path)
    _version(prj, d, "1.0.1", {"inv.oas": b"not oasis"})
    rep = _check(store, prj, d, "1.0.1")
    got = _problems(rep, "semver")
    assert len(got) == 1 and got[0].startswith("1.0.1: its layouts cannot be read (") and "inv.oas" in got[0], got
    assert (rep["semver"]["state"], rep["semver"]["why"], rep["semver"]["passed"]) == ("error", got[0], False)
    data = (prj.path / ".undine" / "check" / "analog_ip-1.0.1" / checkreport.FILE).read_bytes()
    assert b"undine-semverdiff" not in data and str(tmp_path).encode() not in data


def test_cell_pins_are_the_labels_lvs_takes(tmp_path):
    kdb = pytest.importorskip("klayout.db")
    from undine.checks import verify
    from undine.layouts import layoutpins
    from undine.pdks import pdkprofile
    prof = pdkprofile.for_pdk("sky130A", "sky130")
    ly = kdb.Layout()
    ly.dbu = 0.001
    top, sub = ly.create_cell("top"), ly.create_cell("sub")
    for ld, box in BASE:
        top.shapes(ly.layer(*ld)).insert(kdb.DBox(*box))
    for ld, s, x, y in LABELS + [(MET1_LABEL, "off", 5, 5), (MET2_LABEL, "edge", 0.4005, 0.8)]:
        top.shapes(ly.layer(*ld)).insert(kdb.DText(s, x, y))
    sub.shapes(ly.layer(*MET1)).insert(kdb.DBox(2, 2, 3, 3))
    sub.shapes(ly.layer(*MET1_LABEL)).insert(kdb.DText("inner", 2.5, 2.5))
    top.insert(kdb.DCellInstArray(sub.cell_index(), kdb.DTrans()))
    gds = tmp_path / "top.gds"
    ly.write(str(gds))
    (tmp_path / "pin_labels.json").write_text(json.dumps(verify.pin_label_pairs(prof)))
    got = layoutpins.cell_pins(ly, top, layoutpins.pin_layers(prof))
    assert {n.upper() for n in got} == verify._top_labels(gds, "top")
    names = {n.upper() for n in got}
    assert {"Y", "A"} <= names and not {"OFF", "INNER"} & names
    assert got["y"][0].boxes == ((0.0, 0.0, 0.5, 0.5),) and got["a"][0].boxes == ((0.0, 0.6, 0.4, 1.0),)


def _with_variant(d: Path, variant: str) -> None:
    """inv.oas placing a generated PCell variant (its own .oas, with sdl.PCELL_META) of the same geometry, whatever
    its name."""
    kdb = pytest.importorskip("klayout.db")
    from undine.layouts import layoutstore, sdl
    ly = kdb.Layout()
    ly.dbu = 0.001
    v = ly.create_cell(variant)
    v.shapes(ly.layer(*MET1)).insert(kdb.DBox(0.1, 0.1, 0.3, 0.3))
    v.add_meta_info(kdb.LayoutMetaInfo(sdl.PCELL_META, "{'pcell': 'mim_cap'}", None, True))
    inv = ly.create_cell("inv")
    for ld, box in BASE:
        inv.shapes(ly.layer(*ld)).insert(kdb.DBox(*box))
    for ld, t, x, y in LABELS:
        inv.shapes(ly.layer(*ld)).insert(kdb.DText(t, x, y))
    inv.insert(kdb.DCellInstArray(v.cell_index(), kdb.DTrans()))
    layoutstore.write(d, ly, {})


def test_a_generated_variant_regenerated_under_another_name_is_no_exported_cell_without_exports(tmp_path):
    pytest.importorskip("klayout.db")
    store, prj, d = _lib(tmp_path)
    _with_variant(d, "var_a")
    _version(prj, d, "1.0.0", exports=None)
    _at(d, "var_a.oas").unlink()
    _with_variant(d, "var_b")
    _version(prj, d, "1.0.1", exports=None)
    rep = _check(store, prj, d, "1.0.1")
    assert (rep["cells"]["var_b"]["exported"], rep["cells"]["var_b"]["generated"]) == (False, True)
    sv = rep["semver"]
    assert not [c for c in sv["changes"] if c["cell"] in ("var_a", "var_b")], sv["changes"]
    assert sv["passed"] is True and _problems(rep, "semver") == []
    # a layout-only cell that is no variant (no meta information) stays exported: its removal is breaking
    _at(d, "pad.oas").write_bytes(_oas("pad", [(MET1, (0, 0, 1, 1))]))
    _version(prj, d, "1.0.2", exports=None)
    _version(prj, d, "1.0.3", gone=("pad.oas",), exports=None)
    assert _kinds(_check(store, prj, d, "1.0.3")["semver"]) == [("pad", "removed", "major")]


def test_layouts_placing_a_cell_the_package_lacks_are_warned_of(tmp_path):
    pytest.importorskip("klayout.db")
    store, prj, d = _lib(tmp_path, {**INV, "inv.oas": _oas("inv", BASE, LABELS, [("ext_cell", 0, 0)],
                                                                  ("ext_cell",))})
    _version(prj, d, "1.0.0")
    _version(prj, d, "1.0.1", {"inv.oas": _oas("inv", BASE + [(MET2, (0.1, 0.6, 0.2, 0.7))], LABELS,
                                               [("ext_cell", 0, 0)], ("ext_cell",))})
    rep = _check(store, prj, d, "1.0.1")
    assert _kinds(rep["semver"]) == [("inv", "layout_changed", "patch")]
    assert "the layouts place ext_cell, which the package does not hold: the outlines leave them out" in \
        [w["message"] for w in rep["warnings"] if w["check"] == "semver"]


def test_layout_pins_are_not_compared_without_pin_label_layers(tmp_path, monkeypatch):
    from dataclasses import replace

    from undine.pdks import pdkprofile
    store, prj, d = _laid(tmp_path)
    _version(prj, d, "1.0.1", {"inv.oas": _oas("inv", BASE, LABELS[1:])})      # pin y's label gone
    real = pdkprofile.for_pdk
    monkeypatch.setattr(pdkprofile, "for_pdk", lambda *a, **k: replace(real(*a, **k), pin_label_layers=()))
    rep = _check(store, prj, d, "1.0.1")
    assert _kinds(rep["semver"]) == [("inv", "layout_changed", "patch")]
    assert "layout pins are not compared: the package names no PDK whose profile has pin label layers ([pdk] " \
           "family)" in [w["message"] for w in rep["warnings"] if w["check"] == "semver"]
