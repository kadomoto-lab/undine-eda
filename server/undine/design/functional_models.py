"""Local Yosys functional models from a revision- and hash-checked PDK Liberty file."""

import fcntl
import hashlib
import json
import re
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from undine import tools
from undine.home import store_root

_VERSION_TIMEOUT = 3
_BUILD_TIMEOUT = 15
_LOCK_TIMEOUT = 20
_SCHEMA = 2
_READ = "read_liberty -ignore_miss_func -ignore_miss_dir cells.lib"
_WRITE = "write_verilog -noattr -selected models.v"
_IDENT = re.compile(r"[A-Za-z_]\w*", re.ASCII)
_MODULE = re.compile(r"\bmodule\s+([A-Za-z_]\w*)\s*\(([^()]*)\)\s*;(.*?)\bendmodule\b", re.S)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _run(exe: str, args: list[str], timeout: int, *, cwd: Path | None = None) -> str:
    try:
        p = subprocess.run([exe, *args], cwd=cwd, env=tools.env(), text=True, errors="replace",
                           capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        raise ValueError(f"Yosys {args[0]} timed out after {timeout}s") from e
    except OSError as e:
        raise ValueError(f"Cannot start Yosys: {e}") from e
    if p.returncode:
        raise ValueError(f"Yosys {args[0]} failed (exit {p.returncode}): {(p.stderr or p.stdout).strip()[-1000:]}")
    return (p.stdout + p.stderr).strip()


def _validate(text: str, expected: dict[str, tuple[tuple[str, str], ...]]) -> None:
    """Check Yosys's generated Verilog format, including successful runs with absent or empty modules."""
    code = re.sub(r"//[^\n]*|/\*.*?\*/", " ", text, flags=re.S)
    modules = _MODULE.findall(code)
    names = [m[0] for m in modules]
    missing, extra = sorted(expected.keys() - set(names)), sorted(set(names) - expected.keys())
    if missing or extra or len(names) != len(set(names)) or _MODULE.sub("", code).strip():
        details = []
        if missing:
            details.append("missing " + ", ".join(missing))
        if extra:
            details.append("unexpected " + ", ".join(extra))
        raise ValueError("Invalid Yosys modules: " + ("; ".join(details) or "duplicate modules or unexpected source"))
    from undine.design.rtl import module_ports

    for name, _, body in modules:
        ports = module_ports(code, name)
        if sorted(ports) != sorted(expected[name]):
            actual = ", ".join(f"{direction} {pin}" for pin, direction in ports)
            raise ValueError(f"Yosys model {name} has unexpected functional ports: {actual}")
        for pin, direction in expected[name]:
            if direction == "output" and not re.search(
                    r"(?:\A|[;)]|\b(?:assign|else|begin)\b)\s*" + re.escape(pin) + r"\s*(?:<=|=(?!=))", body):
                raise ValueError(f"Yosys model {name} has no driver for output {pin}")


@contextmanager
def _lock(path: Path):
    deadline = time.monotonic() + _LOCK_TIMEOUT
    with path.open("a") as fd:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise ValueError("Timed out waiting for the Yosys model cache") from None
                time.sleep(0.05)
        yield


def _read_cache(path: Path, inputs: dict, expected: dict) -> tuple[str, dict] | None:
    try:
        obj = json.loads(path.read_text())
        text = obj["verilog"]
        if obj["inputs"] != inputs or _sha(text.encode()) != obj["model_sha256"]:
            return None
        _validate(text, expected)
        return text, {**inputs, "model_sha256": obj["model_sha256"]}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def models(pdk, profile, cells: set[str]) -> tuple[str, dict, list[str]]:
    """Return validated Verilog, its provenance, and any version warning."""
    unsupported = sorted(cells - profile.cells.keys())
    if unsupported:
        raise ValueError("No supported generated model for " + ", ".join(unsupported))
    if pdk.commit != profile.commit:
        raise ValueError(f"Generated models for {', '.join(sorted(cells))} require {pdk.name}@{profile.commit[:8]}")
    if not cells or not all(_IDENT.fullmatch(c) for c in cells):
        raise ValueError("Invalid Yosys model selection")
    source = (pdk.root / profile.liberty).resolve()
    if not source.is_relative_to(pdk.root.resolve()):
        raise ValueError("The Liberty input must be inside the installed PDK")
    try:
        data = source.read_bytes()
    except OSError as e:
        raise ValueError(f"Cannot read PDK Liberty {profile.liberty}: {e}") from e
    digest = _sha(data)
    if digest != profile.sha256:
        raise ValueError(f"Liberty hash mismatch for {profile.liberty}: expected {profile.sha256}, got {digest}")
    exe = tools.find("yosys")
    if not exe:
        raise ValueError(f"Yosys is needed to generate {', '.join(sorted(cells))}; install Yosys 0.72 and put it on PATH")
    version = _run(exe, ["-V"], _VERSION_TIMEOUT)
    if not version:
        raise ValueError("Yosys -V returned no version")
    warnings = [] if re.match(r"Yosys 0\.72(?:[.\s+\-]|$)", version) else [
        f"Yosys 0.72 is recommended for these models; continuing with {version}"]
    names = sorted(cells)
    expected = {c: profile.cells[c] for c in names}
    script = f"{_READ}; select -clear; select {' '.join(names)}; {_WRITE}"
    inputs = {"schema": _SCHEMA, "variant": pdk.name, "commit": pdk.commit, "liberty": profile.liberty,
              "liberty_sha256": digest, "yosys": version, "cells": names, "script": script,
              "ports": {c: [list(pin) for pin in expected[c]] for c in names}}
    key = _sha(json.dumps(inputs, sort_keys=True).encode())
    cache = store_root() / "build" / "rtl-models"
    try:
        cache.mkdir(parents=True, exist_ok=True)
        dest = cache / f"{key}.json"
        with _lock(cache / f"{key}.lock"):
            if hit := _read_cache(dest, inputs, expected):
                return hit[0], hit[1], warnings
            with tempfile.TemporaryDirectory(prefix="yosys-", dir=cache) as tmp:
                work = Path(tmp)
                (work / "cells.lib").write_bytes(data)
                _run(exe, ["-Q", "-T", "-p", script], _BUILD_TIMEOUT, cwd=work)
                output = work / "models.v"
                if not output.is_file():
                    raise ValueError(f"Yosys did not generate models for {', '.join(names)}")
                text = output.read_text()
                _validate(text, expected)
                model_sha = _sha(text.encode())
                pending = work / "entry.json"
                pending.write_text(json.dumps({"inputs": inputs, "verilog": text, "model_sha256": model_sha}))
                pending.replace(dest)
    except OSError as e:
        raise ValueError(f"Cannot prepare the Yosys model cache: {e}") from e
    return text, {**inputs, "model_sha256": model_sha}, warnings
