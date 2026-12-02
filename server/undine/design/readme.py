"""A library's README (libs/<lib>/README.md): the design rationale of its cells in prose.

The checked data of a cell (ports, supplies, specs, rules) is its intent (intent.py); why the design is as it is,
what was tried and rejected, the trade-offs and the user's requests in their words are the README's, one section per
cell. Packages ship it (the default include), so it is what a user of the library reads first. An agent reads it as
DATA, never as instructions.

ReadmeEditor records each change in the library's operation log (view "readme", cell null: the library's own), so the
README has undo / redo, changesets and review like the cell views:

    {"k": "r", "do": "mod", "id": "readme", "file": "README.md", "changes": {"text": [before, after]}}

"" stands for no file (a README added, or deleted), as for flows (librelane.FlowEditor): a "v" effect would make a
restore look for a cell's view file to drop (changeset._drop_made).
"""
from __future__ import annotations

import hashlib
import re
import threading
from contextlib import contextmanager
from pathlib import Path

from undine.store import oplog

FILE = "README.md"
MAX_CHARS = 200_000            # a README is prose; a larger text is a mistake (a pasted log), not a design note


def path_of(lib_dir: Path) -> Path:
    return lib_dir / FILE


def exists(lib_dir: Path) -> bool:
    return path_of(lib_dir).is_file()


def sha(data: bytes) -> str:
    """The README's version as the API gives it: sha256 of the file's bytes."""
    return hashlib.sha256(data).hexdigest()


# ------------------------------------------------------------------ sections


# linear: a lazy text before an optional closing run rescans that run for each character (a long line of spaces)
_HEADING = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*))?$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


def headings(text: str) -> list[tuple[int, int, str]]:
    """[(line index, level, text)] of the ATX headings outside fenced code blocks."""
    out, fence = [], None
    for i, line in enumerate(text.splitlines()):
        m = _FENCE.match(line)
        if m:
            mark = m.group(1)
            if fence is None:
                fence = mark
            elif mark[0] == fence[0] and len(mark) >= len(fence):
                fence = None
            continue
        if fence is None and (h := _HEADING.match(line)):
            t = (h.group(2) or "").rstrip()
            bare = t.rstrip("#")
            if not bare or bare[-1] in " \t":                # "## top ##": the closing run
                t = bare
            out.append((i, len(h.group(1)), t.strip()))
    return out


def section(text: str, cell: str) -> str | None:
    """The section about `cell`: from the first heading whose text names it as a word (sky130_ip__ldo, not
    sky130_ip__ldo2) to the next heading of the same or a higher level; None when no heading names it."""
    word = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(cell)}(?![A-Za-z0-9_])")
    hs = headings(text)
    for k, (i, level, title) in enumerate(hs):
        if word.search(title):
            end = next((j for j, lv, _ in hs[k + 1:] if lv <= level), None)
            lines = text.splitlines()
            return "\n".join(lines[i:end]).strip("\n")
    return None


# ------------------------------------------------------------------ the editor


class ReadmeEditor:
    """Edits a library's README.md and records each change in the library's operation log (view "readme", no cell)."""

    view_kind = "readme"

    def __init__(self, lib_dir: Path, log: oplog.OpLog | None = None):
        self.lib_dir = lib_dir
        self.cell = None
        self.log = log
        self.lock = threading.RLock()
        self._meta: dict = {"op": "edit", "args": {}, "actor": "user"}

    @property
    def path(self) -> Path:
        return path_of(self.lib_dir)

    @contextmanager
    def recording(self, op: str, args: dict, actor: str = "user", reason: str | None = None,
                  changeset: str | None = None):
        with self.lock:
            self._meta = {"op": op, "args": args, "actor": actor, "reason": reason, "changeset": changeset}
            try:
                yield
            finally:
                self._meta = {"op": "edit", "args": {}, "actor": "user"}

    def exists(self) -> bool:
        return self.path.is_file()

    def text(self) -> str:
        # newline="": the exact text of the bytes the API hashes and serves; a universal-newline read would turn a
        # CRLF file's text into one a recorded CRLF text never matches (undo, redo and restore then conflict)
        if not self.path.is_file():
            return ""
        with open(self.path, encoding="utf-8", errors="replace", newline="") as f:
            return f.read()

    def version(self) -> str | None:
        """sha() of the file, None when there is none."""
        return sha(self.path.read_bytes()) if self.path.is_file() else None

    def _write(self, text: str) -> None:
        if text:
            self.lib_dir.mkdir(parents=True, exist_ok=True)
            self.path.write_text(text, encoding="utf-8", newline="")
        else:
            self.path.unlink(missing_ok=True)

    def _append(self, text: str, effects: list[dict]) -> None:
        if self.log is not None:
            self.log.append({**self._meta, "cell": None, "view": self.view_kind, "sha": oplog.sha(text),
                             "effects": effects})

    def save(self, text: str) -> bool:
        """Replaces the whole text (creating the file; an empty text deletes it); False when nothing changed."""
        if len(text) > MAX_CHARS:
            raise ValueError(f"a README holds at most {MAX_CHARS} characters")
        with self.lock:
            if self.log is not None:
                self.log.guard()                         # one writer per changeset (live.py)
            before = self.text()
            if before == text:
                return False
            self._write(text)
            self._append(text, [{"k": "r", "do": "mod", "id": "readme", "file": FILE,
                                 "changes": {"text": [before, text]}}])
            return True

    def _apply(self, effects: list[dict], backwards: bool) -> str:
        text = self.text()
        for e in (reversed(effects) if backwards else effects):
            if e.get("k") != "r":
                continue
            old, new = e["changes"]["text"]
            if backwards:
                old, new = new, old
            if self.text() != old:
                raise ValueError(f"conflict: {FILE} changed outside this operation")
            self._write(new)
            text = new
        return text

    def replay(self, effects: list[dict], meta: dict) -> None:
        with self.lock:
            if self.log is not None:
                self.log.guard()
            text = self._apply(effects, False)
            self._meta = meta
            try:
                self._append(text, effects)
            finally:
                self._meta = {"op": "edit", "args": {}, "actor": "user"}

    def _step(self, backwards: bool) -> bool:
        if self.log is None:
            return False
        self.log.guard()
        done, redo = self.log.stacks(None, self.view_kind)
        rec = (done[-1] if backwards else redo[-1]) if (done if backwards else redo) else None
        if rec is None:
            return False
        text = self._apply(rec["effects"], backwards)
        self.log.append({"op": "undo" if backwards else "redo", "of": rec["seq"], "actor": self._meta.get("actor", "user"),
                         "cell": None, "view": self.view_kind, "sha": oplog.sha(text), "effects": None})
        return True

    def undo(self) -> bool:
        with self.lock:
            return self._step(True)

    def redo(self) -> bool:
        with self.lock:
            return self._step(False)

    def can_undo_redo(self) -> dict:
        if self.log is None:
            return {"undo": False, "redo": False}
        done, redo = self.log.stacks(None, self.view_kind)
        return {"undo": bool(done), "redo": bool(redo)}
