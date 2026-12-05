"""Standard-cell SPICE as a simulation reads it: a corrected copy of a PDK library file whose diode cells have junctions
of an impossible size.

SKY130's standard-cell SPICE (libs.ref/sky130_fd_sc_hd/spice/sky130_fd_sc_hd.spice, and sky130_fd_sc_hvl's) is written
for `.option scale=1.0u`, which its model library sets: `w=650000u l=150000u` is a 0.65 x 0.15 um transistor. Its
antenna diode cells give their junction as `area=4.347e+11 perim=2.64e+06` (diode_2), already in square micrometres
times 1e12. ngspice scales a diode's area by scale² and its perimeter by scale as well, so the junction it simulates is
0.43 m² with a 2.6 m edge: in reverse it sinks about 3 A at 0.5 V (125 °C), and a net with an antenna diode on it is
pinned near ground. The cell's junction is 0.4347 um², 2.64 um around (area=0.4347 perim=2.64 under the scale): 43 pA
at 0.5 V reverse and 15 uA at 0.6 V forward at 125 °C.

`corrected` gives a copy of such a file with each of those diode lines divided back (area by 1e12, perimeter by 1e6),
the copy named by what it was made from, in the cache (cache_root()/cells); None when the file has none. A diode line is
one of a standard cell's element lines (X or D) whose device name has "diode" in it and whose area is above AREA_MAX: no
standard cell has a junction of a square millimetre, so a file whose values are already physical (another PDK version, a
PDK not written for a scale) is read as it is.
"""
from __future__ import annotations

import hashlib
import os
import re
import threading
import time
import uuid
from pathlib import Path

from undine import tools

VERSION = 1                                    # of the correction: a copy another version made is not used
AREA_MAX = 1e6                                 # um²: more than any standard cell's diode
KEEP_DAYS = 30

_LINE = re.compile(r"^[ \t]*[xXdD]\S*[ \t].*diode", re.M | re.I)
_AREA = re.compile(r"(\barea\s*=\s*)([-+0-9.eE]+)", re.I)
_PERIM = re.compile(r"(\b(?:perim|pj)\s*=\s*)([-+0-9.eE]+)", re.I)
_LOCK = threading.Lock()
_SEEN: dict[tuple, tuple[Path, list[str]] | None] = {}


def cache_dir() -> Path:
    return tools.cache_root() / "cells"


def _num(s: str) -> float | None:
    try:
        return float(s)
    except ValueError:
        return None


def correct(text: str) -> tuple[str, list[str]]:
    """`text` with each diode line of impossible size divided back, and the cells (.subckt names) whose lines were."""
    cells: list[str] = []
    out: list[str] = []
    cell = ""
    for line in text.split("\n"):
        low = line.strip().lower()
        if low.startswith(".subckt") and len(low.split()) > 1:
            cell = line.split()[1]
        m = _AREA.search(line)
        if m and _LINE.match(line) and (a := _num(m.group(2))) is not None and a > AREA_MAX:
            line = _AREA.sub(lambda m: f"{m.group(1)}{float(m.group(2)) * 1e-12:.6g}", line)
            line = _PERIM.sub(lambda m: f"{m.group(1)}{float(m.group(2)) * 1e-6:.6g}", line)
            if cell and cell not in cells:
                cells.append(cell)
        out.append(line)
    return "\n".join(out), cells


def corrected(path: Path) -> tuple[Path, list[str]] | None:
    """The corrected copy of a standard-cell SPICE file and the cells corrected in it, made when there is none yet;
    None when nothing in the file needs it, or it cannot be read."""
    try:
        st = path.stat()
    except OSError:
        return None
    key = (str(path), st.st_mtime_ns, st.st_size, str(cache_dir()))
    with _LOCK:
        if key in _SEEN:
            hit = _SEEN[key]
            if hit is None or hit[0].is_file():
                return hit
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    text, cells = correct(raw.decode("latin-1"))         # every other byte stays what it is
    hit = None
    if cells:
        digest = hashlib.sha256(f"{VERSION}\0".encode() + raw).hexdigest()[:20]
        copy = cache_dir() / f"{path.stem}-{digest}.spice"
        if not copy.is_file():
            header = (f"* Undine: {path} with the junctions of {', '.join(cells)} divided back to their physical size "
                      "(undine/simulation/cellfix.py)\n")
            _write(copy, (header + text).encode("latin-1"))
        else:
            try:
                if time.time() - copy.stat().st_mtime > 86400:
                    os.utime(copy)                       # in use: not removed as unused
            except OSError:
                pass
        hit = (copy, cells)
    with _LOCK:
        _SEEN[key] = hit
    return hit


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)                            # whole or not at all, for jobs of other processes
    finally:
        tmp.unlink(missing_ok=True)
    now = time.time()
    for f in path.parent.iterdir():                      # copies no job has used for KEEP_DAYS, and what a crash left
        try:
            age = now - f.stat().st_mtime
            if (f.suffix == ".spice" and age > KEEP_DAYS * 86400) or (f.suffix == ".tmp" and age > 86400):
                f.unlink()
        except OSError:
            pass
