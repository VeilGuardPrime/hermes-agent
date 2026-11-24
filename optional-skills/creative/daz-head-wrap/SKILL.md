---
name: daz-head-wrap
description: Wrap FaceBuilder heads onto Genesis 9 as Daz morphs.
version: 1.0.0
author: Matt Bray + Hermes Agent
license: GPL-3.0-or-later
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [blender, daz, genesis-9, facebuilder, morph, wrap, retopology, character]
    category: creative
    related_skills: [cg-studio, blender-mcp]
---

# Daz Head Wrap Skill

A Blender add-on (`g9_head_wrap`) that transfers KeenTools FaceBuilder heads
— face, ears and back of skull — onto the Daz Genesis 9 base mesh and writes
an OBJ that Morph Loader Pro accepts. Wrapping is solved **once** per
FaceBuilder topology setting (calibration); after that each head is one click.
It transfers shape only: skin/materials stay in Daz.

## When to Use

- A FaceBuilder head should become a Genesis 9 character / head morph
- Re-doing the same wrap for many heads (VN casts, variants)
- Checking a head morph before Daz: body untouched, seam clean, vertex order

## Prerequisites

- Blender 4.2+ with numpy (bundled). KeenTools FaceBuilder for the heads.
- Genesis 9 exported from Daz as OBJ: base resolution, all morphs zeroed,
  default pose, "Daz Studio" preset (1 unit = 1 cm). Keep that file — export
  reuses it.
- Install: `python scripts/build_addon_zip.py OUT/`, then Blender >
  Preferences > Get Extensions > Install from Disk > the zip.

## How to Run

Sidebar (N) > **G9 Wrap**, top to bottom:

| Step | Once or per head | Action |
|------|------------------|--------|
| 1 | once | **Import G9 Base OBJ** (custom importer, vertex order exact) |
| 2 | once | Pick **FB neutral** (an unpinned FaceBuilder head, same topology setting). For each landmark: Edit Mode, select one vertex, **Set on FB** / **Set on G9** (auto-advances). **Auto Head Mask** |
| 3 | once | **Calibrate** → `.npz` file; eye icon shows the fit |
| 4 | per head | Pick **FB head** → **Transfer Head to G9** (shape key) → **Export Morph OBJ** |

Daz: select Genesis 9 > Edit > Figure > Morph Loader Pro > load the OBJ
(Reverse Deformations off for a zero-pose export) > Accept. Then Edit >
Figure > Rigging > **Adjust Rigging to Shape** (ERC freeze) so eye/jaw bones
follow the new head, and save the morph asset.

## Quick Reference

| Landmark | Where (character's own L/R) |
|----------|-----------------------------|
| nose_tip, chin | tip of nose, bottom-centre of chin |
| eye_outer/inner L/R | eye corners (lid meeting points) |
| mouth L/R | lip corners |
| ear L/R | tragus (front nub of the ear) |
| head_top, head_back | crown, furthest point at the back |

| Option | Default | Effect |
|--------|---------|--------|
| Keep FaceBuilder head size | off | off: size normalised to calibration; on: FB scale kept |
| Smooth | 1 | relax passes on the displacement only (G9 detail kept) |
| Morph strength | 1.0 | blend toward base; >1 exaggerates |
| `G9Wrap_Head` vertex group | auto | 1 = transferred, 0 = untouched; weight-paint to tune the neck fade |

## Procedure

1. Calibrate with an **unpinned** FaceBuilder head — closest to G9's own
   proportions, so the fit is easy and correspondence clean.
2. After **Calibrate**, open the fit (eye icon): the wire should hug G9's
   face, ears and skull. Coverage should read ≥ 80 % pinned.
3. Transfer each head. Read the panel: `body moved 0`, `seam` near 0 %.
4. Inspect the shape key in Blender (front/side/top) before exporting.
5. Recalibrate only if you change FaceBuilder's topology setting or the G9 base.

## Pitfalls

- **Same topology setting** for neutral and heads; vertex count is checked.
- Landmarks are a guide that fades during the fit — nearest vertex is fine,
  but L/R must be the **character's** left/right (screen right in Front view).
- Don't apply FaceBuilder modifiers or join the head with other meshes.
- Export G9 at **base resolution, zero morphs**; HD/SubD or a morphed base
  breaks the vertex match. Never re-export the G9 OBJ from Blender.
- Unpinned regions (mouth bag, socket interiors) follow smoothly; if eyes
  intersect lids in Daz, check ERC freeze ran before judging the morph.
- FaceBuilder's back of skull is template-driven unless you pinned it from
  side/back photos — the transfer is only as good as the FB head.

## Verification

- Panel: pinned ≥ 80 %, `body moved 0`, seam ≲ 0.1 %.
- Morph OBJ: same line count as the source; only head `v` lines differ.
- Daz Morph Loader Pro reports no vertex-count error; morph dial 0→1 changes
  only the head and neck blend.
- Tests: `scripts/run_tests.sh tests/skills/test_daz_head_wrap_skill.py -q`
