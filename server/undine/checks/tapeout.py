"""Shuttle targets: checks that mirror what a shuttle asks for, and a submission bundle.

A target says which process it needs and what the shuttle expects of the layout. The local checks here are fast
Python checks on the layout; the heavy sign-off checks (KLayout decks, Magic DRC, Magic + Netgen LVS) are the jobs of
the Verify panel and are started together by `suite`. Where a requirement cannot be verified from public information
(pin positions defined by a template, current shuttle rules) the check says `manual`, never `pass`.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import struct
import tempfile
import time
import unicodedata
import zipfile
from dataclasses import dataclass
from pathlib import Path

import klayout.db as kdb

from undine import tools
from undine.pdks.pdk import Pdk


@dataclass
class Check:
    id: str
    title: str
    status: str          # pass | fail | warn | manual
    detail: str = ""

    def public(self) -> dict:
        return {"id": self.id, "title": self.title, "status": self.status, "detail": self.detail}


TARGETS = {
    "tt-sky130-analog": {
        "label": "Tiny Tapeout - SKY130 analog tile", "family": "sky130", "max_metal": "met4",
        "note": "Mirrors the layout checks of Tiny Tapeout's precheck (tt-support-tools, Apache-2.0) with the official DEF pin table: "
                "project area and prBoundary, template pins, power stripes, ua[] pins vs info.yaml, no Metal 5, nwell/urpm. "
                "DRC, LVS and the antenna check (Magic antennacheck, which the precheck does not run) come from the "
                "sign-off suite. Verilog syntax (Yosys) is left to the shuttle's own check.",
        "params": {"top_module": "tt_um_", "tiles": "1x2", "analog_pins": "", "ua": "", "ui": "", "uo": "", "uio": "",
                   "clock_hz": "", "language": "Analog", "title": "", "author": "", "description": "", "docs": ""},
        "lvs_options": {"lvs_sub": "VGND", "run_mode": "flat"},     # the tile's substrate is VGND; ports are matched flat
        "magic_antenna": True,
    },
    "wafer-space-gf180": {
        "label": "wafer.space - GF180MCU die", "family": "gf180mcu", "max_metal": None,
        "note": "Mirrors the layout checks of wafer.space's gf180mcu-precheck (Apache-2.0): one top cell at the origin, dbu, "
                "the 5-metal stack, the seal ring, the slot size, global density with the dummy fill, and for Chip-on-Board "
                "the ID cells. The main KLayout DRC, density, antenna and Magic DRC come from the sign-off suite. The CoB pad "
                "openings are compared with the golden mask by the precheck on the platform.",
        "params": {"slot": "1x1", "cob": "no"},
        # the precheck runs the PDK deck three times: the main checks (the profile default), density and antenna
        "drc_runs": {"density": {"decks": "density"}, "antenna": {"decks": "antenna"}},
    },
    "chipfoundry-caravel": {
        "label": "ChipFoundry - Caravel user project (SKY130)", "family": "sky130", "max_metal": "met5",
        "note": "Mirrors the layout checks of ChipFoundry's cf-precheck (Apache-2.0): the wrapper cell name, no '#' or '/' in "
                "cell names, the prBoundary the clear-area density deck reads, and the XOR of the wrapper's edge (pins and "
                "power rings outside the 2920 x 3520 um user area) against Caravel's empty wrapper GDS, when its path on "
                "the server is given (golden_gds; github.com/chipfoundry/caravel gds/). KLayout FEOL / BEOL / offgrid, "
                "density, pin-label and zero-area decks, Magic DRC / LVS and Magic's antenna check come from the sign-off "
                "suite; GPIO defines and the CVC checks stay with cf-precheck.",
        "params": {"wrapper": "digital", "golden_gds": ""},
        "magic_antenna": True,
    },
    "generic-layout": {
        "label": "Layout hygiene only (any shuttle)", "family": None, "max_metal": None,
        "note": "Top cell, database unit, zero-area shapes, origin, highest metal. On sky130 the sign-off suite also runs "
                "Magic's antenna check. A shuttle's own precheck is still the judge.",
        "params": {"max_metal": ""},
        "magic_antenna": True,
    },
}

# the processes whose Magic tech file has antenna rules that antennacheck was checked against (sky130A / B: partial
# model; sidewall ratio 50 on poly, 75 on li, 400 on met1-met5, surface ratio 3 on licon / mcon / via and 6 on via2-via4;
# diffusion on the net, such as an antenna diode, raises the limit by the tech file's diode terms, it does not exempt it)
ANTENNA_FAMILIES = ("sky130",)


def magic_antenna(target: str | None, pdk: Pdk | None) -> bool:
    """Whether a target's sign-off suite runs Magic's antennacheck: its targets that say so, on a sky130 PDK."""
    return bool(target and TARGETS.get(target, {}).get("magic_antenna") and pdk is not None
                and pdk.family in ANTENNA_FAMILIES)


def targets() -> list[dict]:
    return [{"id": k, **{x: v[x] for x in ("label", "family", "note", "params")}} for k, v in TARGETS.items()]


# ----------------------------------------------------------------------------------- helpers


def _layer(layout: kdb.Layout, key: tuple[int, int]):
    return layout.find_layer(*key)


def _region(layout: kdb.Layout, cell: kdb.Cell, key: tuple[int, int]) -> kdb.Region:
    li = _layer(layout, key)
    return kdb.Region(cell.begin_shapes_rec(li)) if li is not None else kdb.Region()


def _top_region(layout: kdb.Layout, cell: kdb.Cell, key: tuple[int, int]) -> kdb.Region:
    """The shapes `cell` itself has on `key`, none of its sub-cells' (what a precheck that reads the top cell's own
    polygons sees)."""
    li = _layer(layout, key)
    return kdb.Region(cell.shapes(li)) if li is not None else kdb.Region()


def _texts(layout: kdb.Layout, cell: kdb.Cell, keys: list[tuple[int, int]]) -> list[tuple[str, kdb.Point]]:
    """The texts of `cell` itself on `keys`: a sub-cell's labels (a hardened macro's VPWR / VGND / pin names) are its
    own, not the tile's."""
    out = []
    for key in keys:
        li = _layer(layout, key)
        if li is None:
            continue
        for s in cell.shapes(li).each():
            if s.is_text():
                out.append((s.text.string, kdb.Point(s.text.x, s.text.y)))
    return out


def _um(v: float, dbu: float) -> float:
    return round(v * dbu, 3)


# ----------------------------------------------------------------------------------- generic checks


def generic_checks(layout: kdb.Layout, cell: kdb.Cell, pdk: Pdk | None, max_metal: str | None) -> list[Check]:
    dbu = layout.dbu
    out: list[Check] = []
    prof = pdk.profile if pdk else None
    out.append(Check("dbu", "Database unit is 0.001 um", "pass" if abs(dbu - 0.001) < 1e-9 else "fail", f"dbu = {dbu} um"))
    bad = [c.name for c in layout.each_cell() if not re.fullmatch(r"[A-Za-z0-9_$.+-]+", c.name)]
    long = [c.name for c in layout.each_cell() if len(c.name) > 32]
    out.append(Check("cellnames", "Cell names use plain characters", "fail" if bad else ("warn" if long else "pass"),
                     f"illegal: {', '.join(bad[:5])}" if bad else (f"{len(long)} names longer than 32 characters (fine for GDSII-2, old tools truncate)" if long else "")))
    bb = cell.bbox()
    out.append(Check("origin", "Layout starts at the origin (lower-left >= 0,0)", "pass" if not bb.empty() and bb.left >= 0 and bb.bottom >= 0 else "warn",
                     f"bbox {_um(bb.left, dbu)},{_um(bb.bottom, dbu)} to {_um(bb.right, dbu)},{_um(bb.top, dbu)} um (wafer.space wants origin 0,0)"))
    zero = 0
    for c in layout.each_cell():
        for li in layout.layer_indexes():
            for s in c.shapes(li).each():
                if (s.is_box() or s.is_polygon() or s.is_path()) and s.area() == 0 and not s.is_text():
                    zero += 1
    out.append(Check("zero_area", "No zero-area shapes", "fail" if zero else "pass", f"{zero} found" if zero else ""))
    if prof and prof.layers and max_metal:
        order = list(prof.metals)
        if max_metal in order:
            above = order[order.index(max_metal) + 1:]
            found = []
            for m in above:
                for key in (prof.layers.get(m),):
                    li = _layer(layout, key) if key else None
                    if li is not None and not cell.bbox_per_layer(li).empty():
                        found.append(m)
            out.append(Check("max_metal", f"No metal above {max_metal}", "fail" if found else "pass",
                             f"shapes on {', '.join(found)}" if found else ""))
    return out


# ----------------------------------------------------------------------------------- Tiny Tapeout (sky130 analog)
# Mirrors TinyTapeout/tt-support-tools `precheck/precheck.py` (Apache-2.0): the checks that need only the layout, the
# template DEF pin table (data/tt_sky130A_analog.json, derived from the DEF files) and info.yaml values.

_TT_DATA: dict | None = None
MET4, MET4_LABEL, MET4_PIN, VIA3, NWELL, URPM, PRB = (71, 20), (71, 5), (71, 16), (70, 44), (64, 20), (79, 20), (235, 4)
MET5_LAYERS = [(72, 20), (72, 16), (72, 5)]


def tt_template(tiles: str) -> dict:
    global _TT_DATA
    if _TT_DATA is None:
        _TT_DATA = json.loads((Path(__file__).resolve().parents[1] / "data" / "tt_sky130A_analog.json").read_text())
    if tiles not in _TT_DATA["tiles"]:
        raise ValueError(f"no template for tiles={tiles} (have {', '.join(_TT_DATA['tiles'])})")
    return _TT_DATA["tiles"][tiles]


def tt_analog_pin_rects(uses_vapwr: bool = False) -> list[tuple[float, float, float, float]]:
    """Rectangles (um) next to which ua[0..7] must connect (tech_data.analog_pin_rects, sky130A)."""
    out = []
    for n in range(8):
        x1 = (136.17 if uses_vapwr else 151.81) - 19.32 * n
        out.append((x1, 0.0, x1 + 0.9, 1.0))
    return out


def tt_pins(layout: kdb.Layout, cell: kdb.Cell, prof) -> dict[str, list[list[int]]]:
    """Label name -> boxes (dbu) of the drawn met4 shapes under the label (a stripe, not the wires that join it), both
    of the top cell itself: TT's precheck reads the pins from the top cell's own polygons (pin_check.py, `top.polygons`),
    so a hardened macro's VPWR / VGND straps and pin labels inside it are no pins of the tile (tt_power, the LEF)."""
    texts = _texts(layout, cell, [MET4_LABEL, (71, 16), MET4])
    li = _layer(layout, MET4)
    shapes = []
    if li is not None:
        for s in cell.shapes(li).each():
            if s.is_box() or s.is_polygon() or s.is_path():
                shapes.append(s.polygon)
    pins: dict[str, list[list[int]]] = {}
    for name, p in texts:
        for poly in shapes:
            if poly.inside(p):
                b = poly.bbox()
                box = [b.left, b.bottom, b.right, b.top]
                if box not in pins.setdefault(name, []):
                    pins[name].append(box)
    return pins


def _rect_region(r) -> kdb.Region:
    return kdb.Region(kdb.Box(*[int(round(v)) for v in r]))


def tt_detect_analog(layout: kdb.Layout, cell: kdb.Cell) -> int:
    """Highest ua index wired to metal (ring around the pad on met4, or via3 on it) + 1."""
    dbu = layout.dbu
    met4, via3 = _region(layout, cell, MET4), _region(layout, cell, VIA3)
    n = 0
    for i, r in enumerate(tt_analog_pin_rects()):
        rect = [v / dbu for v in r]
        ring = _rect_region([rect[0] - 500, rect[1] - 500, rect[2] + 500, rect[3] + 500]) - _rect_region([rect[0] - 100, rect[1] - 100, rect[2] + 100, rect[3] + 100])
        if not (met4 & ring).is_empty() or not (via3 & _rect_region(rect)).is_empty():
            n = i + 1
    return n


def _analog_pins(layout: kdb.Layout, cell: kdb.Cell, params: dict) -> int:
    v = str(params.get("analog_pins", "")).strip()
    if not v:
        return tt_detect_analog(layout, cell)
    if not v.isdigit() or not 0 <= int(v) <= 6:
        raise ValueError(f"'Analog pins used' must be a number from 0 to 6 (or blank), got {v!r}. "
                         "Put the per-pin descriptions in the 'ua[] descriptions' field instead.")
    return int(v)


# info.yaml's pinout: the pins of each group (tt-support-tools project_info.py wants every key, ua[] only when analog)
TT_PIN_GROUPS = {"ui": 8, "uo": 8, "uio": 8, "ua": 6}
TT_PIN_TEXT_MAX = 200              # characters per pin description: a row of the datasheet's pinout table
TT_LANGUAGE_MAX = 64
TT_CLOCK_MAX = 1_000_000_000      # a sanity bound: far above any clock a Tiny Tapeout tile gets
_TT_FLAT_PIN = re.compile(r"^(ui|uo|uio|ua)\[([^\]]*)\]$")


def _one_line(v, what: str, limit: int) -> str:
    if v is None:
        return ""
    if not isinstance(v, str):
        raise ValueError(f"{what} must be text, got {type(v).__name__} {v!r}")
    v = v.strip()
    # control characters (C0, C1), line and paragraph separators, surrogates and unassigned code points: PyYAML (which
    # Tiny Tapeout's tools read info.yaml with) refuses some of them and folds the separators into spaces
    if any(unicodedata.category(c) in ("Cc", "Cs", "Cn", "Zl", "Zp") for c in v):
        raise ValueError(f"{what} must be one line of text, without line breaks or control characters")
    if len(v) > limit:
        raise ValueError(f"{what} is {len(v)} characters long; keep it to {limit} at most")
    return v


def _tt_pin_index(group: str, k) -> int:
    n = TT_PIN_GROUPS[group]
    s = str(k).strip() if not isinstance(k, bool) else ""
    m = _TT_FLAT_PIN.match(s)
    if m and m.group(1) == group:
        s = m.group(2).strip()
    if not re.fullmatch(r"[0-9]+", s) or int(s) >= n:
        raise ValueError(f"{group} pin {k!r} does not exist: {group} has the pins {group}[0] to {group}[{n - 1}] "
                         f"(give the index, 0 to {n - 1})")
    return int(s)


def tt_pin_descriptions(params: dict, group: str) -> list[str]:
    """The pinout descriptions of `group` (ui, uo, uio, ua) for info.yaml, one per pin ("" = unused), from
    params[group]: text with the descriptions from pin 0 on, separated by commas (what the panel's field holds), a
    list of them, or a mapping {index: text}; or from keys "uo[3]" in params. Raises ValueError with what is wrong."""
    n = TT_PIN_GROUPS[group]
    out = [""] * n
    v = params.get(group)
    what = lambda i: f"The description of {group}[{i}]"
    if v is None or v == "":
        pass
    elif isinstance(v, str):
        items = v.split(",")
        while len(items) > n and not items[-1].strip():                      # a trailing comma names no pin
            items.pop()
        if len(items) > n:
            raise ValueError(f"'{group}' has {len(items)} comma-separated descriptions, but {group} has only {n} pins "
                             f"({group}[0] to {group}[{n - 1}]). A description cannot contain a comma here; "
                             f"through the API, give a list or a mapping {{index: text}} instead.")
        for i, x in enumerate(items):
            out[i] = _one_line(x, what(i), TT_PIN_TEXT_MAX)
    elif isinstance(v, list):
        if len(v) > n:
            raise ValueError(f"'{group}' lists {len(v)} descriptions, but {group} has only {n} pins "
                             f"({group}[0] to {group}[{n - 1}])")
        for i, x in enumerate(v):
            out[i] = _one_line(x, what(i), TT_PIN_TEXT_MAX)
    elif isinstance(v, dict):
        seen: set[int] = set()
        for k, x in v.items():
            i = _tt_pin_index(group, k)
            if i in seen:
                raise ValueError(f"'{group}' describes {group}[{i}] twice: give each pin once")
            seen.add(i)
            out[i] = _one_line(x, what(i), TT_PIN_TEXT_MAX)
    else:
        raise ValueError(f"'{group}' must be text (descriptions separated by commas), a list or a mapping "
                         f"{{index: text}}, got {type(v).__name__}")
    flat = [k for k in params if isinstance(k, str) and (m := _TT_FLAT_PIN.match(k)) and m.group(1) == group]
    if flat:
        if v not in (None, "", [], {}):
            raise ValueError(f"the {group} descriptions are given twice, as '{group}' and as {', '.join(flat[:3])}: "
                             "use one of the two")
        for k in flat:
            i = _tt_pin_index(group, k)
            out[i] = _one_line(params[k], what(i), TT_PIN_TEXT_MAX)
    return out


def tt_clock_hz(params: dict) -> int:
    """info.yaml's clock_hz: the frequency of clk in Hz, 0 (blank) when the design has no clock."""
    v = params.get("clock_hz")
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if v is None or (isinstance(v, str) and not v.strip()):
        hz = 0
    elif isinstance(v, int) and not isinstance(v, bool):
        hz = v
    elif isinstance(v, str) and re.fullmatch(r"[0-9]+", v.strip()):
        hz = int(v.strip())
    else:
        raise ValueError(f"'clock_hz' must be the frequency of clk in Hz as a whole number (for example 50000000 "
                         f"for 50 MHz), or blank for 0 when the design has no clock; got {v!r}")
    if not 0 <= hz <= TT_CLOCK_MAX:
        raise ValueError(f"'clock_hz' is {hz} Hz: give a frequency from 0 to {TT_CLOCK_MAX} Hz")
    return hz


def tt_info(params: dict) -> dict:
    """The project information of info.yaml that Undine does not read from the layout, checked: the pinout
    descriptions, clock_hz and language. uses_vapwr stays false: only the 1.8 V template is supported."""
    lang = params.get("language")
    lang = _one_line(lang, "'language'", TT_LANGUAGE_MAX) if lang is not None else ""
    if lang.lower() == "wokwi":                                  # project_info.py then wants wokwi_id and its own sources
        raise ValueError("'language' Wokwi is for projects drawn in Wokwi: Tiny Tapeout then builds tt_um_wokwi_<id> "
                         "from the Wokwi project, not this layout. Give the language of the design (Analog, Verilog, ...)")
    vapwr = params.get("uses_vapwr")
    if vapwr is True or str(vapwr).strip().lower() in ("yes", "true", "1", "on"):
        raise ValueError("uses_vapwr: Undine exports for the 1.8 V analog template only (uses_vapwr: false). A tile "
                         "that needs VAPWR (3.3 V) has to start from Tiny Tapeout's 3.3 V template, outside Undine.")
    return {**{g: tt_pin_descriptions(params, g) for g in TT_PIN_GROUPS}, "clock_hz": tt_clock_hz(params),
            "language": lang or "Analog"}


def tt_checks(layout: kdb.Layout, cell: kdb.Cell, pdk: Pdk, params: dict) -> list[Check]:
    dbu = layout.dbu
    out: list[Check] = []
    top = (params.get("top_module") or "").strip()
    tiles = params.get("tiles", "1x2")
    tpl = tt_template(tiles)
    dw, dh = tpl["die"]                                   # nm
    analog_pins = _analog_pins(layout, cell, params)           # blank = as many as are wired
    ua_desc = tt_info(params)["ua"]                           # also refuses bad pin descriptions, clock_hz, language

    tops = stream_tops(layout)                  # as the precheck (gdstk) reads the GDS the export writes
    out.append(Check("tt_top", "Top module is named tt_um_<name> and is the one top cell",
                     "pass" if re.fullmatch(r"tt_um_[A-Za-z0-9_]+", top) and tops == [cell.name] else "fail",
                     f"top_module = {top!r}; the exported top cell, GDS, LEF and info.yaml use this name"
                     + ("" if tops == [cell.name] else f"; the GDS as written has {len(tops)} top cells: {', '.join(tops[:4])}")))
    # --- forbidden layers (met5)
    f5 = [f"{l}/{d}" for l, d in MET5_LAYERS if (li := _layer(layout, (l, d))) is not None and not cell.bbox_per_layer(li).empty()]
    out.append(Check("tt_no_met5", "No Metal 5 (the power grid uses it)", "fail" if f5 else "pass", f"shapes on {', '.join(f5)}" if f5 else ""))
    # --- prBoundary and project area
    bb = cell.bbox()
    li = _layer(layout, PRB)
    boxes = []
    if li is not None:
        boxes = [p.bbox() for p in kdb.Region(cell.begin_shapes_rec(li)).each()]
    die_box = kdb.Box(0, 0, int(round(dw / 1000 / dbu)), int(round(dh / 1000 / dbu)))
    if bb.empty():
        st, det = "fail", "the cell is empty"
    elif bb.left < 0 or bb.bottom < 0 or bb.right > die_box.right or bb.top > die_box.top:
        st, det = "fail", f"shapes outside the project area: bbox {_um(bb.left, dbu)},{_um(bb.bottom, dbu)} to {_um(bb.right, dbu)},{_um(bb.top, dbu)} um, area is 0,0 to {dw / 1000:g},{dh / 1000:g} um"
    elif bb != die_box:
        st, det = "fail", f"boundary layer does not cover the project area (bbox is {_um(bb.width(), dbu)} x {_um(bb.height(), dbu)} um, expected {dw / 1000:g} x {dh / 1000:g})"
    elif die_box not in boxes:
        st, det = "fail", "missing top-level prBoundary rectangle (layer 235/4) with exactly the project size"
    else:
        st, det = "pass", f"{dw / 1000:g} x {dh / 1000:g} um, prBoundary 235/4 present"
    out.append(Check("tt_boundary", f"Layout is exactly the {tiles} project area with a prBoundary", st, det))
    # --- cell names
    badn = [c.name for c in layout.each_cell() if "#" in c.name or "/" in c.name]
    out.append(Check("tt_cellnames", "No '#' or '/' in cell names", "fail" if badn else "pass", ", ".join(badn[:4])))
    # --- layers: every used layer must exist in the PDK's layer list
    unknown = _unknown_layers(layout, pdk)
    out.append(Check("tt_layers", "Only PDK layers are used", "warn" if unknown else "pass",
                     (f"not in the PDK layer list: {', '.join(unknown[:6])} (the shuttle's own list may differ)" if unknown else "")))
    # --- template pins exist on met4 exactly, and on the pin purpose (71/16) the precheck reads them from
    met4 = _region(layout, cell, MET4)
    met4.merge()
    pinreg = _top_region(layout, cell, MET4_PIN)        # the precheck reads the top cell's own polygons
    pinreg.merge()
    inner = lambda r: _rect_region([r[0] + 1, r[1] + 1, r[2] - 1, r[3] - 1])        # the precheck tests the corners 1 nm inside
    missing = [n for n, p in tpl["pins"].items() if (_rect_region([v / 1000 / dbu for v in p["rect"]]) - met4).count() > 0]
    nopurpose = [n for n, p in tpl["pins"].items() if (inner([v / 1000 / dbu for v in p["rect"]]) - pinreg).count() > 0]
    out.append(Check("tt_pins", f"All {len(tpl['pins'])} template pins are drawn on met4 (71/20) and met4.pin (71/16) at their fixed positions",
                     "fail" if missing or nopurpose else "pass",
                     "; ".join(x for x in (f"missing or incomplete on met4: {', '.join(missing[:6])}" if missing else "",
                                           f"not on met4.pin (71/16): {', '.join(nopurpose[:6])}" if nopurpose else "") if x)))
    # --- power stripes
    pins = tt_pins(layout, cell, pdk.profile)
    probs = []
    for n in ("VGND", "VDPWR"):
        if n not in pins:
            probs.append(f"{n} is not labelled on a met4 shape")
            continue
        for b in pins[n]:
            if (inner(b) - pinreg).count() > 0:
                probs.append(f"{n} stripe is not on met4.pin (71/16)")
            w = _um(b[2] - b[0], dbu)
            if w < 1.2:
                probs.append(f"{n} stripe is {w} um wide (>= 1.2 um)")
            if b[1] * dbu > 10:
                probs.append(f"{n} is {_um(b[1], dbu)} um from the bottom edge (> 10 um)")
            if dh / 1000 - b[3] * dbu > 10:
                probs.append(f"{n} is {round(dh / 1000 - b[3] * dbu, 3)} um from the top edge (> 10 um)")
    out.append(Check("tt_power", "VGND and VDPWR: met4, >= 1.2 um wide, within 10 um of the bottom and top edge", "fail" if probs else "pass", "; ".join(probs[:4])))
    # --- pins must not overlap each other
    allp: dict[str, kdb.Region] = {n: _rect_region([v / 1000 / dbu for v in p["rect"]]) for n, p in tpl["pins"].items()}
    for n in ("VGND", "VDPWR"):
        if n in pins:
            allp[n] = kdb.Region([kdb.Box(*b) for b in pins[n]])
    names = sorted(allp)
    clash = []
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            if not (allp[a].sized(1) & allp[b].sized(1)).is_empty():
                clash.append(f"{a}/{b}")
    out.append(Check("tt_overlap", "Pins do not overlap or abut", "fail" if clash else "pass", ", ".join(clash[:4])))
    # --- analog pins: connected to metal if and only if used (and described in info.yaml)
    via3 = _region(layout, cell, VIA3)
    bad = []
    for i, r in enumerate(tt_analog_pin_rects()):
        rect = [v / dbu for v in r]
        pad = _rect_region(rect)
        ring = _rect_region([rect[0] - 500, rect[1] - 500, rect[2] + 500, rect[3] + 500]) - _rect_region([rect[0] - 100, rect[1] - 100, rect[2] + 100, rect[3] + 100])
        connected = not (met4 & ring).is_empty() or not (via3 & pad).is_empty()
        expected = i < analog_pins
        desc = ua_desc[i] if i < len(ua_desc) else ""
        if connected and not expected:
            bad.append(f"ua[{i}] is connected to metal but analog_pins is {analog_pins}")
        elif not connected and expected:
            bad.append(f"ua[{i}] is not connected to any adjacent metal but analog_pins is {analog_pins}")
        elif expected and not desc:
            bad.append(f"ua[{i}] has no description (pinout in info.yaml)")
    out.append(Check("tt_analog", "ua[n] connect to metal exactly when used (analog_pins) and are described", "fail" if bad else "pass", "; ".join(bad[:4])))
    # --- nwell / urpm spacing
    nw, ur = _region(layout, cell, NWELL), _region(layout, cell, URPM)
    viol = nw.separation_check(ur, int(round(0.7 / dbu)), True).count() if not ur.is_empty() else 0
    out.append(Check("tt_urpm", "nwell to urpm spacing >= 0.7 um", "fail" if viol else "pass", f"{viol} violations" if viol else ""))
    out.append(_tt_metal(layout, cell, pdk))
    out.append(Check("tt_verilog", "Verilog syntax (src/project.v) is checked with Yosys by the shuttle", "manual",
                     "yosys is not part of Undine's tools; the bundle contains a stub that only declares the ports"))
    return out


def _tt_metal(layout: kdb.Layout, cell: kdb.Cell, pdk: Pdk) -> Check:
    """The supplies and pins in metal alone (layouts/ttassembly.connectivity: li1 to met4, no diffusion or substrate,
    which the flat LVS with VGND as the substrate joins): every ground / power label of the hierarchy on a VGND /
    VDPWR stripe's net, VGND and VDPWR not one net, every top label on metal. A label of a placed cell on a stripe's
    net and two top labels on one net warn: a pin tied to a supply, or outputs tied together, can be the design (the
    tt_connectivity tool takes those as `tied` and fails the rest)."""
    from undine.layouts import ttassembly

    title = "Supplies and pins connected in metal (no open to a stripe, no short)"
    prof = pdk.profile if pdk is not None else None
    if prof is None or prof.stack is None:
        return Check("tt_metal", title, "manual", "the PDK has no layer stack in Undine")
    res = ttassembly.connectivity(layout, cell, prof, limit=6, strict=False)
    many = lambda n, what: f"{n} {what}" + ("" if n == 1 else "s")      # noqa: E731
    if not res["ok"]:
        return Check("tt_metal", title, "fail", many(res["error_count"], "problem") + ": " + "; ".join(res["errors"][:4]))
    summary = (f"{res['labels']} labels: {res['ground_labels']} ground, {res['power_labels']} power, "
               f"{res['top_nets']} top nets")
    if res["warning_count"]:
        return Check("tt_metal", title, "warn", many(res["warning_count"], "label") + " on a supply or shared net (by "
                     "design? tt_connectivity with tied fails the rest): " + "; ".join(res["warnings"][:4]))
    return Check("tt_metal", title, "pass", summary)


def _unknown_layers(layout: kdb.Layout, pdk: Pdk) -> list[str]:
    try:
        import klayout.lay as klay

        lp = klay.LayerProperties()
        lp.load(str(pdk.lyp))
        known = {(n.source_layer, n.source_datatype) for n in lp.each_layer() if n.source_layer >= 0}
    except Exception:
        return []
    used = {(layout.get_info(li).layer, layout.get_info(li).datatype) for li in layout.layer_indexes()
            if any(not c.bbox_per_layer(li).empty() for c in layout.each_cell())}
    return [f"{l}/{d}" for l, d in sorted(used - known)]


# ----------------------------------------------------------------------------------- wafer.space (GF180MCU)
# Mirrors wafer-space/gf180mcu-precheck (Apache-2.0): scripts/klayout/check_top.py, check_size.py, read_layout.py,
# generate_id.py and the PDK's density deck (rule_decks/density.rb).

WS_PDK = ("gf180mcuD", "792ef67037d74c8c51811eab3ce23cf793491296")    # the PDK and open_pdks commit the precheck pins
WS_DIE = (3932.0, 5122.0)                     # 3880 x 5070 um user area plus a 26 um seal ring on each side
WS_SAW = 60.0                                 # saw street between the parts of a split slot
WS_SLOTS = {"1x1": (1, 1), "0p5x1": (2, 1), "1x0p5": (1, 2), "0p5x0p5": (2, 2)}
WS_FILL = 4                                   # dummy fill datatype, counted as drawing (read_layout.py)
# global density over the die (layer, min %, max %)
WS_DENSITY = [("COMP", 22, 25, 70), ("Poly2", 30, 14, None), ("Metal1", 34, 30, None), ("Metal2", 36, 30, None),
              ("Metal3", 42, 30, None), ("Metal4", 46, 30, None), ("Metal5", 81, 30, None)]


def ws_slot_size(slot: str) -> tuple[float, float]:
    dx, dy = WS_SLOTS[slot]
    return (WS_DIE[0] - (dx - 1) * WS_SAW) / dx, (WS_DIE[1] - (dy - 1) * WS_SAW) / dy


def ws_id_boxes(w: float, h: float) -> dict[str, tuple[float, float, float, float]]:
    """Where the Chip-on-Board ID cells must sit (generate_id.py), in um."""
    return {"gf180mcu_ws_ip__qrcode_id": (26, 26, 168.8, 168.8), "gf180mcu_ws_ip__shuttle_id": (26, 175.6, 85.5, 371.1),
            "gf180mcu_ws_ip__project_id": (175.6, 26, 371.1, 85.5),
            "gf180mcu_ws_ip__marker": (w - 36 - 245, h - 36 - 245, w - 36, h - 36)}


def ws_checks(layout: kdb.Layout, cell: kdb.Cell, pdk: Pdk, params: dict) -> list[Check]:
    out: list[Check] = []
    dbu = layout.dbu
    name, commit = WS_PDK
    if pdk.name != name:
        out.append(Check("ws_pdk", f"PDK is {name}", "fail", f"this project uses {pdk.name}; wafer.space runs the precheck on {name} only"))
    else:
        out.append(Check("ws_pdk", f"PDK is {name}", "pass" if pdk.version.startswith(commit[:12]) else "warn",
                         "" if pdk.version.startswith(commit[:12]) else
                         f"open_pdks {pdk.version[:12] or 'unknown'}; the precheck pins {commit[:12]} (run `set-pdk` to move)"))
    bb = cell.dbbox()
    out.append(Check("ws_origin", "Die starts at the origin (0,0)", "pass" if not bb.empty() and bb.left == 0 and bb.bottom == 0 else "fail",
                     f"lower-left is {bb.left:g},{bb.bottom:g} um" if not bb.empty() else "the cell is empty"))
    high = [n for n, key in (("Via5", (82, 0)), ("MetalTop", (53, 0))) if not _region(layout, cell, key).is_empty()]
    out.append(Check("ws_5lm", "5-metal stack: nothing on Via5 or MetalTop", "fail" if high else "pass",
                     f"shapes on {', '.join(high)}" if high else ""))
    ring = not _region(layout, cell, (167, 5)).is_empty()
    out.append(Check("ws_seal_ring", "Seal ring (GUARD_RING_MK 167/5) around the die", "pass" if ring else "fail",
                     "" if ring else "add the seal ring: the project template's flow (KLayout.SealRing) or `make librelane-padring` makes it"))
    slot = str(params.get("slot") or "1x1")
    if slot not in WS_SLOTS:
        out.append(Check("ws_slot", "Die size matches the slot", "fail", f"unknown slot {slot}; one of {', '.join(WS_SLOTS)}"))
    else:
        w, h = ws_slot_size(slot)
        ok = not bb.empty() and abs(bb.width() - w) < 1e-6 and abs(bb.height() - h) < 1e-6
        out.append(Check("ws_slot", f"Die is exactly {w:g} x {h:g} um (slot {slot})", "pass" if ok else "fail",
                         "" if ok else f"the die is {bb.width():g} x {bb.height():g} um"))
    area = bb.width() * bb.height() / dbu / dbu if not bb.empty() else 0
    low = []
    for label, layer, lo, hi in WS_DENSITY:
        r = (_region(layout, cell, (layer, 0)) + _region(layout, cell, (layer, WS_FILL))).merged()
        pct = 100 * r.area() / area if area else 0
        if pct < lo or (hi is not None and pct > hi):
            low.append(f"{label} {pct:.1f}% (needs {'>= ' + str(lo) if hi is None else f'{lo}-{hi}'}%)")
    out.append(Check("ws_density", "Global density with the dummy fill (COMP 25-70%, Poly2 >= 14%, Metal1-5 >= 30%)",
                     "fail" if low else "pass", "; ".join(low) + ("; add dummy fill (datatype 4)" if low else "")))
    cob = str(params.get("cob", "no")).lower() in ("yes", "true", "1", "on")
    if cob:
        bad = []
        for cname, box in ws_id_boxes(bb.width(), bb.height()).items():
            c = layout.cell(cname)
            insts = [i.child_inst() for i in c.each_parent_inst()] if c else []
            if len(insts) != 1:
                bad.append(f"{cname}: {len(insts)} instances" if c else f"{cname} missing")
            elif insts[0].dbbox() != kdb.DBox(*box):
                b = insts[0].dbbox()
                bad.append(f"{cname} at {b.left:g},{b.bottom:g};{b.right:g},{b.top:g} (expected {','.join(f'{v:g}' for v in box)})")
        out.append(Check("ws_id_cells", "Chip-on-Board ID cells placed once where the template has them", "fail" if bad else "pass",
                         "; ".join(bad) + ("; take them from the project template (chip_top.sv: do not remove)" if bad else "")))
        out.append(Check("ws_pad_mask", "Pad openings cover the CoB pad mask", "manual",
                         "the platform's precheck compares Pad (37/0) with the golden mask of the slot; keep the template's pad ring"))
    return out


# ----------------------------------------------------------------------------------- ChipFoundry (Caravel, SKY130)
# Mirrors chipfoundry/cf-precheck (Apache-2.0): checks/topcell.py, illegal_cellname.py, xor.py with
# drc_scripts/erase_box.tcl + xor.rb.drc, and met_min_ca_density.lydrc (which measures inside the prBoundary).

CF_WRAPPERS = {"digital": "user_project_wrapper", "analog": "user_analog_project_wrapper"}
CF_AREA = (0.0, 0.0, 2920.0, 3520.0)                         # the user area (um)
CF_EDGE = (-43.63, -38.27, 2963.25, 3557.95)                 # the outer edge of the power rings: what the XOR compares
# erase_box.tcl (cf-precheck src/cf_precheck/drc_scripts/, 053b6d2) runs Magic's `erase metal5` on the left / right
# and `erase metal4` at the top / bottom: the user's straps may run into the rings. Erasing a metal in Magic also takes
# the contacts on it (a contact loses that residue and keeps the other metal): via4 (71/44) with met5, via3 (70/44)
# and via4 with met4 (tried with Magic in ChipFoundry's precheck image on sky130A); a via3 at a side stays.
_CF_MAGIC_ERASE = {"metal5": [(72, 20), (71, 44)], "metal4": [(71, 20), (70, 44), (71, 44)]}
CF_ERASE = [(box, layer) for box, metal in (((-43.63, 0, 0, 3520), "metal5"), ((2920, 0, 2963.25, 3520), "metal5"),
                                            ((0, 3520, 2920, 3557.95), "metal4"), ((0, -38.27, 2920, 0), "metal4"))
            for layer in _CF_MAGIC_ERASE[metal]]
PIN_DT, LABEL_DT = 16, 5                                     # sky130 pin and label purposes


def cf_top(params: dict) -> str:
    return CF_WRAPPERS.get(str(params.get("wrapper") or "digital"), CF_WRAPPERS["digital"])


def cf_edge(layout: kdb.Layout, cell: kdb.Cell) -> dict[tuple[int, int], kdb.Region]:
    """The wrapper's edge as the XOR sees it, per layer: shapes outside the user area up to the rings' outer edge,
    flattened, without labels; pin shapes count as the drawn layer (Magic reads them as the same material)."""
    um = lambda b: kdb.Box(*(round(v / layout.dbu) for v in b))
    ring = kdb.Region(um(CF_EDGE)) - kdb.Region(um(CF_AREA))
    out: dict[tuple[int, int], kdb.Region] = {}
    for li in layout.layer_indexes():
        info = layout.get_info(li)
        if info.datatype == LABEL_DT:
            continue
        key = (info.layer, 20 if info.datatype == PIN_DT else info.datatype)
        r = kdb.Region(cell.begin_shapes_rec(li)) & ring
        for box, layer in CF_ERASE:
            if key == layer:
                r -= kdb.Region(um(box))
        if not r.is_empty():
            out[key] = (out[key] + r).merged() if key in out else r.merged()
    return out


def cf_xor(layout: kdb.Layout, cell: kdb.Cell, golden: Path, top: str) -> dict[str, int]:
    """Differences per layer between the edge of `cell` and that of the empty wrapper in `golden` (in um, the units of
    both: the golden file may use another dbu)."""
    g = kdb.Layout()
    g.read(str(golden))
    gc = g.cell(top) or g.top_cell()
    a, b = cf_edge(layout, cell), cf_edge(g, gc)
    out = {}
    for key in sorted(set(a) | set(b)):
        ra = (a.get(key) or kdb.Region()).transformed(kdb.ICplxTrans(layout.dbu / 0.001))
        rb = (b.get(key) or kdb.Region()).transformed(kdb.ICplxTrans(g.dbu / 0.001))
        n = (ra ^ rb).count()
        if n:
            out[f"{key[0]}/{key[1]}"] = n
    return out


def caravel_checks(layout: kdb.Layout, cell: kdb.Cell, run: Path, tree: dict) -> list[dict]:
    """The repository tree's own checks: its views come from the run whose GDS is the exported layout (the top cell
    the same), and what write_tree could not do."""
    from undine.design import librelane
    out = []
    same = librelane.run_top_sha(run, cell.name) == librelane.top_sha(layout, cell)
    out.append(Check("cf_tree_run", f"The repository's views come from the run of this layout ({run.name})",
                     "pass" if same else "warn", "" if same else
                     "the run's final GDS has another top cell than the exported layout: import that run's GDS, or "
                     "export with run naming the run it came from").public())
    if tree["warnings"]:
        out.append(Check("cf_tree", "Repository tree complete", "warn", "; ".join(tree["warnings"])).public())
    return out


def cf_checks(layout: kdb.Layout, cell: kdb.Cell, pdk: Pdk, params: dict, golden: Path | None) -> list[Check]:
    out: list[Check] = []
    top = cf_top(params)
    if pdk.name not in ("sky130A", "sky130B"):
        out.append(Check("cf_pdk", "PDK is sky130A or sky130B", "fail", f"this project uses {pdk.name}"))
    badn = [c.name for c in layout.each_cell() if "#" in c.name or "/" in c.name]
    out.append(Check("cf_cellnames", "No '#' or '/' in cell names", "fail" if badn else "pass", ", ".join(badn[:4])))
    prb = _region(layout, cell, (235, 4))
    area = kdb.DBox(*CF_AREA)
    ok = not prb.is_empty() and prb.bbox().to_dtype(layout.dbu) == area
    out.append(Check("cf_prboundary", "prBoundary (235/4) covers the user area 0,0 to 2920,3520 um", "pass" if ok else "fail",
                     "" if ok else ("missing: the clear-area density deck measures inside it" if prb.is_empty() else
                                    f"it spans {prb.bbox().to_dtype(layout.dbu)}")))
    edge = kdb.DBox(*CF_EDGE)
    bb = cell.dbbox()
    outside = not bb.empty() and (bb + edge) != edge
    out.append(Check("cf_extent", "Nothing beyond the power rings' outer edge", "fail" if outside else "pass",
                     f"the layout spans {bb.left:g},{bb.bottom:g} to {bb.right:g},{bb.top:g} um" if outside else ""))
    title = f"Edge of the wrapper matches Caravel's empty {top} (XOR)"
    if golden is None:
        out.append(Check("cf_xor", title, "manual",
                         f"give the path of {top}_empty.gds (github.com/chipfoundry/caravel, gds/) as golden_gds to compare here; "
                         "cf-precheck compares the pins and power rings outside the user area"))
    else:
        diff = cf_xor(layout, cell, golden, top)
        out.append(Check("cf_xor", title, "fail" if diff else "pass",
                         ", ".join(f"{k}: {n}" for k, n in list(diff.items())[:6]) +
                         (" differences; start from the empty wrapper and keep its edge as it is" if diff else "")))
    out.append(Check("cf_gpio", "GPIO defaults in verilog/rtl/user_defines.v", "manual",
                     "cf-precheck reads USER_CONFIG_GPIO_5..37_INIT from the repository (analog: 14-24 are skipped)"))
    out.append(Check("cf_oeb", "io_oeb drive and power (CVC)", "manual", "cf-precheck runs CVC on the extracted netlist"))
    return out


# ----------------------------------------------------------------------------------- entry points


def gds_options() -> kdb.SaveLayoutOptions:
    """How a bundle's GDS is written: GDS2 without KLayout's context information. KLayout keeps that (PCell and
    library references, meta information) in a structure `$$$CONTEXT_INFO$$$` that it hides when it reads the file,
    but which every other reader sees as a second top cell: Tiny Tapeout's precheck (gdstk) then fails "GDS top level
    not unique" and checks the analog pins on the wrong top cell. A bundle's cells are plain geometry: nothing is lost."""
    opt = kdb.SaveLayoutOptions()
    opt.format = "GDS2"
    opt.write_context_info = False
    return opt


_GDS_BGNSTR, _GDS_STRNAME, _GDS_SNAME = 0x05, 0x06, 0x12


def gds_top_cells(path: Path) -> list[str]:
    """The top cells of a GDS file as a reader other than KLayout sees them (gdstk's top_level(), which Tiny Tapeout's
    precheck uses): every structure that no SREF / AREF of another one names, `$$$CONTEXT_INFO$$$` included. Read
    from the stream's records, in the file's order."""
    data = Path(path).read_bytes()
    names, refs, pos = [], set(), 0
    while pos + 4 <= len(data):
        n, rec = struct.unpack_from(">HB", data, pos)
        if n < 4:
            break
        if rec in (_GDS_STRNAME, _GDS_SNAME):
            name = data[pos + 4:pos + n].rstrip(b"\0").decode("ascii", "replace")
            (names.append if rec == _GDS_STRNAME else refs.add)(name)
        elif rec == 0x04:                                # ENDLIB
            break
        pos += n
    return [x for x in names if x not in refs]


def stream_tops(layout: kdb.Layout) -> list[str]:
    """gds_top_cells of `layout` as the export writes it (gds_options)."""
    with tempfile.TemporaryDirectory() as t:
        f = Path(t) / "layout.gds"
        layout.write(str(f), gds_options())
        return gds_top_cells(f)


def _tt_own_cells(layout: kdb.Layout, cell_name: str, top: str, pdk: Pdk | None) -> list[str]:
    """The names of the design's own cells under `cell_name` (see tt_cell_names)."""
    src = layout.cell(cell_name)
    if src is None:
        raise KeyError(f"no layout cell {cell_name}")
    prof = pdk.profile if pdk is not None else None
    out = []
    for ci in sorted(src.called_cells()):
        c = layout.cell(ci)
        name = c.name
        if name.startswith(top + "__") or (prof is not None and prof.stdcell(name) is not None) \
                or any(m.name == "undine.pdks.pcell" for m in c.each_meta_info()):
            continue
        out.append(name)
    return out


def tt_cell_names(layout: kdb.Layout, cell_name: str, top: str, pdk: Pdk | None) -> dict[str, str]:
    """{name: <top>__<name>} for every cell under `cell_name` that is the design's own: a library's cells (sar_decap),
    a package's macros (ana_cdac8) and their own sub-cells. All projects of a shuttle are merged into one GDS, and
    another project may have a cell of the same generic name with other content (another version of the same package,
    its own `sar_decap`); Tiny Tapeout's precheck checks only the characters of cell names. The PDK's standard cells
    (Profile.stdcell) and its generated PCell variants (meta information undine.pdks.pcell; their names end in a
    hash of their parameters) keep their names, as do cells already named <top>__... and cells whose <top>__<name>
    the layout already has (tt_names_check warns about those)."""
    taken = {c.name for c in layout.each_cell()} | {top}
    return {n: f"{top}__{n}" for n in _tt_own_cells(layout, cell_name, top, pdk) if f"{top}__{n}" not in taken}


def tt_names_check(layout: kdb.Layout, cell_name: str, top: str, pdk: Pdk | None) -> Check:
    """generic_checks' `cellnames` on the names the GDS will carry: the top cell `top` and the cells under it, the
    design's own as <top>__<name> (tt_cell_names). The <top>__ prefix does not count towards the 32-character note,
    and an own cell that keeps its generic name because <top>__<name> is taken warns."""
    names = tt_cell_names(layout, cell_name, top, pdk)
    under = [layout.cell(ci).name for ci in layout.cell(cell_name).called_cells()]
    bad = [n for n in [top] + under if not re.fullmatch(r"[A-Za-z0-9_$.+-]+", n)]
    long = [n for n in [top] + under if len(n) > 32]
    kept = [n for n in _tt_own_cells(layout, cell_name, top, pdk) if n not in names]
    title = "Cell names use plain characters"
    if bad:
        return Check("cellnames", title, "fail", f"illegal: {', '.join(bad[:5])}")
    if kept:
        return Check("cellnames", title, "warn", f"keep their generic names in the GDS because {top}__<name> is "
                     f"already a cell: {', '.join(kept[:5])}")
    pre = f"; {len(names)} sub-cells are named {top}__<name> in the GDS" if names else ""
    if long:
        return Check("cellnames", title, "warn",
                     f"{len(long)} names longer than 32 characters (fine for GDSII-2, old tools truncate){pre}")
    return Check("cellnames", title, "pass", pre[2:])


def tt_submitted(layout: kdb.Layout, cell_name: str, top: str, pdk: Pdk | None) -> tuple[kdb.Layout, kdb.Cell, dict]:
    """What is submitted to Tiny Tapeout: renamed_copy with the design's own sub-cells renamed (tt_cell_names), and
    that renaming. The library keeps its names."""
    names = tt_cell_names(layout, cell_name, top, pdk)
    new, nc = renamed_copy(layout, cell_name, top)
    for old, name in names.items():
        if (c := new.cell(old)) is not None:
            c.name = name
    return new, nc, names


def _flat_shapes(layout: kdb.Layout, cell: kdb.Cell) -> dict[tuple[int, int], tuple[kdb.Region, list[str]]]:
    """Per layer / datatype: the cell's geometry with everything under it (a merged-on-compare Region), and its texts."""
    out = {}
    for li in layout.layer_indexes():
        info = layout.get_info(li)
        r = kdb.Region(cell.begin_shapes_rec(li))
        texts = sorted(f"{t.string} {t.trans.disp}" for t in kdb.Texts(cell.begin_shapes_rec(li)).each())
        if not r.is_empty() or texts:
            out[(info.layer, info.datatype)] = (r, texts)
    return out


def gds_check(path: Path, top: str, layout: kdb.Layout, cell_name: str, renamed: dict | None = None) -> Check:
    """The GDS as written against the layout it came from: one top cell, `top`, as gdstk reads it (gds_top_cells),
    and the same geometry and texts on every layer (an XOR of the flattened shapes) as `cell_name` in `layout`."""
    title = "The written GDS has one top cell and the layout's geometry"
    tops = gds_top_cells(path)
    if tops != [top]:
        return Check("gds_written", title, "fail", f"top cells of the file: {', '.join(tops[:4])} (expected only {top})")
    back = kdb.Layout()
    back.read(str(path))
    a, b = _flat_shapes(layout, layout.cell(cell_name)), _flat_shapes(back, back.cell(top))
    diff = [f"{k[0]}/{k[1]}" for k in sorted(set(a) | set(b))
            if k not in a or k not in b or not (a[k][0] ^ b[k][0]).is_empty() or a[k][1] != b[k][1]]
    if diff:
        return Check("gds_written", title, "fail", f"differs from the layout on {', '.join(diff[:6])}")
    names = f"; {len(renamed)} sub-cells renamed to {top}__<name>" if renamed else ""
    return Check("gds_written", title, "pass", f"top cell {top}, XOR-equal to the layout on {len(a)} layers{names}")


def renamed_copy(layout: kdb.Layout, cell_name: str, top: str) -> tuple[kdb.Layout, kdb.Cell]:
    """What is submitted: a layout whose only top cell is `top` (a copy of `cell_name` and everything below it)."""
    src = layout.cell(cell_name)
    if src is None:
        raise KeyError(f"no layout cell {cell_name}")
    new = kdb.Layout()
    new.dbu = layout.dbu
    nc = new.create_cell(top)
    nc.copy_tree(src)
    return new, nc


def run_checks(layout: kdb.Layout, cell_name: str, pdk: Pdk | None, target: str, params: dict,
               golden: Path | None = None) -> list[dict]:
    """The target's layout checks. `golden`: Caravel's empty wrapper for the ChipFoundry XOR (a path the server
    allows; the caller checks it)."""
    if target not in TARGETS:
        raise KeyError(f"unknown target {target}")
    t = TARGETS[target]
    if layout.cell(cell_name) is None:
        raise KeyError(f"no layout cell {cell_name}")
    if t["family"] and (not pdk or pdk.profile.family != t["family"]):
        raise ValueError(f"{t['label']} needs a {t['family']} PDK (this project uses {pdk.profile.family if pdk else 'none'})")
    max_metal = t["max_metal"] or params.get("max_metal") or None
    if target == "tt-sky130-analog":
        top = (params.get("top_module") or "").strip() or cell_name
        # the submitted GDS also names the design's own sub-cells <top>__<name> (tt_submitted): only the names
        # differ, so the checks run on the library's names, which their details then use, and only `cellnames`
        # looks at the submitted ones; gds_written checks the written file's geometry
        sub, cell = renamed_copy(layout, cell_name, top)
        names = tt_names_check(layout, cell_name, top, pdk)
        return [(names if c.id == "cellnames" else c).public() for c in generic_checks(sub, cell, pdk, max_metal)] + \
            [c.public() for c in tt_checks(sub, cell, pdk, {**params, "top_module": top})]
    if target == "chipfoundry-caravel":
        sub, cell = renamed_copy(layout, cell_name, cf_top(params))
        # the wrapper's power rings lie below and left of the origin by design: cf_extent checks the extent instead
        return [c.public() for c in generic_checks(sub, cell, pdk, max_metal) + cf_checks(sub, cell, pdk, params, golden)
                if c.id != "origin"]
    if target == "wafer-space-gf180":
        sub, cell = renamed_copy(layout, cell_name, cell_name)
        own = ws_checks(sub, cell, pdk, params)
        return [c.public() for c in generic_checks(sub, cell, pdk, None) if c.id != "origin"] + [c.public() for c in own]
    return [c.public() for c in generic_checks(layout, layout.cell(cell_name), pdk, max_metal)]


def _tool_versions() -> dict:
    return {n: v for n in ("klayout", "magic", "netgen", "ngspice") if (v := tools.version(n))}


def _lef(name: str, layout: kdb.Layout, cell: kdb.Cell, pdk: Pdk, tiles: str) -> str:
    """Pin-only abstract: the template pins at their fixed positions plus the power stripes of the layout."""
    dbu = layout.dbu
    tpl = tt_template(tiles)
    pins = tt_pins(layout, cell, pdk.profile)
    um = lambda nm: f"{nm / 1000:.3f}".rstrip("0").rstrip(".") if nm % 10 else f"{nm / 1000:.3f}"
    L = ["VERSION 5.7 ;", 'BUSBITCHARS "[]" ;', 'DIVIDERCHAR "/" ;', "", f"MACRO {name}", "  CLASS BLOCK ;", f"  FOREIGN {name} ;",
         "  ORIGIN 0 0 ;", f"  SIZE {tpl['die'][0] / 1000:.3f} BY {tpl['die'][1] / 1000:.3f} ;", "  SYMMETRY X Y R90 ;"]
    for n in ("VDPWR", "VGND"):
        L += [f"  PIN {n}", "    DIRECTION INOUT ;", f"    USE {'GROUND' if n == 'VGND' else 'POWER'} ;", "    PORT", "      LAYER met4 ;"]
        L += [f"        RECT {b[0] * dbu:.3f} {b[1] * dbu:.3f} {b[2] * dbu:.3f} {b[3] * dbu:.3f} ;" for b in pins.get(n, [])]
        L += ["    END", f"  END {n}"]
    for n, p in tpl["pins"].items():
        r = p["rect"]
        L += [f"  PIN {n}", f"    DIRECTION {p['direction']} ;", f"    USE {p['use']} ;", "    PORT", f"      LAYER {p['layer']} ;",
              f"        RECT {r[0] / 1000:.3f} {r[1] / 1000:.3f} {r[2] / 1000:.3f} {r[3] / 1000:.3f} ;", "    END", f"  END {n}"]
    L += [f"END {name}", "", "END LIBRARY", ""]
    return "\n".join(L)


def _verilog(top: str) -> str:
    return f"""/*
 * Port stub for {top} (generated by Undine). The analog design itself is the layout; this file only declares the pins.
 * SPDX-License-Identifier: Apache-2.0
 */

`default_nettype none

module {top} (
    input  wire       VGND,
    input  wire       VDPWR,    // 1.8v power supply
    input  wire [7:0] ui_in,    // Dedicated inputs
    output wire [7:0] uo_out,   // Dedicated outputs
    input  wire [7:0] uio_in,   // IOs: Input path
    output wire [7:0] uio_out,  // IOs: Output path
    output wire [7:0] uio_oe,   // IOs: Enable path (active high: 0=input, 1=output)
    inout  wire [7:0] ua,       // Analog pins, only ua[5:0] can be used
    input  wire       ena,      // always 1 when the design is powered, so you can ignore it
    input  wire       clk,      // clock
    input  wire       rst_n     // reset_n - low to reset
);

endmodule
"""


def _info_yaml(top: str, tiles: str, analog_pins: int, info: dict, title: str, author: str, description: str) -> str:
    """`info`: tt_info(params). The ua[] descriptions past analog_pins are left out: those pads are not connected."""
    q = lambda s: json.dumps(s, ensure_ascii=False)
    desc = lambda k, i: info[k][i] if k != "ua" or i < analog_pins else ""
    out = ["# Tiny Tapeout project information (generated by Undine; check it against the current template)", "project:",
           f"  title:        {q(title)}", f"  author:       {q(author)}", '  discord:      ""', f"  description:  {q(description)}",
           f"  language:     {q(info['language'])}", f"  clock_hz:     {info['clock_hz']}", f'  tiles: "{tiles}"',
           f"  analog_pins: {analog_pins}", "  uses_vapwr: false    # Undine exports for the 1.8 V template only",
           f'  top_module:  "{top}"', "  source_files:", '    - "project.v"', "", "pinout:"]
    out += [f"  {k}[{i}]: {q(desc(k, i))}" for k, n in TT_PIN_GROUPS.items() for i in range(n)]
    out += ["", "yaml_version: 6", ""]
    return "\n".join(out)


def _info_md(analog_pins: int, info: dict, description: str) -> str:
    """docs/info.md, the datasheet page: the described pins and the clock, for the designer to complete."""
    cell = lambda s: s.replace("\\", "\\\\").replace("|", "\\|")
    rows = [f"| {k}[{i}] | {cell(d)} |" for k, n in TT_PIN_GROUPS.items() for i in range(n)
            if (d := info[k][i]) and (k != "ua" or i < analog_pins)]
    hz = info["clock_hz"]
    unit = (f" ({hz / 1e6:g} MHz)" if hz >= 1_000_000 else f" ({hz / 1e3:g} kHz)" if hz >= 1000 else "")
    clock = (f"The design is clocked from `clk` at {hz} Hz{unit}." if hz else
             "The design does not use `clk` (`clock_hz: 0`).")
    pins = (["The pins the design uses:", "", "| Pin | Description |", "|---|---|", *rows] if rows else
            ["Say which pins the design uses: describe them in the export's pin fields (`ui`, `uo`, `uio`, `ua`) or here."])
    return "\n".join(["## How it works", "", description or "Describe the circuit.", "", "## How to test", "",
                      "Explain how to test the design: which levels and sequences to apply, and what to measure.", "",
                      clock, "", *pins, "", "## External hardware", "", "None.", ""])


TT_DOCS_SECTIONS = ("How it works", "How to test", "External hardware")    # what the template's docs page has
TT_DOCS_MAX = 1 << 20                         # bytes of the Markdown file, and of each file it shows
_MD_IMAGE = re.compile(r"!\[[^\]]*\]\(\s*<?([^)\s>]+)>?(?:\s+[\"'][^)]*[\"'])?\s*\)")
_MD_HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*#*\s*$", re.M)
_MD_IMAGE_REF = re.compile(r"!\[([^\]]*)\]\[([^\]]*)\]")            # ![alt][ref], ![ref][]
_MD_REF_DEF = re.compile(r"^ {0,3}\[([^\]]+)\]:\s*<?([^\s>]+)>?", re.M)
_HTML_IMG = re.compile(r"<img\b[^>]*?\bsrc\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>]+))", re.I)


def _image_links(text: str) -> list[str]:
    """The images a Markdown text shows, in order and once each: inline (`![..](x.png)`), by reference (`![..][ref]`
    or `![ref][]` with a definition `[ref]: x.png`) and as HTML (`<img src="x.png">`)."""
    refs = {k.strip().casefold(): v for k, v in _MD_REF_DEF.findall(text)}
    links = list(_MD_IMAGE.findall(text))
    for alt, ref in _MD_IMAGE_REF.findall(text):
        target = refs.get((ref or alt).strip().casefold())
        if target:
            links.append(target)
    links += [next(x for x in m if x) for m in _HTML_IMG.findall(text) if any(m)]
    return list(dict.fromkeys(links))


def tt_docs(project_path: Path, docs) -> dict | None:
    """The export's `docs` param: a Markdown file of the project (a path from the project directory, e.g.
    libs/<lib>/info.md, a library's datasheet) that becomes the bundle's docs/info.md in place of the page to complete
    (_info_md). None when it is blank. Refused (ValueError) unless it is a readable UTF-8 .md file of at most
    TT_DOCS_MAX bytes inside the project. The images it shows by a relative link (`![..](block.png)`, `![..][ref]`
    or `<img src="block.png">`: _image_links; below its folder) go along into docs/ at the same relative path.
    Returns {"path" (from the project), "text", "assets": [(source, path in docs/)], "missing": [links to no file, or
    out of its folder], "sections": [the template's sections it lacks]}."""
    if docs is None or (isinstance(docs, str) and not docs.strip()):
        return None
    if not isinstance(docs, str):
        raise ValueError(f"'docs' is a path from the project directory to a Markdown file, not {type(docs).__name__}")
    root = os.path.realpath(project_path)
    src = os.path.realpath(os.path.join(root, docs.strip()))
    if not src.startswith(root + os.sep):
        raise ValueError(f"'docs' {docs!r}: not a file of the project (a path from the project directory, e.g. "
                         "libs/<lib>/info.md)")
    if not os.path.isfile(src):
        raise ValueError(f"'docs' {docs!r}: no such file in the project")
    if not src.lower().endswith(".md"):
        raise ValueError(f"'docs' {docs!r}: not a Markdown file (.md); it becomes docs/info.md")
    if os.path.getsize(src) > TT_DOCS_MAX:
        raise ValueError(f"'docs' {docs!r}: larger than {TT_DOCS_MAX} bytes")
    try:
        text = Path(src).read_text(encoding="utf-8")
    except UnicodeDecodeError as e:
        raise ValueError(f"'docs' {docs!r}: not UTF-8 text ({e})") from e
    base = os.path.dirname(src)
    assets, missing = [], []
    for link in _image_links(text):
        if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:|^/|^#", link):        # a URL, an absolute path, an anchor: as it is
            continue
        target = os.path.realpath(os.path.join(base, link.split("#")[0].split("?")[0]))
        rel = os.path.relpath(target, base)
        if (not target.startswith(base + os.sep) or not os.path.isfile(target)
                or os.path.getsize(target) > TT_DOCS_MAX or rel == "info.md"):
            missing.append(link)
            continue
        assets.append((Path(target), rel))
    heads = {h.strip().casefold() for h in _MD_HEADING.findall(text)}
    return {"path": os.path.relpath(src, root), "text": text, "assets": assets, "missing": missing,
            "sections": [x for x in TT_DOCS_SECTIONS if x.casefold() not in heads]}


def _tt_docs_check(docs: dict) -> Check:
    """docs/info.md from the project's file (tt_docs): the template's sections it lacks and the images it shows that
    did not go along warn (Tiny Tapeout's docs workflow builds the datasheet from it)."""
    bad = ([f"no section {', '.join(repr(x) for x in docs['sections'])}"] if docs["sections"] else []) + \
          ([f"shows {', '.join(docs['missing'])}, which is no file below its folder (not copied)"] if docs["missing"] else [])
    shown = f"; with {len(docs['assets'])} image{'' if len(docs['assets']) == 1 else 's'}" if docs["assets"] else ""
    return Check("tt_docs", "docs/info.md is the project's datasheet", "warn" if bad else "pass",
                 f"from {docs['path']}{shown}" + (": " + "; ".join(bad) if bad else ""))


def _tt_submit(top: str, tiles: str, analog_pins: int, vendored: bool, docs: str | None = None) -> str:
    """SUBMIT.md of a Tiny Tapeout bundle: what goes into the project repository and what the template keeps."""
    copy = "gds lef src docs info.yaml" + (" vendor" if vendored else "")
    note = ("\n   `vendor/` carries the licences and notices of the packages whose cells the GDS contains (LICENSES.md)."
            if vendored else "")
    return f"""# Submitting {top} to Tiny Tapeout

Generated by Undine. The local checks in report.json mirror the layout checks of Tiny Tapeout's precheck
(tt-support-tools); the precheck the template's GitHub workflows run is the judge. Read
https://tinytapeout.com/specs/analog/ first: shuttles, templates and prices change.

1. Create a repository from https://github.com/TinyTapeout/ttsky-analog-template (*Use this template*) and clone it.
   Keep what the template has besides these files: `.github/` (its workflows: gds, precheck, viewer, docs), `test/`,
   `LICENSE` and `.gitignore`.
2. Copy this bundle over it: `{copy}`.{note}
   Compare `info.yaml` with the template's before committing; leave `report.json` and this file out, or keep them for
   your records.
3. {f"`docs/info.md` is `{docs}` of the project (the export's `docs`): check that it says how it works, how to test it and what external hardware it needs" if docs else "Complete `docs/info.md` (how it works, how to test, external hardware)"}: the docs workflow checks it.
4. Turn on GitHub Actions and Pages, push, and wait until the `gds` and `docs` workflows pass. The `gds` workflow
   runs the precheck with the tools tt-support-tools pins (precheck/default.nix, precheck/tool-versions.json).
   To run it before pushing, check out tt-support-tools (the ref the template's workflow uses) and, from anywhere,
   run `python3 <tt-support-tools>/precheck/precheck.py --gds <repository>/gds/{top}.gds --tech sky130A`: it reads
   `info.yaml` and `lef/{top}.lef` next to the GDS's directory. It needs PDK_ROOT holding sky130A at the version the
   template's precheck action pins, Python with the packages of precheck/requirements.txt (gdstk, klayout,
   yowasp-yosys) and Magic on PATH; with other Magic or KLayout versions than the pinned ones, the workflow's result
   still decides.
5. Submit the repository at https://app.tinytapeout.com/: an analog project with {tiles} tiles and
   {analog_pins} analog pin{"" if analog_pins == 1 else "s"}.
"""


def _ws_submit(top: str, params: dict) -> str:
    slot = params.get("slot") or "1x1"
    cob = str(params.get("cob", "no")).lower() in ("yes", "true", "1", "on")
    flags = (f" --slot {slot}" if slot != "1x1" else "") + (" --cob" if cob else "")
    return f"""# Submitting {top} to wafer.space

Generated by Undine. The local checks in report.json mirror the layout checks of the precheck; the precheck itself is the
judge.

1. Run the precheck (https://github.com/wafer-space/gf180mcu-precheck) on the GDS, in its nix shell with the PDK it
   pins (gf180mcuD, open_pdks {WS_PDK[1][:12]}):

       export PDK_ROOT=gf180mcu PDK=gf180mcuD
       python3 precheck.py --input gds/{top}.gds --top {top}{flags}

2. On https://platform.wafer.space create the project with slot size {slot}{' and Chip-on-Board' if cob else ''},
   then give it a link to the GDS (optionally with its SHA256 from report.json). The platform runs the same precheck;
   when it passes, choose *Submit for Manufacturing*.
"""


def _cf_submit(top: str, params: dict, tree: dict | None = None) -> str:
    analog = top == CF_WRAPPERS["analog"]
    if tree:
        return _cf_submit_tree(top, tree)
    return f"""# Submitting {top} to ChipFoundry

Generated by Undine. The local checks in report.json mirror the layout checks of cf-precheck; cf-precheck itself is the
judge, and it also reads files Undine does not make.

1. Put the GDS into your project repository (from chipfoundry/caravel_user_project{'_analog' if analog else ''}) as
   `gds/{top}.gds`, next to:
   - `verilog/rtl/user_defines.v` with the GPIO defaults (USER_CONFIG_GPIO_5..37_INIT{', 14-24 not checked for analog' if analog else ''});
   - `lvs/{top}/lvs_config.json` and the netlists LVS compares with ({'the SPICE netlist of the wrapper' if analog else 'verilog/gl/' + top + '.v and the macros'});
   - `.cf/project.json` (`cf init` makes it).
2. Run the precheck with the ChipFoundry CLI (`pip install chipfoundry-cli`): `cf precheck`.
3. Upload with `cf push`: it sends the GDS, user_defines.v and .cf/project.json.
"""


def _cf_submit_tree(top: str, tree: dict) -> str:
    """SUBMIT.md of a bundle with the repository tree (checks/caravel.py): the local precheck with the PDK versions
    the template pins, then the CLI."""
    t = tree["template"]
    pdk, lvs = t.get("OPEN_PDKS_COMMIT"), t.get("OPEN_PDKS_COMMIT_LVS")
    warn = "".join(f"\n> {w}" for w in tree["warnings"])
    return f"""# Submitting {top} to ChipFoundry

Generated by Undine. `caravel_user_project/` is the repository: the template (chipfoundry/caravel_user_project
{(t.get('rev') or '')[:10]}) without its example design, this design's views from LibreLane run {tree['run']}, its
RTL and netlists, and `openlane/{top}/config.json`. The local checks in report.json mirror the layout checks of
cf-precheck; cf-precheck itself is the judge.
{warn}

1. Make it your repository (`git init`, or copy it over your fork of the template) and run `cf init` there
   (`.cf/project.json`).
2. Run the precheck. `cf precheck` runs it in ChipFoundry's container and uploads the results; to run it locally
   only, run cf-precheck in the same image (`docker.io/chipfoundry/mpw_precheck`), with the golden Caravel the image
   has (`/opt/caravel`) and the PDK the template pins{f' (open_pdks {pdk[:10]})' if pdk else ''}:

       cf-precheck -i <tree> -p <pdk_root>/sky130A -c /opt/caravel --magic-drc

   {f'The template runs LVS with open_pdks {lvs[:10]}; to check that version too, run the `lvs` check again with -p at that PDK.' if lvs else ''}
3. Upload with `cf push`: it sends the GDS, user_defines.v and .cf/project.json.
"""


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


_BUNDLE_NAME = re.compile(r"^[A-Za-z0-9_$][A-Za-z0-9_$.-]*$")


def _bundle_dir(project_path: Path, target: str, top: str) -> Path:
    """<project>/tapeout/<target>/<top>-<time>/, refused unless it stays there: `top` comes from the request (Tiny
    Tapeout's top_module, which allow_fail lets past the tt_top check) or is a cell name, and it names the directory,
    the GDS and the LEF."""
    if target not in TARGETS:
        raise KeyError(f"unknown target {target}")
    if not _BUNDLE_NAME.match(top or ""):
        raise ValueError(f"the top cell's name {top!r} names the bundle's directory and files: use letters, digits, "
                         "_, $, . and - only, not starting with . or -")
    base = os.path.realpath(project_path / "tapeout" / target)
    d = os.path.realpath(os.path.join(base, f"{top}-{time.strftime('%Y%m%d-%H%M%S')}"))
    if not d.startswith(base + os.sep):
        raise ValueError(f"the bundle's directory {d} is not under {base}")
    return Path(d)


def export_bundle(project_path: Path, layout: kdb.Layout, lib: str, cell_name: str, pdk: Pdk, target: str, params: dict,
                  revision: str | None = None, provenance: dict | None = None, golden: Path | None = None,
                  vendor=None, caravel_tree: dict | None = None) -> dict:
    """Writes <project>/tapeout/<target>/<top>-<time>/: GDS, LEF, Verilog stub, info.yaml, docs and report.json (+ zip).
    Tiny Tapeout's docs/info.md is the project's Markdown file params["docs"] names (tt_docs: with the images it shows,
    and a `tt_docs` check), else a page for the designer to complete (_info_md).
    `provenance` goes into report.json: {"layout": content hash of the exported cell, "signoff": Server.signoff()}.
    `vendor(dir)`: writes dir/vendor/ (store/vendor.py: the locked dependency trees and their licences) and returns its
    summary, which report.json lists; when it fails the bundle is written all the same, report.json says why and a
    `vendor` check warns."""
    checks = run_checks(layout, cell_name, pdk, target, params, golden)
    docs = tt_docs(project_path, params.get("docs")) if target == "tt-sky130-analog" else None   # refused first
    top = ((params.get("top_module") or cell_name).strip() if target == "tt-sky130-analog" else
           cf_top(params) if target == "chipfoundry-caravel" else cell_name)
    d = _bundle_dir(project_path, target, top)
    (d / "gds").mkdir(parents=True)
    renamed = None
    if target == "tt-sky130-analog":
        new, nc, renamed = tt_submitted(layout, cell_name, top, pdk)
    else:
        new, nc = renamed_copy(layout, cell_name, top)
    new.write(str(d / "gds" / f"{top}.gds"), gds_options())
    files = [d / "gds" / f"{top}.gds"]
    if target == "tt-sky130-analog":
        written = gds_check(d / "gds" / f"{top}.gds", top, layout, cell_name, renamed)
        if written.status != "pass":                 # never a bundle whose GDS is not the layout
            shutil.rmtree(d)
            raise ValueError(f"not exporting: {written.title.lower()}: {written.detail}")
        checks = checks + [written.public()]
        tiles = params.get("tiles", "1x2")
        for sub in ("lef", "src", "docs"):
            (d / sub).mkdir()
        (d / "lef" / f"{top}.lef").write_text(_lef(top, new, nc, pdk, tiles))
        (d / "src" / "project.v").write_text(_verilog(top))
        (d / "gds" / f"{top}.v").write_text(_verilog(top))              # the precheck reads <gds stem>.v
        info, apins = tt_info(params), _analog_pins(new, nc, params)
        (d / "info.yaml").write_text(_info_yaml(top, tiles, apins, info, params.get("title") or top,
                                                params.get("author", ""), params.get("description", "")))
        (d / "docs" / "info.md").write_text(docs["text"] if docs else _info_md(apins, info, params.get("description", "")))
        files += [d / "lef" / f"{top}.lef", d / "src" / "project.v", d / "gds" / f"{top}.v", d / "info.yaml", d / "docs" / "info.md"]
        if docs:                                     # the library's datasheet and the images it shows
            for src, rel in docs["assets"]:
                (d / "docs" / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, d / "docs" / rel)
                files.append(d / "docs" / rel)
            checks = checks + [_tt_docs_check(docs).public()]
    if target == "wafer-space-gf180":
        (d / "SUBMIT.md").write_text(_ws_submit(top, params))
        files.append(d / "SUBMIT.md")
    tree = None
    if target == "chipfoundry-caravel":
        if caravel_tree:                  # the repository tree (checks/caravel.py): {template, run, project_path, ...}
            from undine.checks import caravel
            tree = caravel.write_tree(d, d / "gds" / f"{top}.gds", **caravel_tree)
            checks = checks + caravel_checks(new, nc, caravel_tree["run"], tree)
        (d / "SUBMIT.md").write_text(_cf_submit(top, params, tree))
        files.append(d / "SUBMIT.md")
    vendored = None
    if vendor is not None:
        try:
            v = vendor(d)
            vendored = {"dir": "vendor", "entries": v["entries"], "pdk": v["pdk"],
                        "licenses": [{k: e.get(k) for k in ("name", "package", "version", "license")}
                                     for e in v["licenses"]["entries"]]}
            files += [p for p in sorted((d / "vendor").glob("*")) if p.is_file()]
        except Exception as e:                       # the layout bundle stands without it; report.json says why
            vendored = {"error": str(e)}
            checks = checks + [Check("vendor", "Dependencies vendored", "warn",
                                     f"vendor/ was not written: {e}").public()]
    if target == "tt-sky130-analog":
        (d / "SUBMIT.md").write_text(_tt_submit(top, tiles, apins, bool(vendored) and "error" not in vendored,
                                                docs["path"] if docs else None))
        files.append(d / "SUBMIT.md")
    report = {"target": target, "label": TARGETS[target]["label"], "params": params, "lib": lib, "cell": cell_name, "top": top,
              "time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "pdk": pdk.id, "tools": _tool_versions(), "design_revision": revision,
              "checks": checks, "files": {str(f.relative_to(d)): _sha(f) for f in files}, **(provenance or {}),
              **({"renamed_cells": renamed} if renamed is not None else {}),
              **({"vendor": vendored} if vendor is not None else {}),
              **({"caravel_user_project": tree} if tree else {}),
              "note": "Local layout checks only. Run the sign-off suite (KLayout, Magic DRC, Magic+Netgen LVS) and the shuttle's own precheck before submitting."}
    (d / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    z = shutil.make_archive(str(d), "zip", d.parent, d.name)
    return {"dir": str(Path("tapeout") / target / d.name), "zip": Path(z).name, "files": sorted(str(p.relative_to(d)) for p in d.rglob("*") if p.is_file()),
            "checks": checks, "report": report}
