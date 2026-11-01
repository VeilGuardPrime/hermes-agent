"""Output targets — what "done" means depends on where the model is going.

A game prop, an archviz hero piece and a 3D print of the same chair are three
different deliverables.  Each profile states the budget and the hard rules a
professional would check before handing the file over.

Numbers are industry-typical defaults, not engine limits; override per spec.
"""
from __future__ import annotations

from typing import Dict

TARGETS: Dict[str, dict] = {
    "game_mobile": {
        "description": "Mobile / VR game prop.",
        "max_tris": 1500, "max_materials": 1, "require_manifold": False,
        "texel_density_px_per_m": 256, "bevel": None, "formats": ["glb"],
        "notes": ["Bake bevels into the normal map instead of modelling them."],
    },
    "game_prop": {
        "description": "PC/console environment prop (furniture, clutter).",
        "max_tris": 5000, "max_materials": 2, "require_manifold": False,
        "texel_density_px_per_m": 512, "bevel": {"width": 0.004, "segments": 1},
        "formats": ["glb", "fbx"],
        "notes": ["1-segment bevel + Weighted Normal modifier = cheap smooth highlights.",
                  "Generate LODs at ~50% / 25% / 10% of LOD0 triangle count.",
                  "Unreal works in cm: export FBX with scale 1.0 and 'Apply Unit'."],
    },
    "game_hero": {
        "description": "Hero asset / character-adjacent prop.",
        "max_tris": 30000, "max_materials": 4, "require_manifold": False,
        "texel_density_px_per_m": 1024, "bevel": {"width": 0.003, "segments": 2},
        "formats": ["glb", "fbx"], "notes": [],
    },
    "archviz": {
        "description": "Still / animation rendering (Cycles, high detail).",
        "max_tris": 500000, "max_materials": 8, "require_manifold": False,
        "texel_density_px_per_m": 2048, "bevel": {"width": 0.002, "segments": 3},
        "formats": ["blend", "glb"],
        "notes": ["Real edges are never perfectly sharp — always bevel.",
                  "Use real-world scale; Cycles light falloff depends on it."],
    },
    "print_fdm": {
        "description": "FDM (filament) 3D print.",
        "max_tris": 1000000, "max_materials": 1, "require_manifold": True,
        "min_wall_mm": 0.8, "build_volume_m": (0.22, 0.22, 0.25), "default_scale": 0.05,
        "bevel": None, "formats": ["stl", "3mf"],
        "notes": ["0.8 mm = two perimeters on a 0.4 mm nozzle.",
                  "Overhangs past 45 degrees need supports; flat tops print best facing up.",
                  "Union all shells into one watertight solid before slicing."],
    },
    "print_resin": {
        "description": "Resin (MSLA) 3D print, miniatures.",
        "max_tris": 2000000, "max_materials": 1, "require_manifold": True,
        "min_wall_mm": 0.4, "build_volume_m": (0.21, 0.12, 0.25), "default_scale": 0.035,
        "bevel": None, "formats": ["stl"],
        "notes": ["Hollow large parts (2 mm wall) and add >= 2 drain holes.",
                  "28 mm heroic scale ~= 1:56 (scale 0.018); 1:35 ~= 0.0286."],
    },
    "sculpt_base": {
        "description": "Base mesh for sculpting / remeshing.",
        "max_tris": 2000000, "max_materials": 1, "require_manifold": True,
        "bevel": None, "formats": ["blend", "obj"],
        "notes": ["Even quad density matters more than count; voxel-remesh first."],
    },
}


def get(name: str) -> dict:
    if name not in TARGETS:
        raise KeyError(f"unknown target {name!r}; known: {', '.join(TARGETS)}")
    return TARGETS[name]


def describe() -> str:
    lines = []
    for name, t in TARGETS.items():
        lines.append(f"{name}: {t['description']}")
        lines.append(f"  max_tris={t['max_tris']:,}  max_materials={t['max_materials']}  "
                     f"manifold={'required' if t['require_manifold'] else 'optional'}  "
                     f"formats={','.join(t['formats'])}")
        if "min_wall_mm" in t:
            bv = "x".join(f"{v*1000:.0f}" for v in t["build_volume_m"])
            lines.append(f"  min_wall={t['min_wall_mm']} mm  build_volume={bv} mm  "
                         f"default_scale={t['default_scale']}")
        for n in t.get("notes", []):
            lines.append(f"  - {n}")
    return "\n".join(lines) + "\n"
