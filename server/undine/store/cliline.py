"""The command line that runs an `undine` subcommand on a project, as Undine's messages print it: `undine <command>
<project>`, with the store's root first (`--root <root>`) when the project is in a store that is not the command
line's default one (UNDINE_ROOT, else ~/undine-projects). The project is its folder's name (the store's
<root>/<project>, which ProjectStore.get and the URLs find it by), quoted for a shell."""

from __future__ import annotations

import os
import shlex
from pathlib import Path


def in_default_store(project_dir: str | Path) -> bool:
    """Whether the project's store (its directory's parent) is the command line's default one."""
    from undine.__main__ import DEFAULT_ROOT        # the command line's (it imports the store)
    root = os.path.dirname(os.path.abspath(project_dir))
    return os.path.realpath(root) == os.path.realpath(DEFAULT_ROOT.expanduser())


def command(project_dir: str | Path, subcommand: str) -> str:
    """`undine <subcommand> <project>` for the project in directory `project_dir`, with `--root <root>` first outside
    the default store."""
    d = os.path.abspath(project_dir)
    name = shlex.quote(os.path.basename(d))
    if in_default_store(d):
        return f"undine {subcommand} {name}"
    return f"undine --root {shlex.quote(os.path.dirname(d))} {subcommand} {name}"
