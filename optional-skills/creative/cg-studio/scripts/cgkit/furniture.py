"""Parametric furniture + architecture generators.

Every generator is a pure function of its parameters: same params -> the
exact same vertices.  That is the consistency guarantee — a "set" of chairs
or a re-generated scene never drifts.

Contract for every generator (enforced by tests):
  * the asset's bounding box equals the requested overall dimensions
    (width along X, depth along Y, height along Z) exactly;
  * the origin is at floor centre; nothing sits below z = 0;
  * the front faces -Y;
  * every part is a closed, outward-wound shell.

All values in METERS.  Missing params fall back to ``standards.typical``.
"""
from __future__ import annotations

from typing import Callable, Dict, List, Tuple

from . import standards
from .mesh import Asset, Mesh, box_from_bounds, cylinder
from .standards import Issue


def _need(cond: bool, msg: str) -> None:
    if not cond:
        raise ValueError(msg)


# ── tables ──────────────────────────────────────────────────────────────

def _legs(w: float, d: float, h: float, size: float, inset: float, style: str) -> List[Mesh]:
    """Four legs, outer faces ``inset`` in from the top edge, floor to ``h``."""
    out: List[Mesh] = []
    for i, (sx, sy) in enumerate(((-1, -1), (1, -1), (1, 1), (-1, 1))):
        cx = sx * (w / 2 - inset - size / 2)
        cy = sy * (d / 2 - inset - size / 2)
        name = f"leg_{i}"
        if style == "square":
            out.append(box_from_bounds(name, (cx - size / 2, cy - size / 2, 0.0),
                                       (cx + size / 2, cy + size / 2, h), "leg"))
        elif style == "round":
            out.append(cylinder(name, size / 2, h, (cx, cy, 0.0), 16, "leg"))
        elif style == "taper":
            out.append(cylinder(name, size * 0.32, h, (cx, cy, 0.0), 16, "leg",
                                radius_top=size / 2))
        else:
            raise ValueError(f"leg_style must be square|round|taper, got {style!r}")
    return out


def table(width: float, depth: float, height: float, top_thickness: float = 0.03,
          leg_size: float = 0.05, leg_inset: float = 0.04, leg_style: str = "square",
          apron_height: float = 0.08, round_top: bool = False) -> List[Mesh]:
    _need(height > top_thickness + apron_height, "table height must exceed top + apron")
    _need(leg_inset + leg_size < min(width, depth) / 2, "legs do not fit under the top")
    t0 = height - top_thickness
    parts: List[Mesh] = []
    if round_top:
        _need(abs(width - depth) < 1e-9, "round_top needs width == depth")
        parts.append(cylinder("top", width / 2, top_thickness, (0, 0, t0), 48, "top"))
    else:
        parts.append(box_from_bounds("top", (-width / 2, -depth / 2, t0),
                                     (width / 2, depth / 2, height), "top"))
    parts += _legs(width, depth, t0, leg_size, leg_inset, leg_style)
    if apron_height > 0:
        a_t = 0.02
        ix = width / 2 - leg_inset - leg_size / 2   # apron runs leg-centre to leg-centre
        iy = depth / 2 - leg_inset - leg_size / 2
        z0, z1 = t0 - apron_height, t0
        parts += [
            box_from_bounds("apron_front", (-ix, -iy - a_t / 2, z0), (ix, -iy + a_t / 2, z1), "apron"),
            box_from_bounds("apron_back", (-ix, iy - a_t / 2, z0), (ix, iy + a_t / 2, z1), "apron"),
            box_from_bounds("apron_left", (-ix - a_t / 2, -iy, z0), (-ix + a_t / 2, iy, z1), "apron"),
            box_from_bounds("apron_right", (ix - a_t / 2, -iy, z0), (ix + a_t / 2, iy, z1), "apron"),
        ]
    return parts


# ── seating ─────────────────────────────────────────────────────────────

def chair(seat_height: float, seat_width: float, seat_depth: float, height: float,
          seat_thickness: float = 0.03, leg_size: float = 0.035,
          back_style: str = "slats", slats: int = 3) -> List[Mesh]:
    _need(height > seat_height + 0.15, "chair back must rise >= 15 cm above the seat")
    w, d, s = seat_width, seat_depth, seat_height
    hl = leg_size / 2
    o = 0.005   # seat overhangs the legs: realistic, and no coplanar faces to z-fight
    parts = [box_from_bounds("seat", (-w / 2, -d / 2, s - seat_thickness), (w / 2, d / 2, s), "seat")]
    xl, xr = -w / 2 + o, w / 2 - o
    yf, yb = -d / 2 + o, d / 2 - o
    for name, x0 in (("leg_fl", xl), ("leg_fr", xr - leg_size)):
        parts.append(box_from_bounds(name, (x0, yf, 0), (x0 + leg_size, yf + leg_size, s - seat_thickness), "leg"))
    for name, x0 in (("post_bl", xl), ("post_br", xr - leg_size)):
        parts.append(box_from_bounds(name, (x0, yb - leg_size, 0), (x0 + leg_size, yb, height), "leg"))
    bx0, bx1 = xl + leg_size, xr - leg_size
    by0, by1 = yb - hl - 0.01, yb - hl + 0.01
    if back_style == "panel":
        parts.append(box_from_bounds("back_panel", (bx0, by0, s + 0.12), (bx1, by1, height - 0.02), "back"))
    elif back_style == "slats":
        _need(slats >= 1, "slats must be >= 1")
        parts.append(box_from_bounds("back_rail", (bx0, by0, height - 0.08), (bx1, by1, height - 0.01), "back"))
        gap = (bx1 - bx0) / (slats + 1)
        for i in range(slats):
            cx = bx0 + gap * (i + 1)
            parts.append(box_from_bounds(f"slat_{i}", (cx - 0.012, by0 + 0.004, s), (cx + 0.012, by1 - 0.004, height - 0.08), "back"))
    else:
        raise ValueError("back_style must be panel|slats")
    return parts


def stool(seat_height: float, seat_width: float, seat_depth: float | None = None,
          seat_thickness: float = 0.035, leg_radius: float = 0.014) -> List[Mesh]:
    _need(seat_depth is None or abs(seat_depth - seat_width) < 1e-9, "round stool: seat_depth == seat_width")
    r = seat_width / 2
    s0 = seat_height - seat_thickness
    parts = [cylinder("seat", r, seat_thickness, (0, 0, s0), 32, "seat")]
    a = r * 0.45   # legs on a square so each foot-rail is axis-aligned
    pos = ((a, -a), (a, a), (-a, a), (-a, -a))
    for i, (x, y) in enumerate(pos):
        parts.append(cylinder(f"leg_{i}", leg_radius, s0, (x, y, 0), 12, "leg"))
    zr = min(0.30, s0 * 0.45)
    for i in range(4):
        (x0, y0), (x1, y1) = pos[i], pos[(i + 1) % 4]
        # square foot-ring: one rail per side, as thin boxes between leg centres
        lo = (min(x0, x1) - 0.008, min(y0, y1) - 0.008, zr)
        hi = (max(x0, x1) + 0.008, max(y0, y1) + 0.008, zr + 0.016)
        parts.append(box_from_bounds(f"rail_{i}", lo, hi, "rail"))
    return parts


def sofa(width: float, depth: float, seat_height: float, height: float, arm_height: float,
         arm_width: float = 0.18, seats: int = 3, leg_height: float = 0.08,
         back_thickness: float = 0.20, cushion_thickness: float = 0.14) -> List[Mesh]:
    _need(height > arm_height > seat_height > leg_height + cushion_thickness,
          "need height > arm_height > seat_height > leg_height + cushion_thickness")
    _need(seats >= 1, "seats >= 1")
    _need(width > 2 * arm_width + 0.4 * seats, "sofa too narrow for its seats")
    w, d = width, depth
    xi0, xi1 = -w / 2 + arm_width, w / 2 - arm_width
    yb = d / 2 - back_thickness
    parts = [
        box_from_bounds("arm_l", (-w / 2, -d / 2, leg_height), (xi0, d / 2, arm_height), "arm"),
        box_from_bounds("arm_r", (xi1, -d / 2, leg_height), (w / 2, d / 2, arm_height), "arm"),
        box_from_bounds("back", (xi0, yb, leg_height), (xi1, d / 2, height), "frame"),
        box_from_bounds("base", (xi0, -d / 2, leg_height), (xi1, yb, seat_height - cushion_thickness), "frame"),
    ]
    cw = (xi1 - xi0) / seats
    g = 0.004
    for i in range(seats):
        x0 = xi0 + i * cw + (g if i else 0)
        x1 = xi0 + (i + 1) * cw - (g if i < seats - 1 else 0)
        parts.append(box_from_bounds(f"seat_cushion_{i}", (x0, -d / 2, seat_height - cushion_thickness),
                                     (x1, yb, seat_height), "cushion"))
        top = min(height - 0.06, arm_height + 0.25)
        parts.append(box_from_bounds(f"back_cushion_{i}", (x0, yb - 0.16, seat_height), (x1, yb, top), "cushion"))
    for i, (sx, sy) in enumerate(((-1, -1), (1, -1), (1, 1), (-1, 1))):
        cx, cy = sx * (w / 2 - 0.06), sy * (d / 2 - 0.06)
        parts.append(box_from_bounds(f"leg_{i}", (cx - 0.025, cy - 0.025, 0), (cx + 0.025, cy + 0.025, leg_height), "leg"))
    return parts


def bed(mattress: str = "eu_double", top_height: float = 0.55, mattress_thickness: float = 0.25,
        headboard_height: float = 1.10, rail: float = 0.04, headboard_thickness: float = 0.06,
        leg_height: float = 0.12) -> Tuple[List[Mesh], dict]:
    _need(mattress in standards.MATTRESSES, f"mattress must be one of {sorted(standards.MATTRESSES)}")
    _need(headboard_height > top_height, "headboard must rise above the mattress")
    _need(top_height - mattress_thickness > leg_height, "mattress too thick for top_height")
    mw, ml = standards.MATTRESSES[mattress]
    W = mw + 2 * rail
    L = ml + 2 * rail + headboard_thickness
    yh = L / 2 - headboard_thickness          # headboard front face
    zf = top_height - mattress_thickness       # top of frame = mattress underside
    parts = [
        box_from_bounds("headboard", (-W / 2, yh, 0), (W / 2, L / 2, headboard_height), "headboard"),
        box_from_bounds("frame", (-W / 2, -L / 2, leg_height), (W / 2, yh, zf), "frame"),
        box_from_bounds("mattress", (-mw / 2, -L / 2 + rail, zf), (mw / 2, yh - rail, top_height), "mattress"),
    ]
    for i, sx in enumerate((-1, 1)):
        cx = sx * (W / 2 - 0.03)
        parts.append(box_from_bounds(f"leg_{i}", (cx - 0.03, -L / 2, 0), (cx + 0.03, -L / 2 + 0.06, leg_height), "leg"))
    return parts, {"width": W, "depth": L, "height": headboard_height}


# ── storage ─────────────────────────────────────────────────────────────

def bookshelf(width: float, depth: float, height: float, board: float = 0.018,
              shelves: int = 4, plinth: float = 0.06, back: bool = True) -> Tuple[List[Mesh], dict]:
    _need(shelves >= 0, "shelves >= 0")
    b = board
    xi0, xi1 = -width / 2 + b, width / 2 - b
    yf, yb = -depth / 2, depth / 2
    bt = 0.006 if back else 0.0
    parts = [
        box_from_bounds("side_l", (-width / 2, yf, 0), (xi0, yb, height), "carcass"),
        box_from_bounds("side_r", (xi1, yf, 0), (width / 2, yb, height), "carcass"),
        box_from_bounds("top", (xi0, yf, height - b), (xi1, yb, height), "carcass"),
        box_from_bounds("bottom", (xi0, yf, plinth), (xi1, yb - bt, plinth + b), "shelf"),
    ]
    if plinth > 0:
        parts.append(box_from_bounds("plinth", (xi0, yf + 0.01, 0), (xi1, yf + 0.01 + b, plinth), "carcass"))
    if back:
        parts.append(box_from_bounds("back", (xi0, yb - bt, plinth), (xi1, yb, height - b), "back"))
    z_lo, z_hi = plinth + b, height - b
    gap = (z_hi - z_lo - shelves * b) / (shelves + 1)
    _need(gap > 0.05, "too many shelves for this height")
    for i in range(shelves):
        z = z_lo + gap * (i + 1) + b * i
        parts.append(box_from_bounds(f"shelf_{i}", (xi0, yf + 0.005, z), (xi1, yb - bt, z + b), "shelf"))
    return parts, {"shelf_spacing": gap, "span": xi1 - xi0}


def cabinet(width: float, depth: float, height: float, plinth: float = 0.10, doors: int = 2,
            board: float = 0.018, top_thickness: float = 0.03, handle: bool = True) -> List[Mesh]:
    _need(doors >= 1, "doors >= 1")
    hp = 0.025 if handle else 0.0               # handle projection in front of doors
    yf = -depth / 2 + hp                         # door front plane
    yd = yf + board                              # door back = carcass front
    zt = height - top_thickness
    _need(zt - plinth > 0.15, "cabinet too short for its plinth + top")
    parts = [
        box_from_bounds("top", (-width / 2, yf, zt), (width / 2, depth / 2, height), "top"),
        box_from_bounds("carcass", (-width / 2, yd, plinth), (width / 2, depth / 2, zt), "carcass"),
    ]
    if plinth > 0:
        parts.append(box_from_bounds("plinth", (-width / 2 + 0.01, yd + 0.075, 0),
                                     (width / 2 - 0.01, depth / 2, plinth), "plinth"))
    dw = width / doors
    g = 0.003
    for i in range(doors):
        x0, x1 = -width / 2 + i * dw + g, -width / 2 + (i + 1) * dw - g
        parts.append(box_from_bounds(f"door_{i}", (x0, yf, plinth + g), (x1, yd, zt - g), "door"))
        if handle:
            hx = x1 - 0.04 if i % 2 == 0 else x0 + 0.04   # handles toward the meeting stiles
            if doors == 1:
                hx = x1 - 0.04
            hz = (zt - 0.08) if height < 1.2 else plinth + (zt - plinth) * 0.5
            parts.append(box_from_bounds(f"handle_{i}", (hx - 0.006, -depth / 2, hz - 0.06),
                                         (hx + 0.006, yf, hz + 0.06), "handle"))
    return parts


# ── architecture ────────────────────────────────────────────────────────

def room(width: float, depth: float, height: float = 2.5, wall: float = 0.12,
         floor_thickness: float = 0.05, openings: List[dict] | None = None,
         ceiling: bool = True) -> List[Mesh]:
    """Floor + four walls.  Interior is exactly ``width x depth``; walls sit
    OUTSIDE it, so the layout coordinate system (0..width, 0..depth) is the
    usable floor.  Unlike furniture, the room origin is the interior's
    south-west corner at floor level.

    openings: [{"wall": "south|north|east|west", "center": m-along-wall,
                "width": m, "bottom": m, "top": m}]  (doors: bottom 0)
    """
    openings = openings or []
    parts = [box_from_bounds("floor", (-wall, -wall, -floor_thickness), (width + wall, depth + wall, 0), "floor")]
    # Each wall: (axis-length, mapper from (along0, along1, z0, z1) -> bounds)
    walls = {
        "south": (width, lambda a0, a1, z0, z1: ((a0, -wall, z0), (a1, 0, z1))),
        "north": (width, lambda a0, a1, z0, z1: ((a0, depth, z0), (a1, depth + wall, z1))),
        "west": (depth, lambda a0, a1, z0, z1: ((-wall, a0, z0), (0, a1, z1))),
        "east": (depth, lambda a0, a1, z0, z1: ((width, a0, z0), (width + wall, a1, z1))),
    }
    for wname, (length, mk) in walls.items():
        ops = sorted((o for o in openings if o["wall"] == wname), key=lambda o: o["center"])
        cursor = -wall if wname in ("south", "north") else 0.0
        end = length + wall if wname in ("south", "north") else length
        k = 0
        for o in ops:
            a0, a1 = o["center"] - o["width"] / 2, o["center"] + o["width"] / 2
            _need(0 <= a0 and a1 <= length, f"opening on {wname} wall outside the wall")
            z0, z1 = o.get("bottom", 0.0), o.get("top", 2.03)
            _need(z1 <= height, "opening taller than the wall")
            if a0 > cursor:
                lo, hi = mk(cursor, a0, 0, height); parts.append(box_from_bounds(f"wall_{wname}_{k}", lo, hi, "wall")); k += 1
            if z0 > 0:
                lo, hi = mk(a0, a1, 0, z0); parts.append(box_from_bounds(f"wall_{wname}_{k}", lo, hi, "wall")); k += 1
            if z1 < height:
                lo, hi = mk(a0, a1, z1, height); parts.append(box_from_bounds(f"wall_{wname}_{k}", lo, hi, "wall")); k += 1
            cursor = a1
        if cursor < end:
            lo, hi = mk(cursor, end, 0, height); parts.append(box_from_bounds(f"wall_{wname}_{k}", lo, hi, "wall"))
    if ceiling:   # interiors are lit through openings, not by an open sky
        parts.append(box_from_bounds("ceiling", (-wall, -wall, height),
                                     (width + wall, depth + wall, height + floor_thickness), "ceiling"))
    return parts


# ── registry ────────────────────────────────────────────────────────────

def _tbl(p: dict) -> Tuple[List[Mesh], dict]:
    keys = ("width", "depth", "height", "top_thickness", "leg_size", "leg_inset", "leg_style",
            "apron_height", "round_top")
    return table(**{k: p[k] for k in keys if k in p}), {}


def _chr(p: dict) -> Tuple[List[Mesh], dict]:
    keys = ("seat_height", "seat_width", "seat_depth", "height", "seat_thickness", "leg_size",
            "back_style", "slats")
    return chair(**{k: p[k] for k in keys if k in p}), {}


def _stl(p: dict) -> Tuple[List[Mesh], dict]:
    p = dict(p); p.setdefault("seat_depth", p["seat_width"])
    p["seat_depth"] = p["seat_width"]
    keys = ("seat_height", "seat_width", "seat_depth", "seat_thickness", "leg_radius")
    return stool(**{k: p[k] for k in keys if k in p}), {}


def _sofa(p: dict) -> Tuple[List[Mesh], dict]:
    keys = ("width", "depth", "seat_height", "height", "arm_height", "arm_width", "seats",
            "leg_height", "back_thickness", "cushion_thickness")
    return sofa(**{k: p[k] for k in keys if k in p}), {}


def _bed(p: dict) -> Tuple[List[Mesh], dict]:
    keys = ("mattress", "top_height", "mattress_thickness", "headboard_height", "rail",
            "headboard_thickness", "leg_height")
    return bed(**{k: p[k] for k in keys if k in p})


def _shelf(p: dict) -> Tuple[List[Mesh], dict]:
    keys = ("width", "depth", "height", "board", "shelves", "plinth", "back")
    return bookshelf(**{k: p[k] for k in keys if k in p})


def _cab(p: dict) -> Tuple[List[Mesh], dict]:
    keys = ("width", "depth", "height", "plinth", "doors", "board", "top_thickness", "handle")
    return cabinet(**{k: p[k] for k in keys if k in p}), {}


# asset type -> (builder, standards category, extra defaults)
GENERATORS: Dict[str, Tuple[Callable[[dict], Tuple[List[Mesh], dict]], str, dict]] = {
    "dining_table": (_tbl, "dining_table", {"width": 1.6}),
    "desk":         (_tbl, "desk", {"apron_height": 0.06, "leg_size": 0.04}),
    "coffee_table": (_tbl, "coffee_table", {"apron_height": 0.05, "leg_size": 0.045}),
    "side_table":   (_tbl, "side_table", {"apron_height": 0.05, "leg_size": 0.035, "leg_inset": 0.02}),
    "dining_chair": (_chr, "dining_chair", {}),
    "stool":        (_stl, "stool", {}),
    "sofa":         (_sofa, "sofa", {}),
    "bed":          (_bed, "bed", {}),
    "bookshelf":    (_shelf, "bookshelf", {}),
    "cabinet":      (_cab, "cabinet", {}),
    "wardrobe":     (_cab, "wardrobe", {"top_thickness": 0.018}),
    "media_console": (_cab, "media_console", {"doors": 3, "top_thickness": 0.02}),
    "nightstand":   (_cab, "nightstand", {"doors": 1, "plinth": 0.06, "top_thickness": 0.02}),
}


def build(asset_type: str, params: dict | None = None, name: str | None = None,
          strict: bool = False) -> Tuple[Asset, List[Issue]]:
    """Build an asset: defaults <- typical standards <- extra defaults <- params."""
    if asset_type not in GENERATORS:
        raise KeyError(f"unknown asset {asset_type!r}; known: {', '.join(sorted(GENERATORS))}")
    fn, cat, extra = GENERATORS[asset_type]
    merged = standards.typical(cat)
    merged.update(extra)
    merged.update(params or {})
    parts, derived = fn(merged)
    merged.update(derived)
    issues = standards.check_params(cat, merged, strict=strict)
    if asset_type == "bookshelf" and merged.get("span", 0) > 0.80 and merged.get("board", 1) < 0.025:
        issues.append(Issue("warn", "shelf_sag",
                            f"shelf span {merged['span']:.2f} m with {merged['board']*1000:.0f} mm board "
                            "will visibly sag; add a divider or use >= 25 mm board."))
    return Asset(name or asset_type, cat, parts, merged), issues
