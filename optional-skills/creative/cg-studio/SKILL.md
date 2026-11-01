---
name: cg-studio
description: Measured 3D props, rooms, sculpts and prints via Blender.
version: 1.0.0
author: Matt Bray + Hermes Agent
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [3d, blender, modeling, furniture, archviz, game-assets, 3d-printing, sculpting, gltf]
    category: creative
    related_skills: [blender-mcp]
---

# CG Studio Skill

Professional 3D asset work — furniture and props, interior scenes, organic
sculpt cleanup, and print-ready solids — built so results are **measured,
repeatable and verified**, not guessed. Geometry comes from parametric
generators driven by real-world dimension standards; every build is audited
(size, topology, budget) and rendered from fixed views before it is called
done. It does not do hand brush-sculpting or rigging/animation.

## When to Use

- "Model a dining chair / table / sofa / bookshelf…" (any size, any style variant)
- "Lay out a living room / bedroom / office" and render it
- Game props with triangle budgets, LODs, GLB/FBX export
- 3D-print a model: watertight solid, minimum wall thickness, scale, STL
- Clean up an AI-generated, scanned, or downloaded mesh: real scale, remesh,
  budget, UVs, normal-map bake; deterministic "sculpt recipe" edits
- Check an existing OBJ/STL/GLB for scale, holes, flipped normals, budget

## Prerequisites

- Python 3.10+ — the `cgkit` package (stdlib only) works with **no Blender**:
  builds, layouts, audits, and writes GLB / OBJ / STL.
- Blender 4.2 LTS+ for finishing (bevels, UVs, union-for-print, FBX/blend,
  renders, organic pipeline). Either:
  - headless: `blender -b --python scripts/cg_blender.py -- <command> …`
  - or the `bpy` wheel (Python 3.11): `pip install bpy==4.2.0` then
    `python scripts/cg_blender.py <command> …`
  - or live in the user's Blender via the `blender-mcp` skill
    (`execute_blender_code`, see Procedure step 6).
- No GPU needed: renders fall back to CPU Cycles when OpenGL/EGL is missing.

## How to Run

All commands run from this skill's `scripts/` directory; each prints a JSON
report and **exits 1 if any error-severity issue exists**.

```
python -m cgkit standards [category]     # real-world dimensions, in cm
python -m cgkit assets | targets | materials
python -m cgkit build  SPEC.json  -o OUT/   # no Blender needed
python -m cgkit scene  SCENE.json -o OUT/
python -m cgkit audit  MODEL.obj|.stl [--target T] [--expect WxDxH] [--print-scale S]

python cg_blender.py build   SPEC.json  OUT/ --render
python cg_blender.py scene   SCENE.json OUT/ --render [--samples 64]
python cg_blender.py organic MODEL OUT/ --height 1.8 --target game_hero [--tris N] [--ops OPS.json]
python cg_blender.py audit   MODEL.glb|.fbx|.obj|.stl|.blend [--target T]
python cg_blender.py render  MODEL OUT/          # 4-view contact sheet
```

Ready-to-edit specs live in `templates/` (`asset_chair.json`,
`scene_living_room.json`, `ops_rock.json`).

## Quick Reference

| Need | Asset types / targets |
|------|-----------------------|
| Furniture | `dining_table desk coffee_table side_table dining_chair stool sofa bed bookshelf cabinet media_console wardrobe nightstand` |
| Targets | `game_mobile game_prop game_hero archviz print_fdm print_resin sculpt_base` |
| Units / axes | meters, Z up, asset origin at floor centre, front = −Y |
| Asset spec | `{asset, name, params, materials:{role:preset}, target, print_scale, expect:{width,depth,height}}` |
| Scene item | `{id, asset, params, position:[x,y], rotation:deg\|"face:<id>", against:"north\|south\|east\|west", clearance}` |
| Scene checks | inside room, collisions, front clearance, door swing, chair/table height pairing, `distance` / `faces` constraints |

| Reference | Load when |
|-----------|-----------|
| `references/pro-standards.md` | budgets, naming, engine export settings, print rules, archviz camera/light |
| `references/organic-sculpting.md` | characters, creatures, rocks, AI mesh generation, sculpt recipes |

## Procedure

1. **Pin the spec before modelling.** Ask (or infer and state) target use,
   style, and key dimensions. Run `python -m cgkit standards <category>`
   and pick values inside the ranges unless the user wants a stylised break.
   Put the intended overall size in `expect` so the audit can catch drift.
2. **Build the asset or scene** with `cgkit build/scene` (no Blender) or
   `cg_blender.py build/scene` (finished). Never hand-write vertex lists for
   something a generator covers — generators are what make a set of chairs
   identical and a rebuilt scene byte-for-byte the same.
3. **Read the report, fix every error, judge every warning.** Errors =
   wrong dimensions, holes, flipped normals, over budget, too thin to print,
   collisions, blocked doors. Warnings = off-standard sizes, tight clearances,
   ergonomic mismatches. Change params / positions, rebuild, re-audit.
4. **Look at it.** Run with `--render`, then inspect the `_sheet.png`
   (front | right / top | perspective, with a 1.75 m blue figure for
   scale) using `vision_analyze`. Check silhouette, proportions, floating
   or intersecting parts. Scenes also produce an eye-level camera render and
   a top-down plan.
5. **Deliver** the files listed in the report (GLB/FBX for engines, STL for
   printing, `.blend` for further work) with the final dimensions, triangle
   count and any remaining warnings stated plainly.
6. **Live Blender (blender-mcp).** Use the same functions through
   `execute_blender_code`:
   ```python
   import sys; sys.path.insert(0, "<skill_dir>/scripts")
   import cg_blender as cg
   rep = cg.build_asset({"asset": "sofa", "params": {"width": 2.2}, "target": "archviz"},
                        out_dir="/abs/out", clear=False)
   ```
   Use `clear=False` in a user's scene. `cg.audit_objects(objs, target=…)` audits
   anything the user modelled by hand.
7. **Organic work** (characters, creatures, rocks, AI/scan output): generate or
   import the raw mesh, then `cg_blender.py organic` — normalise to a real
   height, clean, apply a sculpt recipe (`--ops`), voxel remesh, bake
   high→low normals, decimate to budget, UV, export, audit. See
   `references/organic-sculpting.md` before starting.

## Pitfalls

- **Don't eyeball sizes.** A chair seat is 43–48 cm, not "about half a
  meter"; the standards table exists because guesses drift between calls.
- **Units:** cgkit and Blender are meters; STL numbers are millimetres;
  glTF is Y-up (the writers convert). Unreal works in cm — export FBX with
  unit scale applied, never pre-scale the mesh ×100.
- **Print scale is not optional.** A 1:20 chair has 0.6 mm slats — the audit
  fails it and states the minimum workable scale. Don't silently thicken.
- **Overlapping shells** are fine for games/renders, wrong for printing —
  `print_*` targets union them; check `post_union.shells[0].watertight`.
- **Coplanar overlapping faces z-fight** in renders; offset parts by a few mm
  (the generators already do: seats overhang legs).
- **Deform ops move the bounds** — the organic pipeline re-normalises after
  them; if you apply ops by hand, call `cg.normalize(ob, height)` again.
- In pip `bpy`, delete objects with `cg._remove(...)`, not raw
  `bpy.data.objects.remove` in a loop — stale view-layer state can segfault.
- Procedural materials are flat PBR colours (correct values, no texture
  maps). For textured finals, add image textures on the cube-projected UVs
  (archviz: 1 UV unit = 1 m, so real-scale textures tile correctly).

## Verification

- Report has `"ok": true` and the exit code is 0.
- `dimensions_m` matches the spec (the audit enforces ±0.2 % via `expect`).
- Print targets: one shell, `watertight: true`, every part ≥ `min_wall_mm`,
  `printed_size_mm` inside the build volume.
- The `_sheet.png` / camera render was actually viewed and matches the brief.
- Tests: `scripts/run_tests.sh tests/skills/test_cg_studio_skill.py -q`
