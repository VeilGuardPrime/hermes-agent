# Professional Standards Cheat Sheet

What a senior 3D artist checks before handing a file over, grouped by
deliverable. Numbers are industry-typical; a studio's own spec wins.

## Universal rules

- **Real-world scale, transforms applied.** Object scale = 1.0, rotation = 0
  at export. A chair is 0.88 m tall in the file, not "88" or "1.0".
- **Origin placement:** props → bottom centre (sits on floor when placed at
  z = 0); doors → hinge edge; characters → between the feet.
- **Normals outward, no holes in solids, no zero-area faces, no loose verts.**
  `audit` checks all of these.
- **Naming:** `SM_` static mesh, `SK_` skeletal mesh, `M_` material,
  `T_<asset>_<map>` textures (`_BC` base colour, `_N` normal, `_ORM`
  occlusion-roughness-metallic), `_LOD0.._LOD3` levels, `UCX_` collision.
- **Topology:** quads for anything that deforms or will be subdivided; tris
  are fine on static game props; n-gons only on flat, non-deforming faces.
- **Edges:** nothing in reality is razor sharp. Bevel (archviz) or bake a
  bevel into the normal map (games).

## Game assets

| Class | LOD0 tris (typical) | Texel density |
|-------|---------------------|---------------|
| Small clutter (cup, book) | 100–800 | 512 px/m |
| Furniture / env prop | 800–5 000 | 512 px/m |
| Hero prop / weapon | 5 000–30 000 | 1024 px/m (1st person 2048) |
| Character (3rd person) | 30 000–80 000 | 1024 px/m |
| Mobile prop | ≤ 1 500 | 256 px/m |

- LODs at ~50 % / 25 % / 10 % of LOD0 (`cg.make_lods`).
- One material per prop where possible; trim sheets / atlases for kits.
- **Bevel + Weighted Normals** (game_prop target) gives smooth highlights
  for a handful of extra tris.
- Collision: simple convex hulls (`UCX_` boxes), never the render mesh.

### Engine export settings

| Engine | Format | Settings |
|--------|--------|----------|
| Godot 4 | GLB | default; Y-up handled by glTF |
| Unity | FBX | Apply Scalings: *FBX All*, Forward −Z, Up Y, "Apply Transform" on; or GLB via glTFast |
| Unreal 5 | FBX | Unit scale applied (cm), smoothing *Face*, import "Convert Scene Unit" |
| Web / three.js | GLB | keep < 5 MB, Draco/meshopt compress at the end |

## Archviz / rendering

- **Camera height 1.2–1.6 m, camera LEVEL** (no pitch). Use lens shift for
  framing → vertical lines stay vertical (two-point perspective). Tilting
  the camera is the most common amateur tell.
- Lens: 24–35 mm interiors, 50–85 mm product shots; avoid < 20 mm.
- Light: sun + sky through real openings; add a soft area fill near the
  ceiling (~10–20 W/m² floor area in Cycles). Interiors need a ceiling.
- Colour management: AgX (Blender 4.x) or Filmic; never "Standard" for
  photoreal.
- Materials: dielectric albedo sRGB 30–240, metals metallic = 1 with bright
  base colour (`python -m cgkit materials` flags violations).
- Textures on world-scale UVs (cube projection, 1 UV unit = 1 m) so a 1 m
  wood texture tiles correctly on every object.
- Bevel 2–3 mm, 3 segments, harden normals.

## 3D printing

| Process | Min wall | Min detail | Typical build volume |
|---------|----------|------------|----------------------|
| FDM 0.4 mm nozzle | 0.8 mm (2 perimeters) | 0.4 mm | 220 × 220 × 250 mm |
| Resin MSLA | 0.4 mm (supported 0.3) | 0.1 mm | 210 × 120 × 250 mm |

- One watertight, manifold, outward-wound solid (print targets union parts).
- Overhangs > 45° need supports; bridges > ~10 mm sag on FDM.
- Holes / pegs: +0.2–0.3 mm clearance for fit on FDM.
- Hollow large resin parts (2 mm wall) and add ≥ 2 drain holes.
- Miniature scales: 1:56 ≈ 28 mm heroic (0.018), 1:35 (0.0286), 1:24 (0.0417),
  1:12 dollhouse (0.0833). Furniture at 1:12 prints well on FDM; at 1:56
  use resin.
- STL carries no units — slicers assume mm (the writers convert).

## Interior layout rules (checked by `cgkit scene`)

- Primary walkway 0.9–1.2 m, secondary 0.6–0.75 m.
- Sofa to coffee table 0.35–0.45 m; coffee table ≈ sofa seat height.
- 0.9 m behind dining chairs; table top − seat = 0.27–0.32 m.
- Beds: 0.6 m each side (0.45 m min), nightstand top ≈ mattress top ± 5 cm.
- TV distance ≈ 1.2–1.6 × diagonal; screen centre ~1.0–1.1 m from floor.
- Door swing zone (door width square) stays clear.
- Kitchen work aisle 1.0–1.2 m; worktop 0.86–0.92 m.
