"""Physically-based material presets + a sanity checker.

Values are authored in sRGB (what an artist picks) and converted to linear
for glTF / Blender (what a renderer needs).  Mixing those two up is the #1
reason AI-made materials look washed-out or neon.

PBR rules encoded in ``check_pbr``:
  * Non-metals (dielectrics): sRGB albedo between ~30 (charcoal) and ~240
    (fresh snow).  Pure black or pure white never occurs in nature.
  * Metals: metallic = 1, bright base colour (sRGB >= ~180), it IS the
    reflectance colour.  Metallic values between 0 and 1 are only for
    blending (dust, rust masks) — not for a whole surface.
"""
from __future__ import annotations

from typing import Dict, List, Tuple

from .standards import Issue

RGB = Tuple[float, float, float]


def hex_to_srgb(h: str) -> RGB:
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))  # type: ignore[return-value]


def srgb_to_linear(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def linear_rgb(h: str) -> RGB:
    return tuple(srgb_to_linear(c) for c in hex_to_srgb(h))  # type: ignore[return-value]


# name -> dict(base=sRGB hex, roughness, metallic, [transmission])
PRESETS: Dict[str, dict] = {
    "oak":           {"base": "#a8825a", "roughness": 0.55, "metallic": 0.0},
    "walnut":        {"base": "#5c3d2a", "roughness": 0.50, "metallic": 0.0},
    "pine":          {"base": "#d4b483", "roughness": 0.60, "metallic": 0.0},
    "painted_white": {"base": "#e6e4df", "roughness": 0.45, "metallic": 0.0},
    "painted_black": {"base": "#2a2a2a", "roughness": 0.40, "metallic": 0.0},
    "lacquer_green": {"base": "#3f5e4a", "roughness": 0.25, "metallic": 0.0},
    "linen":         {"base": "#c9bfae", "roughness": 0.85, "metallic": 0.0},
    "velvet_blue":   {"base": "#2f3f66", "roughness": 0.80, "metallic": 0.0},
    "wool_grey":     {"base": "#8c8a86", "roughness": 0.90, "metallic": 0.0},
    "leather_brown": {"base": "#6b3e26", "roughness": 0.45, "metallic": 0.0},
    "marble_white":  {"base": "#e9e6e0", "roughness": 0.15, "metallic": 0.0},
    "concrete":      {"base": "#8a8a86", "roughness": 0.80, "metallic": 0.0},
    "plaster":       {"base": "#ddd9d1", "roughness": 0.90, "metallic": 0.0},
    "floor_oak":     {"base": "#9c7650", "roughness": 0.40, "metallic": 0.0},
    "steel_brushed": {"base": "#c4c5c7", "roughness": 0.35, "metallic": 1.0},
    "chrome":        {"base": "#f2f2f2", "roughness": 0.05, "metallic": 1.0},
    "brass":         {"base": "#e1c16e", "roughness": 0.30, "metallic": 1.0},
    "black_powder":  {"base": "#262626", "roughness": 0.55, "metallic": 0.0},
    "glass":         {"base": "#f5f7f7", "roughness": 0.02, "metallic": 0.0, "transmission": 1.0},
    "rubber":        {"base": "#2b2b2b", "roughness": 0.90, "metallic": 0.0},
    "clay":          {"base": "#b8b2a7", "roughness": 0.70, "metallic": 0.0},
}

# Sensible defaults: category -> role -> preset.
DEFAULT_ROLES: Dict[str, Dict[str, str]] = {
    "dining_table": {"top": "oak", "leg": "oak", "apron": "oak"},
    "desk":         {"top": "oak", "leg": "black_powder", "apron": "black_powder"},
    "coffee_table": {"top": "walnut", "leg": "walnut", "apron": "walnut"},
    "side_table":   {"top": "walnut", "leg": "walnut", "apron": "walnut"},
    "dining_chair": {"seat": "oak", "leg": "oak", "back": "oak"},
    "stool":        {"seat": "walnut", "leg": "black_powder", "rail": "black_powder"},
    "sofa":         {"frame": "linen", "arm": "linen", "cushion": "linen", "leg": "walnut"},
    "bed":          {"frame": "oak", "headboard": "oak", "mattress": "painted_white", "leg": "oak"},
    "bookshelf":    {"carcass": "painted_white", "shelf": "painted_white", "back": "painted_white"},
    "cabinet":      {"carcass": "painted_white", "door": "painted_white", "top": "oak",
                     "handle": "brass", "plinth": "painted_black"},
    "wardrobe":     {"carcass": "painted_white", "door": "painted_white", "top": "painted_white",
                     "handle": "steel_brushed", "plinth": "painted_black"},
    "media_console": {"carcass": "walnut", "door": "walnut", "top": "walnut",
                      "handle": "black_powder", "plinth": "painted_black"},
    "nightstand":   {"carcass": "walnut", "door": "walnut", "top": "walnut",
                     "handle": "brass", "plinth": "walnut"},
    "room":         {"floor": "floor_oak", "wall": "plaster", "ceiling": "plaster"},
}


def resolve(category: str, overrides: Dict[str, str] | None = None) -> Dict[str, str]:
    roles = dict(DEFAULT_ROLES.get(category, {}))
    roles.update(overrides or {})
    for role, preset in roles.items():
        if preset not in PRESETS:
            raise KeyError(f"unknown material preset {preset!r} for role {role!r}; "
                           f"known: {', '.join(sorted(PRESETS))}")
    return roles


def check_pbr(name: str, mat: dict) -> List[Issue]:
    issues: List[Issue] = []
    r, g, b = hex_to_srgb(mat["base"])
    lum = (0.2126 * r + 0.7152 * g + 0.0722 * b) * 255
    metal = mat.get("metallic", 0.0)
    rough = mat.get("roughness", 0.5)
    if 0.0 < metal < 1.0:
        issues.append(Issue("warn", "pbr_partial_metal",
                            f"{name}: metallic={metal} — use 0 or 1 for whole surfaces."))
    if metal >= 0.5 and lum < 150:
        issues.append(Issue("warn", "pbr_dark_metal",
                            f"{name}: metal base colour too dark (sRGB luminance {lum:.0f} < 150)."))
    if metal < 0.5 and not mat.get("transmission") and not (30 <= lum <= 243):
        issues.append(Issue("warn", "pbr_albedo_range",
                            f"{name}: dielectric albedo luminance {lum:.0f} outside 30-243 sRGB."))
    if not 0.0 <= rough <= 1.0:
        issues.append(Issue("error", "pbr_roughness", f"{name}: roughness {rough} not in 0-1."))
    return issues
