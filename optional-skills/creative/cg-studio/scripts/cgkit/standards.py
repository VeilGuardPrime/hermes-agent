"""Real-world dimension standards — the "career expert" memory for sizes.

Why this exists: language models guess furniture sizes and guess them
inconsistently (a 70 cm chair seat, a 1.2 m-deep bookshelf).  Every number
here is a published convention (Neufert, ANSI/BIFMA, IRC building code,
common retail ranges), stored as (min, typical, max) in METERS.

Parameter names match the generator parameters in ``furniture.py`` so a
spec can be validated before anything is built.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Tuple

Range = Tuple[float, float, float]  # (min, typical, max), meters


@dataclass
class Issue:
    severity: str        # "error" | "warn" | "info"
    code: str            # stable machine id, e.g. "dim_out_of_range"
    message: str

    def as_dict(self) -> dict:
        return {"severity": self.severity, "code": self.code, "message": self.message}


STANDARDS: Dict[str, dict] = {
    "dining_table": {
        "description": "Dining table; allow ~0.6 m of edge per seated person.",
        "dims": {"height": (0.72, 0.75, 0.77), "depth": (0.75, 0.90, 1.10),
                 "width": (0.80, 1.60, 3.00), "top_thickness": (0.018, 0.035, 0.06)},
        "clearance_front": 0.90, "clearance_sides": 0.90,
        "notes": ["Seat-to-tabletop gap 0.27-0.32 m.",
                  "Knee clearance under apron >= 0.62 m.",
                  "0.9 m behind chairs lets people pass a seated diner."],
    },
    "desk": {
        "description": "Work desk (sitting).",
        "dims": {"height": (0.71, 0.74, 0.76), "depth": (0.60, 0.70, 0.80),
                 "width": (1.00, 1.40, 2.00), "top_thickness": (0.018, 0.03, 0.05)},
        "clearance_front": 0.90, "clearance_sides": 0.0,
        "notes": ["Standing desk height 0.95-1.25 m.",
                  "Monitor top at or slightly below seated eye height (~1.2 m)."],
    },
    "coffee_table": {
        "description": "Coffee table; height near sofa seat height.",
        "dims": {"height": (0.38, 0.42, 0.48), "depth": (0.45, 0.60, 0.80),
                 "width": (0.80, 1.10, 1.50), "top_thickness": (0.018, 0.03, 0.06)},
        "clearance_front": 0.0, "clearance_sides": 0.0,
        "notes": ["Keep 0.35-0.45 m between sofa front and coffee table.",
                  "Length ~2/3 of the sofa width looks balanced."],
    },
    "side_table": {
        "description": "Side / end table beside a sofa or bed.",
        "dims": {"height": (0.45, 0.55, 0.66), "depth": (0.35, 0.45, 0.60),
                 "width": (0.35, 0.45, 0.60), "top_thickness": (0.015, 0.025, 0.04)},
        "clearance_front": 0.0, "clearance_sides": 0.0,
        "notes": ["Top within 5 cm of the adjacent sofa arm or mattress top."],
    },
    "dining_chair": {
        "description": "Dining / side chair.",
        "dims": {"seat_height": (0.43, 0.46, 0.48), "seat_width": (0.40, 0.45, 0.52),
                 "seat_depth": (0.40, 0.44, 0.50), "height": (0.78, 0.88, 1.05)},
        "clearance_front": 0.60, "clearance_sides": 0.0,
        "notes": ["Back rake 5-15 degrees reads as comfortable.",
                  "Pair with table height: table - seat = 0.27-0.32 m."],
    },
    "stool": {
        "description": "Counter / bar stool.",
        "dims": {"seat_height": (0.45, 0.65, 0.80), "seat_width": (0.30, 0.38, 0.45),
                 "seat_depth": (0.30, 0.38, 0.45)},
        "clearance_front": 0.45, "clearance_sides": 0.0,
        "notes": ["Counter (0.91 m) -> seat 0.61-0.66 m; bar (1.07 m) -> seat 0.74-0.79 m."],
    },
    "sofa": {
        "description": "Sofa; ~0.55-0.65 m of seat width per sitter.",
        "dims": {"seat_height": (0.38, 0.43, 0.48), "depth": (0.80, 0.92, 1.05),
                 "height": (0.70, 0.85, 0.95), "arm_height": (0.50, 0.60, 0.68),
                 "width": (1.40, 2.10, 3.20), "arm_width": (0.10, 0.18, 0.30)},
        "clearance_front": 0.40, "clearance_sides": 0.0,
        "notes": ["Seat cushion depth 0.53-0.61 m for upright sitting.",
                  "Eye height when seated ~1.0-1.1 m (aim TV centre there)."],
    },
    "bed": {
        "description": "Bed; size comes from the mattress preset.",
        "dims": {"top_height": (0.45, 0.55, 0.66), "mattress_thickness": (0.15, 0.25, 0.35),
                 "headboard_height": (0.90, 1.10, 1.40)},
        "clearance_front": 0.75, "clearance_sides": 0.60,
        "notes": ["0.6 m walking room each side (0.45 m absolute minimum).",
                  "Nightstand top within 5 cm of mattress top."],
    },
    "nightstand": {
        "description": "Bedside table / nightstand.",
        "dims": {"height": (0.50, 0.60, 0.70), "width": (0.40, 0.50, 0.65),
                 "depth": (0.35, 0.40, 0.50)},
        "clearance_front": 0.0, "clearance_sides": 0.0, "notes": [],
    },
    "bookshelf": {
        "description": "Freestanding bookcase.",
        "dims": {"height": (0.80, 1.80, 2.40), "depth": (0.25, 0.30, 0.40),
                 "width": (0.40, 0.80, 1.20), "board": (0.016, 0.018, 0.032),
                 "shelf_spacing": (0.22, 0.32, 0.45)},
        "clearance_front": 0.90, "clearance_sides": 0.0,
        "notes": ["18 mm particle board sags past ~0.80 m unsupported span; 18 mm solid wood ~0.90 m.",
                  "Anchor anything taller than 0.8 m to the wall (tip-over)."],
    },
    "cabinet": {
        "description": "Base / sideboard / kitchen base cabinet.",
        "dims": {"height": (0.70, 0.90, 0.95), "depth": (0.40, 0.60, 0.65),
                 "width": (0.30, 0.80, 2.40), "plinth": (0.0, 0.10, 0.15)},
        "clearance_front": 1.00, "clearance_sides": 0.0,
        "notes": ["Kitchen worktop 0.86-0.92 m; toe kick 0.10 m high, 0.075 m deep.",
                  "Upper cabinets: bottom 0.45-0.50 m above worktop, depth 0.30-0.35 m."],
    },
    "media_console": {
        "description": "TV / media console (low sideboard).",
        "dims": {"height": (0.40, 0.50, 0.65), "depth": (0.35, 0.42, 0.50),
                 "width": (1.00, 1.60, 2.40), "plinth": (0.0, 0.06, 0.12)},
        "clearance_front": 0.60, "clearance_sides": 0.0,
        "notes": ["Console ~20-30 cm wider than the TV.",
                  "TV viewing distance ~1.2-1.6x the screen diagonal; screen centre ~1.0-1.1 m."],
    },
    "wardrobe": {
        "description": "Wardrobe / closet with hanging rail.",
        "dims": {"height": (1.80, 2.10, 2.50), "depth": (0.55, 0.60, 0.66),
                 "width": (0.50, 1.00, 3.00), "plinth": (0.0, 0.08, 0.12)},
        "clearance_front": 0.90, "clearance_sides": 0.0,
        "notes": ["Hanger needs 0.50-0.55 m internal depth.",
                  "Rail at 1.6-1.8 m (single) or 1.0 + 2.0 m (double hang)."],
    },
}

# Building / room conventions (meters). Used by layout + references.
ARCHITECTURE: Dict[str, Range] = {
    "ceiling_height": (2.13, 2.50, 3.00),
    "interior_door_width": (0.76, 0.84, 0.91),
    "door_height": (2.00, 2.03, 2.10),
    "window_sill_height": (0.75, 0.90, 1.10),
    "walkway_primary": (0.90, 1.00, 1.20),
    "walkway_secondary": (0.60, 0.75, 0.90),
    "stair_riser": (0.15, 0.175, 0.197),
    "stair_tread": (0.254, 0.28, 0.32),
    "handrail_height": (0.86, 0.90, 0.97),
    "kitchen_aisle": (1.00, 1.10, 1.20),
}

# Human body reference (meters) — scale checks for scenes and characters.
HUMAN: Dict[str, Range] = {
    "adult_height": (1.55, 1.70, 1.90),
    "eye_height_standing": (1.45, 1.60, 1.75),
    "eye_height_seated": (1.05, 1.15, 1.25),
    "shoulder_width": (0.38, 0.45, 0.52),
    "elbow_height_standing": (0.95, 1.05, 1.15),
}

# Mattress presets: (width, length) meters.
MATTRESSES: Dict[str, Tuple[float, float]] = {
    "us_twin": (0.97, 1.91), "us_full": (1.37, 1.91), "us_queen": (1.52, 2.03),
    "us_king": (1.93, 2.03), "us_cal_king": (1.83, 2.13),
    "eu_single": (0.90, 2.00), "eu_double": (1.40, 2.00),
    "eu_king": (1.60, 2.00), "eu_super_king": (1.80, 2.00),
    "uk_double": (1.35, 1.90), "uk_king": (1.50, 2.00),
}

# Relationships between paired items: (min, max) height difference.
PAIRINGS: Dict[Tuple[str, str], Tuple[float, float, str]] = {
    ("dining_table", "dining_chair"): (0.27, 0.32, "table top minus chair seat"),
    ("desk", "dining_chair"): (0.27, 0.32, "desk top minus chair seat"),
}


def check_params(category: str, params: dict, strict: bool = False) -> List[Issue]:
    """Compare a parameter dict against the category's ranges.

    Out-of-range values are ``warn`` by default because stylised work may
    break the rules on purpose; ``strict=True`` turns them into errors.
    """
    std = STANDARDS.get(category)
    if std is None:
        return [Issue("info", "no_standard", f"No dimension standard for {category!r}.")]
    issues: List[Issue] = []
    sev = "error" if strict else "warn"
    for key, (lo, typ, hi) in std["dims"].items():
        if key not in params:
            continue
        v = params[key]
        if not isinstance(v, (int, float)):
            continue
        if v < lo or v > hi:
            issues.append(Issue(sev, "dim_out_of_range",
                                f"{category}.{key}={v:.3f} m outside {lo:.3f}-{hi:.3f} m "
                                f"(typical {typ:.3f})."))
    return issues


def typical(category: str) -> dict:
    """Typical values for every dimension of a category."""
    return {k: v[1] for k, v in STANDARDS[category]["dims"].items()}


def describe(category: str | None = None) -> str:
    """Human-readable table, in centimeters (what people actually think in)."""
    cats = [category] if category else sorted(STANDARDS)
    lines: List[str] = []
    for c in cats:
        if c not in STANDARDS:
            raise KeyError(f"unknown category {c!r}; known: {', '.join(sorted(STANDARDS))}")
        s = STANDARDS[c]
        lines.append(f"{c}: {s['description']}")
        for k, (lo, typ, hi) in s["dims"].items():
            lines.append(f"  {k:<20} {lo*100:6.1f} - {hi*100:6.1f} cm   (typical {typ*100:.1f})")
        if s.get("clearance_front"):
            lines.append(f"  {'clearance_front':<20} {s['clearance_front']*100:6.1f} cm")
        if s.get("clearance_sides"):
            lines.append(f"  {'clearance_sides':<20} {s['clearance_sides']*100:6.1f} cm")
        for n in s.get("notes", []):
            lines.append(f"  - {n}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
