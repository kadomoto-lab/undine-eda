"""A project whose project.json names it otherwise than its folder (a copy or a clone under another folder keeps the
original's "name"): store.project.name_mismatch, said by `lib status` (an issue), `undine doctor` (a note), the
project list (/api/projects: listed by its folder, with name_mismatch) and `undine git-setup`, and fixed by
`undine fix-name`; and a changeset opened in a repository not set up for Undine names `undine git-setup <project>`
to the agent too. No PDK, no tool: git is real."""
import contextlib
import io
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from undine import doctor  # noqa: E402
from undine.agents import agent_tools as T  # noqa: E402
from undine.server.api import Server, create_app  # noqa: E402
from undine.store import deps  # noqa: E402
from undine.store.project import ProjectStore, name_mismatch  # noqa: E402


@pytest.fixture(autouse=True)
def _store(fresh_store):
    return fresh_store


def _copy(root: Path, src: str, dst: str) -> Path:
    """A copy of project `src` under the folder `dst`, project.json as it was (what a clone or a cp -r gives)."""
    shutil.copytree(root / src, root / dst)
    return root / dst


def _cli(root: Path, *argv: str) -> tuple[int, str]:
    from undine import __main__ as cli
    out, argv0 = io.StringIO(), sys.argv
    sys.argv = ["undine", "--root", str(root), "--pdk-root", str(root / "no-pdks"), *argv]
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                cli.cli()
                code = 0
            except SystemExit as e:
                code = e.code or 0
    finally:
        sys.argv = argv0
    return code, out.getvalue()


def test_the_mismatch_names_both_and_the_command_that_fixes_it(tmp_path):
    store = ProjectStore(tmp_path, {})
    store.create("sky130_soc")
    d = _copy(tmp_path, "sky130_soc", "my_soc")
    assert store.get("sky130_soc").name_mismatch() is None
    m = store.get("my_soc").name_mismatch()
    assert m["folder"] == "my_soc" and m["name"] == "sky130_soc"
    assert m["fix"] == f"undine --root {tmp_path} fix-name my_soc"          # not the command's default store
    assert f"`{m['fix']}`" in m["message"] and "'sky130_soc'" in m["message"] and "rename the folder" in m["message"]
    assert [x["folder"] for x in store.name_mismatches()] == ["my_soc"]
    # a changeset's working copy is in a folder of its own: never a mismatch
    assert name_mismatch(tmp_path / ".changesets" / "my_soc" / "cs-1" / "work", "my_soc") is None
    assert name_mismatch(d, "my_soc") is None


def test_lib_status_has_it_as_an_issue_and_doctor_as_a_note(tmp_path):
    store = ProjectStore(tmp_path, {})
    store.create("sky130_soc")
    _copy(tmp_path, "sky130_soc", "my_soc")
    assert not any("project.json names it" in i for i in deps.status(store.get("sky130_soc"))["issues"])
    st = deps.status(store.get("my_soc"))
    assert not st["ok"] and st["issues"][0] == store.get("my_soc").name_mismatch()["message"]
    code, out = _cli(tmp_path, "lib", "status", "my_soc")
    assert code == 1 and "! project my_soc: project.json names it 'sky130_soc'" in out and "fix-name my_soc" in out
    rows = doctor.projects(store)
    assert rows == [("note", "project my_soc: project.json name", "sky130_soc (not its folder's my_soc)",
                     f"undine --root {tmp_path} fix-name my_soc  (or rename the folder to sky130_soc)")]


def test_doctor_prints_the_note_without_failing(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path, {})
    store.create("sky130_soc")
    _copy(tmp_path, "sky130_soc", "my_soc")
    monkeypatch.setattr(doctor, "checks", lambda pdks: [("required", "Python >= 3.10", "ok  3.12", "")])
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = doctor.run({}, store)
    assert code == 0
    line = next(x for x in out.getvalue().splitlines() if "my_soc" in x)
    assert line.startswith(" ! project my_soc: project.json name") and "[note]  -> undine --root" in line


def test_fix_name_sets_the_folders_name_and_keeps_the_rest(tmp_path):
    store = ProjectStore(tmp_path, {})
    store.create("sky130_soc")
    d = _copy(tmp_path, "sky130_soc", "my_soc")
    before = json.loads((d / "project.json").read_text())
    code, out = _cli(tmp_path, "fix-name", "my_soc")
    assert code == 0 and "name 'sky130_soc' -> 'my_soc'" in out
    after = json.loads((d / "project.json").read_text())
    assert after == {**before, "name": "my_soc"} and list(after) == list(before)       # the keys in their order
    assert store.get("my_soc").name_mismatch() is None and store.name_mismatches() == []
    code, out = _cli(tmp_path, "fix-name", "my_soc")                                   # again: nothing to do
    assert code == 0 and "already" in out
    assert _cli(tmp_path, "fix-name", "nothing")[0] == 1


@pytest.mark.skipif(not shutil.which("git"), reason="needs git")
def test_git_setup_says_so(tmp_path):
    store = ProjectStore(tmp_path, {})
    store.create("sky130_soc")
    _copy(tmp_path, "sky130_soc", "my_soc")
    code, out = _cli(tmp_path, "git-setup", "my_soc")
    assert code == 0 and "! project my_soc: project.json names it 'sky130_soc'" in out
    assert "names it" not in _cli(tmp_path, "git-setup", "sky130_soc")[1]


def test_the_project_list_has_it_by_its_folder_with_the_message(tmp_path):
    srv = Server(tmp_path, {}, [tmp_path])
    srv.store.create("sky130_soc")
    _copy(tmp_path, "sky130_soc", "my_soc")
    c = TestClient(create_app(srv, None))
    listed = {p["name"]: p for p in c.get("/api/projects").json()}
    assert set(listed) == {"sky130_soc", "my_soc"}                  # the folder: /api/p/<name> opens it
    assert "name_mismatch" not in listed["sky130_soc"]
    m = listed["my_soc"]["name_mismatch"]
    assert m["name"] == "sky130_soc" and m["fix"].endswith("fix-name my_soc") and "fix-name my_soc" in m["message"]
    assert c.get("/api/p/my_soc").status_code == 200
    assert c.get("/api/p/my_soc").json()["name_mismatch"] == m
    assert c.get("/api/p/my_soc/deps").json()["issues"][0] == m["message"]


@pytest.mark.skipif(not shutil.which("git"), reason="needs git")
def test_the_agent_is_told_the_git_setup_command_of_a_repository_not_set_up(tmp_path):
    """A clone (here: a repository made by git init, never set up) refuses a changeset, naming the command; the
    agent's tool says it too (the API's 400 not_set_up and the UI's words: test_changeset_git, ChangesPanel)."""
    root = tmp_path / "projects"
    srv = Server(root, {}, [tmp_path])
    srv.store.create("p")
    subprocess.run(["git", "init", "-q"], cwd=root / "p", check=True)
    text, is_error = T.call(T.ToolCtx(srv, "p", actor="agent:t"), "open_changeset", {"title": "T", "reason": ""})
    assert is_error and f"`undine --root {root} git-setup p`" in text and "not set up for Undine" in text


@pytest.mark.skipif(not shutil.which("git"), reason="needs git")
def test_fix_name_in_git_says_to_commit_it(tmp_path):
    """Changesets branch from HEAD: the fixed project.json is the working tree's until it is committed."""
    store = ProjectStore(tmp_path, {})
    store.create("sky130_soc")
    d = _copy(tmp_path, "sky130_soc", "my_soc")
    subprocess.run(["git", "init", "-q"], cwd=d, check=True)
    code, out = _cli(tmp_path, "fix-name", "my_soc")
    assert code == 0 and "commit it" in out and f"git -C {d} commit" in out and "project.json" in out


def test_the_commands_quote_a_store_root_with_a_space(tmp_path):
    """store.cliline: fix-name's and git-setup's command lines are made alike, the root and the folder quoted."""
    from undine.store import cliline
    from undine.vcs import branches
    root = tmp_path / "my projects"
    m = name_mismatch(root / "my_soc", "sky130_soc")
    assert m["fix"] == f"undine --root '{root}' fix-name my_soc"
    assert branches.setup_command(root / "my_soc") == f"undine --root '{root}' git-setup my_soc"
    assert cliline.command(root / "my_soc", "fix-name") == m["fix"]
