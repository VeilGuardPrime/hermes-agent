# Organic Modelling & Sculpting

Characters, creatures, rocks, trees, terrain bits — anything a box-based
generator can't express. The honest rule: **an agent cannot paint
convincing sculpt strokes blind.** Brush sculpting through `bpy.ops.sculpt`
is driven by screen-space strokes and is fragile and non-repeatable. The
professional-grade path is: *generate or block out the form → clean it to
spec → shape it with deterministic recipes → measure and render.*

## 1. Get a raw form (pick one)

| Source | When | Notes |
|--------|------|-------|
| Image/text → 3D model (Hunyuan3D-2, TRELLIS, Hyper3D Rodin, Meshy, Tripo) | characters, creatures, stylised props | Output is dense, triangulated, arbitrary scale & orientation — always run `organic` after |
| `blender-mcp` asset services (Hyper3D / Hunyuan3D / PolyHaven / Sketchfab) | user's live Blender has them enabled | opt in via `hermes mcp configure blender` |
| Primitive block-out + recipe ops | rocks, boulders, pebbles, stylised blobs | fully deterministic (seeded) |
| Metaball / skin-modifier block-out | creature bases, tentacles, limbs | skin modifier on an edge skeleton → quad base mesh |
| Photogrammetry / scan | real objects | huge meshes; decimate to budget, bake detail |

Generate from a **clean reference image**: neutral pose (A-pose for
characters), plain background, the whole subject in frame, orthographic-ish
front view. Bad reference → bad mesh; no cleanup recovers it.

## 2. The cleanup pipeline (`cg_blender.py organic`)

1. **Normalise** — apply transforms, scale to real height (`--height`),
   origin at bottom centre on the floor.
2. **Clean** — weld duplicate verts, delete loose geometry, recalc normals.
3. **Recipe ops** (`--ops ops.json`) — deterministic shaping, below.
4. **Voxel remesh** — even, watertight topology (default ≈ 256 voxels across
   the longest side; smaller `--voxel` keeps more detail).
5. **Re-normalise** — deformation moved the bounds; measure again.
6. **Bake** high → low tangent normals (game targets) so detail survives
   decimation.
7. **Decimate** to the target budget, **UV** (smart project), **export**,
   **audit**, **render** the 4-view sheet.

## 3. Sculpt recipes (`apply_ops`)

Same list + same input ⇒ identical result. Store the recipe next to the
asset; edits are diffs to a JSON file, reviewable like code.

| op | params | use |
|----|--------|-----|
| `remesh` | `voxel` | uniform topology before deforming |
| `noise` | `strength`, `scale`, `seed`, `detail` | rock/bark/terrain variation; stack large + small |
| `smooth` | `iterations`, `factor` | relax lumps, soften AI artefacts |
| `inflate` | `amount` (m, neg shrinks) | thicken/thin uniformly |
| `taper` / `twist` / `bend` | `factor` or `angle`, `axis` | silhouettes: tree trunks, horns, tusks |
| `spherify` | `factor` | rounder pebbles, cartoon forms |
| `mirror` | `axis` | enforce symmetry (characters: X) — removes AI asymmetry |
| `subdivide` | `levels` | smooth a low block-out |
| `solidify` | `thickness` | give an open shell real wall thickness (printing) |
| `decimate` | `tris` | hit a budget mid-recipe |

Recipes that work:
- **Boulder:** remesh → noise(0.08, 0.35) → noise(0.02, 0.08, detail 4) →
  taper(0.25) → smooth(3). Vary only `seed` for a matched set.
- **Pebble set:** spherify(0.6) → noise(0.01, 0.2) → smooth(5), heights 3–8 cm.
- **Horn / tusk:** cylinder block-out → taper(0.9) → bend(60°) → twist(30°).
- **Symmetric AI character:** mirror(X) → smooth(2, 0.3) → remesh.

## 4. Proportion canon (check against the 4-view sheet)

| Style | Heads tall | Notes |
|-------|-----------|-------|
| Realistic adult | 7.5 | crotch at mid-height, elbows at waist |
| Heroic / game hero | 8–8.5 | longer legs, broader shoulders (≈ 2.5–3 head widths) |
| Fashion | 9 | |
| Stylised / anime | 6–7 | larger head and eyes |
| Chibi | 2–4 | head ≈ body |

Eye line sits at half the head height. Arm span ≈ height. Hand ≈ face
length. Use `cg.render_views` front/right ortho to compare against a
reference image overlay.

## 5. Topology targets

- Animated characters need **quad, edge-loop-driven** retopology around eyes,
  mouth, shoulders, elbows, knees. Voxel remesh + decimate is fine for static
  props, statues, prints and blockouts — **not** for deforming characters.
  For those, use Blender's QuadriFlow (`bpy.ops.object.quadriflow_remesh`,
  target faces ≈ budget/2) as a starting point, then hand off to a human or a
  dedicated retopo tool, and say so.
- Keep 5–10 % of the budget for the face on characters.
- Bake at 2× the final texture size, downsample after, for cleaner normals.

## 6. Verification for organic work

- Height matches the brief (`dimensions_m.height`), feet/base on z = 0.
- Watertight if it will be printed or booleaned.
- Triangle count ≤ target; normal map baked when detail was decimated.
- 4-view sheet viewed: symmetry, silhouette, proportions vs canon.
