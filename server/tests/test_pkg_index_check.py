"""Phase 5 of docs/design/packages.md, the index's own CI: `pkg index check` (store/indexcheck.py) over a checkout of
an index, and the workflow file an index repository adds (`pkg index workflow`). The releases are made as a publisher
makes them (`pkg check` with a stand-in for the runs, then the line `pkg pack` writes); the index, the package
repositories and every git URL are local, and the report's https URL is served by a stand-in for the download.
Nothing touches GitHub or the network (decision 28)."""
import argparse
import dataclasses
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_pkg_index import SYM, World, _commit, _git, _tools_here  # noqa: E402,F401
from test_pkg_publish import HEAD, _basic, _clean, _cli, _library, _manifest, _release, _runner  # noqa: E402
from undine import pkgcli  # noqa: E402
from undine.store import checkreport, indexcheck, pkgsource  # noqa: E402
from undine.store import index as ix  # noqa: E402

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="needs git")

REL = "an/al/analog_ip.jsonl"


@pytest.fixture(autouse=True)
def _store(fresh_store):
    return fresh_store


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _text(*lines: ix.Line) -> bytes:
    return b"".join(ix.line_text(x).encode() + b"\n" for x in lines)


class Ix:
    """An index (World's, the default one) and the package analog_ip of project p (test_pkg_publish's library) whose
    releases are checked by `pkg check` (the runs a stand-in) and lined as `pkg pack` writes them; `served`: the
    report URLs the stand-in download serves."""

    def __init__(self, tmp_path: Path, monkeypatch, capsys, cells: dict[str, str] | None = None):
        from undine.checks import pkgcheck
        self.tmp, self.capsys = tmp_path, capsys
        self.w = World(tmp_path)
        self.w.default()
        self.index = self.w.index
        self.url = str(self.index)
        self.base = _git(self.index, "rev-parse", "--abbrev-ref", "HEAD")
        self.store, self.prj, self.d = _library(tmp_path, cells)
        monkeypatch.setattr(pkgcheck, "run", _runner(_clean))
        self.served: dict[str, bytes] = {}
        self.fetched: list[str] = []
        monkeypatch.setattr(indexcheck, "fetch_report", self.fetch)

    def fetch(self, url: str) -> bytes:
        self.fetched.append(url)
        if url not in self.served:
            raise indexcheck.ReportFetchError("nothing there (HTTP 404 or 410)")
        return self.served[url]

    def release(self, version: str = "1.0.0", manifest: str | None = None) -> tuple[ix.Line, bytes]:
        """Tags and checks a release; returns its line (its report served) and the report's bytes."""
        _manifest(self.d, manifest or _basic(version=version, repository=str(self.prj.path)))
        _release(self.prj, version, tag=f"v{version}")
        assert _cli(self.store, "check", str(self.d)) == 0, self.capsys.readouterr().out
        self.capsys.readouterr()
        data = (self.prj.path / ".undine" / "check" / f"analog_ip-{version}" / checkreport.FILE).read_bytes()
        return self.line_of(data), data

    def line_of(self, data: bytes, manifest=None) -> ix.Line:
        src = pkgsource.locate(str(self.d), self.store)
        if manifest is not None:
            src.manifest = manifest
        tag, commit = pkgsource.at_tag(src)
        t = pkgsource.tree(str(src.top), commit, src.subdir, tag)
        check = {"url": f"https://example.org/analog_ip/{tag}/undine-check.json", "sha256": _sha(data)}
        line = pkgsource.line_for(src, commit, t, self.url, check)
        self.served[check["url"]] = data
        return line

    def serve(self, line: ix.Line, report: dict) -> ix.Line:
        """`line` linking `report` (served at a URL of its own)."""
        data = checkreport.dumps(report)
        url = f"https://example.org/r/{_sha(data)[:12]}.json"
        self.served[url] = data
        return dataclasses.replace(line, check={"url": url, "sha256": _sha(data)})

    def land(self, files: dict[str, bytes]) -> None:
        """Commits files onto the index's default branch (merged before the pull request)."""
        _git(self.index, "checkout", "-q", self.base)
        self._write(files)
        _git(self.index, "commit", "-qm", "landed", "--allow-empty")

    def propose(self, files: dict[str, bytes | None]) -> None:
        """The pull request: a branch pr from the default branch with `files` written (None: removed)."""
        _git(self.index, "checkout", "-q", "-B", "pr", self.base)
        self._write(files)
        _git(self.index, "commit", "-qm", "pr", "--allow-empty")

    def _write(self, files: dict[str, bytes | None]) -> None:
        for rel, data in files.items():
            p = self.index / rel
            if data is None:
                _git(self.index, "rm", "-q", rel)
                continue
            p.parent.mkdir(parents=True, exist_ok=True)
            if p.is_symlink():
                p.unlink()
            p.write_bytes(data)
        _git(self.index, "add", "-A")

    def check(self, *argv: str, url: str | None = None) -> tuple[int, dict]:
        code = _cli(self.store, "index", "check", str(self.index), *(argv or ("--base", self.base)), "--url",
                    url or self.url, "--json")
        return code, json.loads(self.capsys.readouterr().out)

    def text(self, *argv: str, url: str | None = None) -> tuple[int, str]:
        code = _cli(self.store, "index", "check", str(self.index), *(argv or ("--base", self.base)), "--url",
                    url or self.url)
        return code, self.capsys.readouterr().out


def _messages(got: dict, check: str | None = None, kind: str = "problems") -> list[str]:
    out = [p["message"] for p in got[kind] if check in (None, p["check"])]
    for f in got["files"]:
        out += [p["message"] for p in f[kind] if check in (None, p["check"])]
    for x in got["lines"]:
        out += [p["message"] for p in x[kind] if check in (None, p["check"])]
    return out


def _canonical(line: ix.Line, **change) -> ix.Line:
    return dataclasses.replace(line, **change)


# ------------------------------------------------------------------ the report (the phase 5 row)


def test_index_check_refuses_a_report_whose_sha256_commit_or_tree_differs_from_the_line(tmp_path, monkeypatch,
                                                                                        capsys):
    g = Ix(tmp_path, monkeypatch, capsys)
    line, data = g.release()
    g.propose({REL: _text(line)})
    code, got = g.check()
    assert code == 0 and got["passed"] is True, got
    assert [(x["change"], x["passed"], x["tag"], x["line"]) for x in got["lines"]] == [("added", True, "v1.0.0", 1)]
    row = got["lines"][0]
    assert row["tree"] == {"line": line.tree, "got": line.tree} and row["size"]["got"] == line.size
    assert row["report"] == {"url": line.check["url"], "sha256": _sha(data), "got": _sha(data), "passed": True}
    assert got["index"]["mode"] == "changes" and got["files"] == [
        {"path": REL, "status": "added", "warnings": [], "problems": []}]
    code, out = g.text()
    assert code == 0 and out.splitlines()[-1] == "passes"
    assert f"line {REL}:1 analog_ip 1.0.0 (added)" in out and f"  tree     {line.tree} matches" in out
    assert f"  report   {line.check['url']}: sha256 matches, passes" in out

    other = b"{}\n"                                       # the line's sha256 is that of other bytes
    g.propose({REL: _text(_canonical(line, check={**line.check, "sha256": _sha(other)}))})
    code, got = g.check()
    assert code == 1 and f"the report's SHA-256 is {_sha(data)}, the line says {_sha(other)}" in _messages(got,
                                                                                                          "report")
    rep = json.loads(data)
    wrong = "e" * 40
    g.propose({REL: _text(g.serve(line, {**rep, "package": {**rep["package"], "commit": wrong}}))})
    code, got = g.check()
    assert code == 1 and f"the report is for commit {wrong!r}, the line names {line.commit!r}" in _messages(got)
    tree = "sha256:" + "f" * 64
    g.propose({REL: _text(g.serve(line, {**rep, "package": {**rep["package"], "tree": tree}}))})
    code, got = g.check()
    assert code == 1 and f"the report is for tree {tree!r}, the line names {line.tree!r}" in _messages(got)
    fail = {"check": "drc", "cell": "inv", "message": "3 violations"}
    g.propose({REL: _text(g.serve(line, {**rep, "problems": [fail], "passed": False}))})
    code, got = g.check()
    assert code == 1 and "the report does not pass: 1 problem(s), the first: 3 violations" in _messages(got)
    g.served.pop(line.check["url"])
    g.propose({REL: _text(line)})
    code, got = g.check()
    assert code == 1 and _messages(got, "report") == [
        f"cannot download {line.check['url']}: nothing there (HTTP 404 or 410)"]
    g.propose({REL: _text(_canonical(line, check=None))})
    code, got = g.check()
    assert "no check: a line links its publisher's check report (`pkg publish` writes it)" in _messages(got)
    g.propose({REL: _text(g.serve(line, {**rep, "package": {**rep["package"], "subdir": "other"}}))})
    code, got = g.check()
    assert code == 1 and _messages(got, "report") == [
        f"the report is for subdir 'other', the line names {line.subdir!r}"]
    g.propose({REL: _text(g.serve(line, {**rep, "package": {**rep["package"], "tag": "v9.9.9"}}))})
    code, got = g.check()
    assert code == 1 and _messages(got, "tag") == ["the report's tag 'v9.9.9' is neither v1.0.0 nor analog_ip-v1.0.0"]
    untagged = {k: v for k, v in rep["package"].items() if k != "tag"}
    g.propose({REL: _text(g.serve(line, {**rep, "package": untagged}))})
    code, got = g.check()
    assert code == 1 and _messages(got, "tag") == ["the report names no tag"]


def test_the_report_names_the_lines_repository(tmp_path, monkeypatch, capsys):
    from undine.store import gitsrc
    g = Ix(tmp_path, monkeypatch, capsys)
    line, data = g.release()
    rep = json.loads(data)
    git = "https://example.org/acme/analog_ip.git"                  # in a local index: https is fine, not fetched
    monkeypatch.setattr(pkgsource, "served", lambda url, tag: line.commit)
    monkeypatch.setattr(pkgsource, "tree", lambda *a, **k: (_ for _ in ()).throw(gitsrc.GitSourceError("stub")))
    g.propose({REL: _text(_canonical(line, git=git))})
    code, got = g.check()
    assert code == 1 and _messages(got, "report") == [
        f"the report is for repository {rep['package']['repository']!r}, the line names {git!r}"]
    ok = g.serve(_canonical(line, git=git), {**rep, "package": {**rep["package"], "repository": git}})
    g.propose({REL: _text(ok)})
    code, got = g.check()
    assert _messages(got, "report") == [] and _messages(got, "tree") == [f"cannot read {git} @ {line.commit[:12]}: stub"]


def test_summary_is_appended_and_python_m_undine_runs_the_check(tmp_path, monkeypatch, capsys):
    g = Ix(tmp_path, monkeypatch, capsys)
    line, _ = g.release()
    g.propose({REL: _text(line)})
    md = tmp_path / "s.md"
    for _ in range(2):
        assert _cli(g.store, "index", "check", str(g.index), "--base", g.base, "--url", g.url, "--summary",
                    str(md)) == 0
    capsys.readouterr()
    text = md.read_text()
    assert text.count("## Undine index check") == 2 and text.count("**Passes.**") == 2
    assert text.count("| `analog_ip` | `1.0.0` | added | matches | passes | 0 | passed |") == 2
    g.propose({REL: _text(_canonical(line, size=line.size + 1))})
    assert _cli(g.store, "index", "check", str(g.index), "--base", g.base, "--url", g.url, "--summary",
                str(md)) == 1
    capsys.readouterr()
    assert "**1 problem(s): the index CI does not pass.**" in md.read_text()
    fresh = World(tmp_path, "fresh")                       # config.json alone: no PDK, no project store needed
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
    out = subprocess.run([sys.executable, "-m", "undine", "pkg", "index", "check", ".", "--all", "--url",
                          "https://example.org/acme/undine-index.git", "--json"], cwd=fresh.index, env=env,
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout)
    assert (got["passed"], got["index"]["mode"], got["lines"]) == (True, "all", [])
    out = subprocess.run([sys.executable, "-m", "undine", "pkg", "index", "check", ".", "--base", "nope"],
                         cwd=fresh.index, env=env, capture_output=True, text=True, timeout=120)
    assert out.returncode == 1 and "--base nope is not a commit here" in out.stdout + out.stderr


def test_a_deeply_nested_line_or_report_is_that_lines_problem(tmp_path, monkeypatch, capsys):
    g = Ix(tmp_path, monkeypatch, capsys)
    line, _ = g.release()
    md = tmp_path / "s.md"
    deep = b"[" * 30000 + b"]" * 30000                   # under MAX_LINE: json.loads recurses past its limit
    g.propose({REL: _text(line) + deep + b"\n"})
    code, got = g.check("--base", g.base, "--summary", str(md))
    assert code == 1 and _messages(got, "lines") == [f"{REL}:2: not JSON: nested too deeply"]
    assert "**1 problem(s): the index CI does not pass.**" in md.read_text()
    url = "https://example.org/r/deep.json"
    g.served[url] = deep
    g.propose({REL: _text(_canonical(line, check={"url": url, "sha256": _sha(deep)}))})
    code, got = g.check()
    assert code == 1 and _messages(got, "report") == ["the report is not JSON (nested too deeply)"]
    g.land({REL: deep + b"\n"})                    # merged by hand: --all still gives every result
    code, got = g.check("--all")
    assert code == 1 and _messages(got, "lines") == [f"{REL}:1: not JSON: nested too deeply"]


def test_index_check_refuses_a_line_whose_tree_size_or_tag_is_not_the_commits(tmp_path, monkeypatch, capsys):
    g = Ix(tmp_path, monkeypatch, capsys)
    line, _ = g.release()
    fake = "sha256:" + "0" * 64
    g.propose({REL: _text(_canonical(line, tree=fake))})
    code, got = g.check()
    assert code == 1 and (f"the files at {line.commit[:12]} (subdir libs/analog_ip) hash to {line.tree}, the line "
                          f"says {fake}") in _messages(got, "tree")
    g.propose({REL: _text(_canonical(line, size=line.size + 1))})
    code, got = g.check()
    assert _messages(got, "size") == [f"the files at {line.commit[:12]} are {line.size} bytes, the line says "
                                      f"{line.size + 1}"]
    (g.d / "inv" / "inv.sym").write_text(SYM + "* later\n")              # the tag moved to another commit
    moved = _release(g.prj)
    _git(g.prj.path, "tag", "-f", "v1.0.0", moved)
    g.propose({REL: _text(line)})
    code, got = g.check()
    assert code == 1 and _messages(got, "tag") == [
        f"{line.git} serves v1.0.0 at {moved[:12]}, the line names {line.commit[:12]}: the tag moved or was not "
        "pushed"]
    assert got["lines"][0]["tree"]["got"] == line.tree                  # read by commit: the consumer's own path
    _git(g.prj.path, "tag", "-d", "v1.0.0")
    code, got = g.check()
    assert "serves v1.0.0 at no commit (no such tag)" in _messages(got, "tag")[0]


def test_a_failure_to_read_one_line_is_that_lines_problem(tmp_path, monkeypatch, capsys):
    g = Ix(tmp_path, monkeypatch, capsys)
    line, _ = g.release()

    def broken(url, tag):
        raise pkgsource.PackageSourceError(f"{url}: cannot be read (connection refused)")
    monkeypatch.setattr(pkgsource, "served", broken)
    monkeypatch.setattr(pkgsource, "tree", lambda *a, **k: (_ for _ in ()).throw(KeyError("boom")))
    g.propose({REL: _text(line)})
    code, got = g.check()
    assert code == 1 and _messages(got, "tag") == [f"{line.git}: cannot be read (connection refused)"]
    assert _messages(got, "check") == ["cannot be checked: KeyError: 'boom'"]
    assert got["lines"][0]["report"]["passed"] is True


# ------------------------------------------------------------------ what a pull request may change


def test_a_yank_pr_may_change_only_the_yanked_value_of_an_existing_line(tmp_path, monkeypatch, capsys):
    g = Ix(tmp_path, monkeypatch, capsys)
    line, _ = g.release()
    second = _canonical(line, vers=ix.Version.parse("1.0.1"))
    base = _text(line, second)
    g.land({REL: base})
    shutil.rmtree(g.prj.path)                                  # nothing to fetch: a yank reads no repository
    g.propose({REL: ix.yank_rewrite(base, "analog_ip", "1.0.0")})
    code, got = g.check()
    assert code == 0, got
    assert [(x["line"], x["vers"], x["change"], x["passed"]) for x in got["lines"]] == [(1, "1.0.0", "yanked", True)]
    assert g.fetched == [] and got["lines"][0]["report"] is None
    code, out = g.text()
    assert f"line {REL}:1 analog_ip 1.0.0 (yanked): only yanked changed" in out and "1 yanked" in out
    yanked = ix.yank_rewrite(base, "analog_ip", "1.0.1")
    g.land({REL: yanked})
    g.propose({REL: ix.yank_rewrite(yanked, "analog_ip", "1.0.1", yanked=False)})
    code, got = g.check()
    assert code == 0 and got["lines"][0]["change"] == "unyanked"
    assert _messages(got, "yanked", "warnings") == ["un-yanked: resolution may choose this version again"]
    g.land({REL: base})

    def refused(data: bytes | None, said: str) -> None:
        g.propose({REL: data})
        code, got = g.check()
        assert code == 1 and any(said in m for m in _messages(got, None)), got
    beyond = "an existing line changed beyond its yanked value"
    yank_and_commit = ix.yank_rewrite(base, "analog_ip", "1.0.0").replace(line.commit.encode(), b"a" * 40)
    refused(yank_and_commit, f"{REL}:1: {beyond}")
    spaced = base.replace(b'"yanked":false}\n', b'"yanked": true}\n', 1)          # the same yank, spaced otherwise
    refused(spaced, f"{REL}:1: {beyond}")
    refused(_text(second), "1.0.0 removed: an index keeps every version")
    refused(_text(second, line), f"{REL}:1: {beyond}")                             # two lines swapped
    refused(None, f"{REL}: deleted: an index keeps every package file")
    refused(base + b"\n", f"{REL}:3: a blank line")
    refused(base + ix.line_text(_canonical(line, vers=ix.Version.parse("1.0.2"))).encode() + b"\r\n",
            f"{REL}:3: a CR")
    refused(base + ix.line_text(_canonical(line, vers=ix.Version.parse("1.0.2"))).encode(),
            "does not end in a newline")
    accented = ix.line_text(_canonical(line, vers=ix.Version.parse("1.0.2"), description="x\u00e9")).encode()
    refused(base + accented.replace("\u00e9".encode(), b"\xff") + b"\n", f"{REL}:3: not UTF-8")
    bare = base[:-1]                                           # a base with no final newline: yank keeps it so
    g.land({REL: bare})
    g.propose({REL: ix.yank_rewrite(bare, "analog_ip", "1.0.1")})
    code, got = g.check()
    assert code == 0 and [(x["line"], x["change"]) for x in got["lines"]] == [(2, "yanked")], got
    g.propose({REL: ix.yank_rewrite(bare, "analog_ip", "1.0.1").replace(line.commit.encode(), b"a" * 40, 1)})
    code, got = g.check()
    assert code == 1 and any(f"{REL}:1: {beyond}" in m for m in _messages(got)), got


def test_index_check_name_and_path_rules(tmp_path, monkeypatch, capsys):
    g = Ix(tmp_path, monkeypatch, capsys)
    line, _ = g.release()
    good = _text(line)

    def found(files, said: str, kind: str = "problems", code_: int = 1) -> dict:
        g.propose(files)
        code, got = g.check()
        assert code == code_ and any(said in m for m in _messages(got, None, kind)), (said, got)
        return got
    found({"xx/yy/analog_ip.jsonl": good}, "xx/yy/analog_ip.jsonl is not where a package of that name lives "
          f"({REL}): the index would never read it")
    found({"an/al/Analog-IP.jsonl": good}, "'Analog-IP' is not a package name")
    found({"bi/as/bias_gen.jsonl": good}, "bi/as/bias_gen.jsonl:1: a line for analog_ip in the file of bias_gen")
    found({"config.json": b'{"name": "x", "format": 1}\n'}, "config.json is the index's own")
    found({".github/workflows/undine-index.yml": b"name: x\n"}, ".github/workflows/undine-index.yml: the index's CI "
          "and settings change only by the index's owner")
    dup = ix.line_text(line).replace('"git":', f'"commit":"{"a" * 40}","git":', 1)
    found({REL: dup.encode() + b"\n"}, "not written as pkg publish writes it")
    got = found({REL: good, "README.md": b"hello\n"}, "README.md: not a package file: not checked; the reviewer "
                "reads it", "warnings", 0)
    assert got["passed"] is True
    devices = _canonical(line, name="devices")
    found({ix.rel_path("devices"): _text(devices)}, "devices is reserved (Xschem's devices library)")
    g.propose({})
    (g.index / "an" / "al").mkdir(parents=True)
    (g.index / "target.jsonl").write_bytes(good)
    os.symlink("../../target.jsonl", g.index / REL)
    _git(g.index, "add", "-A")
    _git(g.index, "commit", "-qm", "link")
    code, got = g.check()
    assert code == 1 and f"{REL} is a symbolic link, not a regular file" in _messages(got, "path")
    _git(g.index, "checkout", "-q", g.base)
    _git(g.index, "merge", "-q", "--ff-only", "pr")              # landed by hand: --all refuses it too
    code, got = g.check("--all")
    assert code == 1 and f"{REL} is a symbolic link, not a regular file" in _messages(got, "path")
    _git(g.index, "reset", "-q", "--hard", "HEAD^1")
    found({REL: _text(_canonical(line, yanked=True))}, "a new version is listed not yanked: yank it in another pull "
          "request")
    g.land({REL: good})                                          # analog_ip listed, from the project's repository
    other = _commit(tmp_path / "other", {"x/x.sym": SYM}, "other", "v1.0.0")
    close = _canonical(line, name="analogip", git=str(tmp_path / "other"), commit=other, subdir=None)
    found({ix.rel_path("analogip"): _text(close)}, "analogip is too close to analog_ip, which the index lists from "
          "another repository")


def test_a_new_version_from_another_repository_is_refused(tmp_path, monkeypatch, capsys):
    g = Ix(tmp_path, monkeypatch, capsys)
    first, _ = g.release()
    g.land({REL: _text(first)})
    fork = tmp_path / "fork"
    _git(tmp_path, "clone", "-q", str(g.prj.path), str(fork))
    line, data = g.release("1.1.0")
    moved = _canonical(line, git=str(fork))
    _git(fork, "fetch", "-q", "--tags", str(g.prj.path))
    g.propose({REL: _text(first, moved)})
    code, got = g.check()
    assert code == 1 and _messages(got, "repository") == [
        f"analog_ip 1.0.0 comes from {first.git}, this version from {fork}: a package keeps its repository; a move is "
        "merged by the index's owner, by hand"]
    g.propose({REL: _text(first, line)})
    code, got = g.check()
    assert code == 0, got
    g.propose({REL: _text(first, _canonical(line, subdir=None))})
    code, got = g.check()
    assert "analog_ip 1.0.0 is in subdir libs/analog_ip, this version in None" in _messages(got, "repository",
                                                                                           "warnings")


def test_a_new_version_keeps_the_repository_of_the_newest_listed_one(tmp_path, monkeypatch, capsys):
    g = Ix(tmp_path, monkeypatch, capsys)
    first, _ = g.release()
    fork = tmp_path / "fork"
    _git(tmp_path, "clone", "-q", str(g.prj.path), str(fork))
    second, _ = g.release("1.1.0")
    _git(fork, "fetch", "-q", "--tags", str(g.prj.path))
    moved = _canonical(second, git=str(fork))
    g.land({REL: _text(first, moved)})                     # the index's owner merged the move to the fork
    third, _ = g.release("1.2.0")
    _git(fork, "fetch", "-q", "--tags", str(g.prj.path))
    g.propose({REL: _text(first, moved, _canonical(third, git=str(fork)))})
    code, got = g.check()
    assert _messages(got, "repository") == [] and _messages(got, "name") == [], got   # (its manifest names the
    g.propose({REL: _text(first, moved, third)})                                          # project's: not a move)
    code, got = g.check()
    assert code == 1 and _messages(got, "repository") == [
        f"analog_ip 1.1.0 comes from {fork}, this version from {third.git}: a package keeps its repository; a move is "
        "merged by the index's owner, by hand"]


def test_a_local_or_credentialed_url_is_refused_in_a_remote_index(tmp_path, monkeypatch, capsys):
    g = Ix(tmp_path, monkeypatch, capsys)
    line, _ = g.release()
    g.propose({REL: _text(line)})
    code, got = g.check(url="https://example.org/acme/undine-index.git")
    assert code == 1 and _messages(got, "url") == [f"git {line.git}: a local path: a consumer of the index cannot "
                                                   "fetch it"]
    assert got["lines"][0]["tree"]["got"] is None and g.fetched == [line.check["url"]]
    for git, said in (("http://example.org/a.git", "a http:// URL, not https"),
                      ("https://me:tok@example.org/a.git", "holds a user or password"),
                      ("git@example.org:me/a.git", "an scp-style ssh URL"),
                      ("git://example.org/a.git", "a git:// URL, not https")):
        g.propose({REL: _text(_canonical(line, git=git))})
        code, got = g.check(url="https://example.org/acme/undine-index.git")
        assert code == 1 and any(said in m for m in _messages(got, "url")), (git, got)
        assert got["lines"][0]["tree"]["got"] is None                         # nothing fetched from it
        assert not any("tok@" in m for m in _messages(got, "url"))            # the password is not repeated
    for index, said in (("/tmp/x", "deps.bias.index /tmp/x: a local path: a consumer of the index cannot "
                                   "fetch it"),
                        ("http://example.org/i.git", "deps.bias.index http://example.org/i.git: a http:// URL, not "
                                                     "https: a consumer fetches anonymously over https")):
        dep = ix.Dep("bias", "bias_gen", ix.Req.parse("^0.3"), index)
        g.propose({REL: _text(_canonical(line, git="https://example.org/a.git", deps=(dep,)))})
        monkeypatch.setattr(pkgsource, "served", lambda url, tag: None)
        monkeypatch.setattr(pkgsource, "tree", lambda *a, **k: (_ for _ in ()).throw(KeyError("not fetched")))
        code, got = g.check(url="https://example.org/acme/undine-index.git")
        assert code == 1 and _messages(got, "url") == [said], got


# ------------------------------------------------------------------ the tree's code, manifest and dependencies


CODE = ('.include models.spice\n.control\nshell ls\nrun\n.endc\n'
        '.include $PDK_ROOT/$PDK/libs.tech/ngspice/corners/tt.spice\n')


def test_index_check_lists_code_blocks_and_rtl_and_flags_the_refused(tmp_path, monkeypatch, capsys):
    cells = {"inv.sch": HEAD, "inv.sym": SYM,
             "tb.sch": HEAD + "C {devices/code_shown.sym} 0 0 0 0 {name=s1 value=\"" + CODE + "\"}\n"}
    g = Ix(tmp_path, monkeypatch, capsys, cells)
    (g.d / "rtl").mkdir()
    (g.d / "rtl" / "a.v").write_text('module a; initial $system("ls"); endmodule\n')
    more = _basic(repository=str(g.prj.path)).replace('include = ["*/*.sch", "*/*.sym"]', 'include = ["*/*.sch", "*/*.sym", '
                                                      '"rtl/**"]')
    line, data = g.release(manifest=more)
    g.propose({REL: _text(line)})
    code, got = g.check()
    assert code == 0, got
    c = got["lines"][0]["code"]
    assert (c["blocks"], c["rtl"], c["refused"]) == (3, 1, 2)                 # the PDK include passes here
    warned = _messages(got, "code", "warnings")
    assert "tb/tb.sch s1 value line 2 control: the trust rule refuses it in a consumer until trusted" in warned
    assert "rtl/a.v (rtl_system): the trust rule refuses it in a consumer until trusted" in warned
    assert "1 block(s) or RTL file(s) judged otherwise by the trust rule here than in the report (another PDK root)" \
        in warned                                                              # the publisher had no PDK installed
    rep = json.loads(data)
    lacking = {**rep, "code": {**rep["code"], "blocks": [b for b in rep["code"]["blocks"] if b["kind"] != "control"]}}
    g.propose({REL: _text(g.serve(line, lacking))})
    code, got = g.check()
    assert code == 1 and _messages(got, "code") == ["the report's code listing lacks 1 block(s) the tree has, the "
                                                    "first: tb/tb.sch s1 value line 2 control"]
    extra = {**rep, "code": {**rep["code"], "rtl": rep["code"]["rtl"] + [{"path": "rtl/b.v", "refused": False}]}}
    g.propose({REL: _text(g.serve(line, extra))})
    code, got = g.check()
    assert _messages(got, "code") == ["the report's code listing lists 1 RTL file(s) the tree does not have, the "
                                      "first: rtl/b.v"]


def test_index_check_compares_the_line_with_the_manifest_at_its_commit(tmp_path, monkeypatch, capsys):
    g = Ix(tmp_path, monkeypatch, capsys)
    line, _ = g.release()
    for change, said in ((dict(license="MIT"), 'license: the line says "MIT", the manifest\'s license makes it '
                                               '"Apache-2.0"'),
                         (dict(exports=("inv", "unit")), 'exports: the line says ["inv", "unit"]'),
                         (dict(pdk={**line.pdk, "built_with": "1" * 40}), "pdk: the line says"),
                         (dict(deps=(ix.Dep("bias", "bias_gen", ix.Req.parse("^1.0")),)), "deps: the line says")):
        g.propose({REL: _text(_canonical(line, **change))})
        code, got = g.check()
        assert code == 1 and any(said in m for m in _messages(got, "manifest")), (change, got)
    from undine.store import manifest as mf
    seen = []

    real = mf.check_files

    def check_files(m, paths, where, strict=False):
        if f" @ {line.commit[:12]}: " not in where:       # pkgsource's own call, as a consumer makes it
            return real(m, paths, where, strict)
        seen.append((sorted(paths), strict))
        raise mf._err(where, "exports.cells", "no .sym, .sch or .oas among the package's files for ghost")
    monkeypatch.setattr(mf, "check_files", check_files)
    g.propose({REL: _text(line)})
    code, got = g.check()
    assert code == 1 and _messages(got, "manifest") == [
        f"{line.git} @ {line.commit[:12]}: undine-package.toml: undine-package.toml: exports.cells: no .sym, .sch or "
        ".oas among the package's files for ghost"]
    assert seen and seen[0][1] is True and "inv/inv.sym" in seen[0][0]
    monkeypatch.undo()
    monkeypatch.setattr(indexcheck, "fetch_report", g.fetch)
    g.propose({REL: _text(_canonical(line, pdk={**line.pdk, "built_with": "1" * 40}))})
    code, got = g.check()
    assert f"the report was built with PDK {line.pdk['built_with']!r}, the line names {'1' * 40!r}" in \
        _messages(got, "report")


def test_a_git_dependency_or_a_missing_manifest_at_the_commit_is_a_problem(tmp_path, monkeypatch, capsys):
    from undine.store import manifest as mf
    g = Ix(tmp_path, monkeypatch, capsys)
    _manifest(g.d, _basic(repository=str(g.prj.path)) + '[dependencies]\nsar = { git = "https://example.org/s.git", '
              'rev = "v1" }\n')
    _release(g.prj, tag="v1.0.0")
    m = mf.from_dir(g.d, "t", strict=True)
    line = g.line_of(b"{}", dataclasses.replace(m, dependencies={}))
    g.propose({REL: _text(line)})
    code, got = g.check()
    assert any("dependencies.sar: a git dependency: a published package depends only on packages from an index" in x
               for x in _messages(got, "manifest")), got
    bare = tmp_path / "bare_pkg"
    commit = _commit(bare, {"analog_ip_cell/analog_ip_cell.sym": SYM}, "no manifest", "v1.0.0")
    t = pkgsource.tree(str(bare), commit, None, "v1.0.0")
    plain = ix.Line("analog_ip", ix.Version.parse("1.0.0"), str(bare), commit, t.hash, g.url, size=t.size)
    g.propose({REL: _text(plain)})
    code, got = g.check()
    assert _messages(got, "manifest") == [f"{bare} @ {commit[:12]}: no undine-package.toml (subdir None): a published "
                                          "package has one"]


def test_index_check_solves_a_new_lines_dependencies_in_this_index(tmp_path, monkeypatch, capsys):
    g = Ix(tmp_path, monkeypatch, capsys)
    g.w.publish("sar_common", "1.2.0")
    g.base = _git(g.index, "rev-parse", "--abbrev-ref", "HEAD")
    other = World(tmp_path, "other")
    other.publish("bias_gen", "0.3.0")
    deps = (f'[dependencies]\nsar_common = {{ version = "^1.2" }}\n'
            f'bias = {{ package = "bias_gen", version = "^0.3", index = "{other.index}" }}\n'
            'nick = { package = "bias_gen", version = "^0.3", index = "acme" }\n')
    monkeypatch.setattr(ix, "configured", lambda: {"undine": g.url, "acme": str(other.index)})
    line, _ = g.release(manifest=_basic(repository=str(g.prj.path)) + deps)
    assert [(d.local, d.index) for d in line.deps] == [("sar_common", None), ("bias", str(other.index)),
                                                       ("nick", str(other.index))]
    monkeypatch.undo()                                    # the CI knows no nickname of the publisher's
    monkeypatch.setattr(indexcheck, "fetch_report", g.fetch)
    from undine.checks import pkgcheck
    monkeypatch.setattr(pkgcheck, "run", _runner(_clean))
    g.propose({REL: _text(line)})
    code, got = g.check()
    assert code == 0, got
    warned = _messages(got, None, "warnings")
    assert f"bias_gen ^0.3 as bias from {other.index}: another index: not checked here" in warned
    assert "dependencies.nick: index nickname 'acme' is the publisher's: not compared with the line" in warned
    _git(g.index, "checkout", "-q", g.base)
    g.w.yank("sar_common", "1.2.0")                       # on the default branch: the base of the next PR
    g.propose({REL: _text(line)})
    code, got = g.check()
    assert code == 1 and any("every sar_common version that matches is yanked" in m for m in _messages(got, "deps"))
    _git(g.index, "checkout", "-q", g.base)
    g.w.publish("sar_common", "1.3.0", pdk_line={"family": "sky130", "variants": ["sky130B"]})
    g.propose({REL: _text(line)})                         # the only live match is for another PDK than the line's
    code, got = g.check()
    assert code == 1 and any("no sar_common version that matches fits this project's PDK (1.3.0: " in m
                             for m in _messages(got, "deps")), _messages(got)


def test_index_check_all_checks_every_line_and_downgrades_a_yanked_ones(tmp_path, monkeypatch, capsys):
    g = Ix(tmp_path, monkeypatch, capsys)
    line, _ = g.release()
    gone = ix.Line("old_ip", ix.Version.parse("0.1.0"), str(tmp_path / "gone"), "c" * 40, "sha256:" + "d" * 64,
                   g.url, yanked=True)
    g.land({REL: _text(line), ix.rel_path("old_ip"): _text(gone), "README.md": b"x\n"})
    code, got = g.check("--all")
    assert code == 0, got
    assert got["index"]["mode"] == "all" and [(x["name"], x["change"], x["passed"]) for x in got["lines"]] == [
        ("analog_ip", "listed", True), ("old_ip", "listed", True)]
    assert any(m.startswith("(yanked) cannot read ") for m in _messages(got, "tree", "warnings"))
    g.land({ix.rel_path("old_ip"): _text(dataclasses.replace(gone, yanked=False))})
    code, got = g.check("--all")
    assert code == 1 and any(m.startswith("cannot read ") for m in _messages(got, "tree"))


def test_index_check_refuses_what_is_not_an_index_checkout(tmp_path, monkeypatch, capsys):
    g = Ix(tmp_path, monkeypatch, capsys)
    assert _cli(g.store, "index", "check", str(g.index)) == 1
    assert "error: give --base REV (the branch the pull request goes into) or --all" in capsys.readouterr().out
    plain = tmp_path / "plain"
    _commit(plain, {"README.md": "x"}, "x")
    assert _cli(g.store, "index", "check", str(plain), "--all") == 1
    assert "its config.json says format None, this Undine reads format 1: is it a package index?" in \
        capsys.readouterr().out
    newer = tmp_path / "newer"
    _commit(newer, {"config.json": '{"format": 2}'}, "x")
    assert _cli(g.store, "index", "check", str(newer), "--all") == 1
    assert "says format 2, this Undine reads format 1 (made by a newer Undine?)" in capsys.readouterr().out
    (g.index / "sub").mkdir()
    assert _cli(g.store, "index", "check", str(g.index / "sub"), "--all") == 1
    assert f"sub: not the top of its git checkout ({g.index.resolve()}): give the index clone's own directory" in \
        capsys.readouterr().out
    assert _cli(g.store, "index", "check", str(g.index), "--base", "nope") == 1
    assert "--base nope is not a commit here: fetch it (actions/checkout with fetch-depth: 0)" in \
        capsys.readouterr().out
    _git(g.index, "checkout", "-q", "--orphan", "lonely")
    _git(g.index, "commit", "-qm", "lonely")
    _git(g.index, "checkout", "-q", g.base)
    assert _cli(g.store, "index", "check", str(g.index), "--base", "lonely") == 1
    assert "--base lonely has no history in common with HEAD" in capsys.readouterr().out
    line, _ = g.release()
    g.land({".github/workflows/undine-index.yml": pkgcli.workflow_text().encode()})
    g.propose({REL: _text(line)})
    code, got = g.check("--base", "0" * 40)                 # GitHub's `before` of a first push: every file new
    assert code == 0 and got["index"]["base"] is None, got  # but the index's own files were there before
    assert [(f["path"], f["status"]) for f in got["files"]] == [(REL, "added")]
    assert [(x["name"], x["passed"]) for x in got["lines"]] == [("analog_ip", True)]
    with pytest.raises(SystemExit) as e:                  # argparse: --base and --all together
        _cli(g.store, "index", "check", str(g.index), "--base", g.base, "--all")
    assert e.value.code == 2
    capsys.readouterr()


def test_the_default_index_is_known_by_its_origin_without_dot_git(tmp_path, monkeypatch, capsys):
    assert indexcheck.same_url("https://GitHub.com/kadomoto-lab/undine-index/", ix.DEFAULT_URL)
    assert indexcheck.same_url("https://github.com/kadomoto-lab/undine-index", ix.DEFAULT_URL)
    assert not indexcheck.same_url("https://github.com/Kadomoto-lab/undine-index", ix.DEFAULT_URL)
    assert not indexcheck.same_url("https://github.com/kadomoto-lab/undine-index2", ix.DEFAULT_URL)
    g = Ix(tmp_path, monkeypatch, capsys)
    _git(g.index, "remote", "add", "origin", "https://GitHub.com/kadomoto-lab/undine-index/")
    for argv in ((), ("--url", "https://github.com/kadomoto-lab/undine-index")):
        assert _cli(g.store, "index", "check", str(g.index), "--all", *argv, "--json") == 0
        assert json.loads(capsys.readouterr().out)["index"]["url"] == ix.DEFAULT_URL
    dep = ix.Dep("sar", "sar_common", ix.Req.parse("^1.2"), "https://github.com/kadomoto-lab/undine-index")
    line = ix.Line("analog_ip", ix.Version.parse("1.0.0"), "https://example.org/a.git", "c" * 40,
                   "sha256:" + "d" * 64, ix.DEFAULT_URL, deps=(dep,))
    seen = []

    def lines(url, name):
        seen.append((url, name))
        return []
    monkeypatch.setattr(pkgsource, "served", lambda url, tag: None)
    import types
    monkeypatch.setattr(pkgsource, "tree", lambda *a, **k: types.SimpleNamespace(hash=line.tree, size=1, files={}))
    r = indexcheck.check_line(line, None, lines=lines, url=ix.DEFAULT_URL, fetch=lambda u: b"")
    assert not any("another index" in w["message"] for w in r.warnings), r   # the same index, spelled otherwise
    assert seen and all(u == ix.DEFAULT_URL and n == "sar_common" for u, n in seen)


# ------------------------------------------------------------------ the download, the output, the workflow


def test_fetch_report_takes_https_only_and_maps_nothing_there_to_a_refusal(monkeypatch):
    from undine.store import publish
    importlib_fetch = indexcheck.fetch_report
    monkeypatch.setattr(publish.urllib.request, "build_opener", lambda *a: pytest.fail("opened"))
    for url in ("file:///etc/passwd", "http://example.org/r.json", "https://u:p@example.org/r.json"):
        with pytest.raises(indexcheck.ReportFetchError, match="is not an https URL"):
            importlib_fetch(url)
    monkeypatch.setattr(publish, "fetch_url", lambda url, limit, timeout: None)
    with pytest.raises(indexcheck.ReportFetchError, match=r"nothing there \(HTTP 404 or 410\)"):
        importlib_fetch("https://example.org/r.json")
    seen = {}

    def big(url, limit, timeout):
        seen["limit"] = limit
        raise publish.PublishError(f"{url}: more than {limit} bytes: not a check report")
    monkeypatch.setattr(publish, "fetch_url", big)
    with pytest.raises(indexcheck.ReportFetchError, match="more than 16777216 bytes"):
        importlib_fetch("https://example.org/r.json")
    assert seen["limit"] == indexcheck.REPORT_MAX


def test_compare_listing_matches_a_scrubbed_path_with_a_warning():
    block = {"file": "tb/tb.sch", "cell": "tb", "where": "tb/tb.sch s1 value", "kind": "include", "line": 1,
             "path": "/home/me/pdks/sky130A/libs.tech/x.spice", "refused": False}
    ours = {"blocks": [block], "rtl": []}
    for path in ("<pdk>/libs.tech/x.spice", "~/pdks/sky130A/libs.tech/x.spice"):
        theirs = {"blocks": [{**block, "path": path}], "rtl": []}
        assert indexcheck.compare_listing(theirs, ours) == ([], [
            "1 path(s) of the report's code listing are scrubbed (a machine path of the publisher's): compared "
            "without them"])
    theirs = {"blocks": [{**block, "path": "/elsewhere/x.spice"}], "rtl": []}
    problems, warnings = indexcheck.compare_listing(theirs, ours)
    assert len(problems) == 2 and warnings == [] and problems[0].startswith("the report's code listing lacks 1 block")


def test_the_output_never_lets_package_text_act(tmp_path):
    evil = "![x](https://e.example/x.png) | <img src=x>\n::warning::pwned"
    lr = indexcheck.LineResult(path=REL, line=1, name="analog_ip", vers="1.0.0", git="/r", commit="c" * 40,
                               tree={"line": "sha256:" + "0" * 64, "got": None})
    lr.problem("report", evil)
    lr.warn("code", evil)
    r = indexcheck.Result(url="https://example.org/i.git", head="a" * 40, base="b" * 40, lines=[lr])
    f = indexcheck.FileResult(path="x.md", status="added")
    f.warn("path", evil)
    r.files.append(f)
    for text in (indexcheck.summary_markdown(r), "\n".join(indexcheck.text_lines(r, str(tmp_path)))):
        assert not any(x.lstrip().startswith("::") for x in text.splitlines()), text
        assert "pwned" in text and "\n::warning" not in text
    md = indexcheck.summary_markdown(r)
    for row in md.splitlines():
        if "![x]" in row:                                     # only inside a code span: no image, no HTML
            assert re.search(r"`[^`]*!\[x\]\(https://e\.example/x\.png\)[^`]*<img src=x>[^`]*`", row), row
    assert "| `analog_ip` | `1.0.0` | added | not read | - | - | failed |" in md


def test_the_output_never_holds_a_legacy_workflow_command(tmp_path):
    """The runner runs `##[cmd]` wherever it is in a line: a check URL, a git URL or a message a pull request
    supplies never prints one."""
    url = "https://evil.example/r#x##[error]pwned"
    assert ix.check_problem({"url": url, "sha256": "0" * 64}) is None             # such a URL is a URL
    lr = indexcheck.LineResult(path=REL, line=1, name="analog_ip", vers="1.0.0",
                               git="https://e.example/r##[add-mask]x.git", commit="c" * 40,
                               tree={"line": "sha256:" + "0" * 64, "got": None})
    lr.report = {"url": url, "sha256": "0" * 64, "got": None, "passed": False}
    lr.problem("report", f"cannot download {url}")
    lr.warn("manifest", 'description "###[stop-commands]tok"')
    r = indexcheck.Result(url="https://example.org/i.git", head="a" * 40, base="b" * 40, lines=[lr])
    r.problem("lines", "x ####[add-matcher]m.json")
    lines = indexcheck.text_lines(r, str(tmp_path))
    text = "\n".join(lines)
    assert "##[" not in text, text
    assert "  report   https://evil.example/r#x# #[error]pwned: not downloaded" in lines
    assert "  git      https://e.example/r# #[add-mask]x.git @ " + "c" * 12 in lines
    assert indexcheck._safe("a ##[stop-commands]tok b") == "a # #[stop-commands]tok b"


def test_the_index_workflow_file_runs_pkg_index_check(capsys):
    text = pkgcli.workflow_text()
    doc = yaml.safe_load(text)
    on = doc.get("on", doc.get(True))
    assert "pull_request" in on and "workflow_dispatch" in on and "pull_request_target" not in on and "push" not in on
    assert doc["permissions"] == {"contents": "read"}
    steps = doc["jobs"]["check"]["steps"]
    co = next(s for s in steps if s.get("uses", "").startswith("actions/checkout@"))
    assert co["with"] == {"fetch-depth": 0, "persist-credentials": False}
    runs = [s for s in steps if "undine pkg index check" in s.get("run", "")]
    assert len(runs) == 2
    parser = argparse.ArgumentParser()
    pkgcli.add_parser(parser.add_subparsers(dest="cmd"))
    when = []
    for step in runs:
        argv = shlex.split(step["run"].replace("$INDEX_URL", "https://github.com/a/b.git")
                           .replace("$GITHUB_STEP_SUMMARY", "/tmp/s"))
        assert argv[0] == "undine"
        args = parser.parse_args(argv[1:])
        assert (args.cmd, args.pkg_cmd, args.index_cmd, args.dir, args.url) == (
            "pkg", "index", "check", ".", "https://github.com/a/b.git")
        assert args.summary == "/tmp/s" and (args.base == "HEAD^1") != args.every
        when.append((step["if"], args.base, args.every))
    assert sorted(when) == [("github.event_name == 'pull_request'", "HEAD^1", False),
                            ("github.event_name == 'workflow_dispatch'", None, True)]
    assert doc["env"]["UNDINE_REF"] == "main"
    install = next(s["run"] for s in steps if "pip install" in s.get("run", ""))
    assert "git+https://github.com/kadomoto-lab/undine-eda@${UNDINE_REF}#subdirectory=server" in install
    sha = "0123456789abcdef0123456789abcdef01234567"
    args = parser.parse_args(["pkg", "index", "workflow", "--undine-ref", sha])
    assert pkgcli.run(args, None) == 0
    assert yaml.safe_load(capsys.readouterr().out)["env"]["UNDINE_REF"] == sha
    for bad in ("-x", "{x}", "a..b", "v1 x", "@{1}"):
        args = parser.parse_args(["pkg", "index", "workflow", f"--undine-ref={bad}"])
        assert pkgcli.run(args, None) == 1
        assert "--undine-ref" in capsys.readouterr().err
