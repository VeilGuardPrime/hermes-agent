"""cg_blender — the Blender half of cg-studio.

Turns cgkit's measured geometry into production assets (PBR materials,
bevels, UVs, union-for-print, exports), renders verification views, and
cleans up imported / AI-generated organic meshes.

Two ways to run it — same functions either way:

  Headless:   blender -b --python cg_blender.py -- <command> [args]
              (or plain ``python cg_blender.py`` if the ``bpy`` wheel is installed)
  Live (MCP): execute_blender_code with
                  import sys; sys.path.insert(0, "<skill>/scripts")
                  import cg_blender as cg; cg.build_asset({...}, target="game_prop")

Commands:
  build   spec.json  OUT/ [--render]       one parametric asset
  scene   scene.json OUT/ [--render] [--samples N]
  audit   MODEL [--target T] [--expect WxDxH] [--print-scale S]
  render  MODEL OUT/                       4-view contact sheet of any model
  organic MODEL OUT/ --height M [--tris N] [--target T] [--ops ops.json] [--voxel V]

Every command prints a JSON report; exit code 1 when it contains an error.
"""
from __future__ import annotations

import json
import math
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import bpy  # noqa: E402
from mathutils import Matrix, Vector  # noqa: E402

from cgkit import audit as _audit  # noqa: E402
from cgkit import furniture, layout, materials, targets  # noqa: E402
from cgkit.mesh import Asset, Mesh, box_from_bounds, cylinder  # noqa: E402

BV = bpy.app.version  # (major, minor, patch)


# ── scene basics ────────────────────────────────────────────────────────

def clear_scene() -> None:
    """Remove all objects AND orphan data (meshes/materials) so names stay stable."""
    if bpy.context.view_layer.objects.active and bpy.context.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    _remove(bpy.data.objects)
    for coll in (bpy.data.meshes, bpy.data.materials, bpy.data.cameras, bpy.data.lights,
                 bpy.data.images, bpy.data.textures):
        for d in list(coll):
            if d.users == 0:
                coll.remove(d)
    for c in list(bpy.data.collections):
        bpy.data.collections.remove(c)
    bpy.context.scene.unit_settings.system = "METRIC"
    bpy.context.scene.unit_settings.scale_length = 1.0


def _collection(name: str, parent=None):
    c = bpy.data.collections.get(name) or bpy.data.collections.new(name)
    p = parent or bpy.context.scene.collection
    if c.name not in p.children:
        p.children.link(c)
    return c


def _remove(objs) -> None:
    """Delete objects AND refresh the view layer.  Iterating view-layer
    objects after a raw ``objects.remove`` without this can segfault."""
    for o in list(objs):
        bpy.data.objects.remove(o, do_unlink=True)
    bpy.context.view_layer.update()


def _select_only(objs) -> None:
    bpy.context.view_layer.update()
    if bpy.context.view_layer.objects.active and bpy.context.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    bpy.ops.object.select_all(action="DESELECT")
    for o in objs:
        o.select_set(True)
    if objs:
        bpy.context.view_layer.objects.active = objs[0]


# ── materials ───────────────────────────────────────────────────────────

def get_material(preset: str):
    """Principled BSDF from a cgkit preset (linear colour, version-safe inputs)."""
    name = f"cg_{preset}"
    mat = bpy.data.materials.get(name)
    if mat:
        return mat
    m = materials.PRESETS[preset]
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    col = (*materials.linear_rgb(m["base"]), 1.0)
    bsdf.inputs["Base Color"].default_value = col
    bsdf.inputs["Roughness"].default_value = m["roughness"]
    bsdf.inputs["Metallic"].default_value = m.get("metallic", 0.0)
    if m.get("transmission"):
        key = "Transmission Weight" if "Transmission Weight" in bsdf.inputs else "Transmission"
        bsdf.inputs[key].default_value = m["transmission"]
    mat.diffuse_color = col               # viewport / Workbench colour
    mat.roughness = m["roughness"]
    return mat


# ── mesh conversion ─────────────────────────────────────────────────────

def mesh_to_object(m: Mesh, name: str, collection, material=None):
    me = bpy.data.meshes.new(name)
    me.from_pydata([tuple(v) for v in m.verts], [], [tuple(f) for f in m.faces])
    me.validate(clean_customdata=False)
    me.update()
    ob = bpy.data.objects.new(name, me)
    collection.objects.link(ob)
    if material is not None:
        me.materials.append(material)
    ob["cg_role"] = m.role
    if m.min_thickness is not None:
        ob["cg_min_thickness"] = m.min_thickness
    return ob


def object_to_mesh(ob, world: bool = True) -> Mesh:
    """Evaluated (modifiers applied) geometry -> cgkit Mesh for auditing."""
    dg = bpy.context.evaluated_depsgraph_get()
    ev = ob.evaluated_get(dg)
    me = ev.to_mesh()
    mw = ob.matrix_world if world else Matrix.Identity(4)
    verts = [tuple(mw @ v.co) for v in me.vertices]
    faces = [tuple(p.vertices) for p in me.polygons]
    ev.to_mesh_clear()
    return Mesh(ob.name, verts, faces, ob.get("cg_role", "body"), ob.get("cg_min_thickness"))


def audit_objects(objs, name: str = "selection", target: str | None = None,
                  expect: dict | None = None, print_scale: float | None = None,
                  split: bool = True, grounded: bool = True) -> dict:
    parts = [object_to_mesh(o) for o in objs if o.type == "MESH"]
    if split:
        return _audit.audit_mesh_file_parts(parts, name, target, expect, print_scale, grounded)
    return _audit.audit_asset(Asset(name, "blender", parts), target, expect, print_scale, grounded)


# ── finishing passes ────────────────────────────────────────────────────

def _shade(ob, smooth: bool) -> None:
    for p in ob.data.polygons:
        p.use_smooth = smooth
    if BV < (4, 1, 0) and smooth:
        ob.data.use_auto_smooth = True
        ob.data.auto_smooth_angle = math.radians(30)


def finish(objs, target: str) -> None:
    """Bevel + normals + UVs appropriate to the target."""
    t = targets.get(target)
    bev = t.get("bevel")
    for ob in objs:
        if ob.type != "MESH":
            continue
        thick = ob.get("cg_min_thickness") or 1.0
        if bev:
            mod = ob.modifiers.new("cg_bevel", "BEVEL")
            mod.width = min(bev["width"], thick * 0.25)   # never eat a thin part
            mod.segments = bev["segments"]
            mod.limit_method = "ANGLE"
            mod.angle_limit = math.radians(30)
            mod.harden_normals = True
            _shade(ob, True)
            if target.startswith("game"):
                wn = ob.modifiers.new("cg_weighted_normal", "WEIGHTED_NORMAL")
                wn.keep_sharp = True
        else:
            _shade(ob, False)
    uv_unwrap(objs, "cube" if target == "archviz" else "smart")


def uv_unwrap(objs, method: str = "smart") -> None:
    """``cube`` = world-scale projection (1 UV unit = 1 m) so tiling textures
    keep a consistent texel density across every object — what archviz wants.
    ``smart`` = angle-based islands packed 0..1 — what baked game textures want."""
    meshes = [o for o in objs if o.type == "MESH"]
    if not meshes:
        return
    _select_only(meshes)
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    if method == "cube":
        bpy.ops.uv.cube_project(cube_size=1.0, scale_to_bounds=False)
    else:
        bpy.ops.uv.smart_project(angle_limit=math.radians(66), island_margin=0.02)
    bpy.ops.object.mode_set(mode="OBJECT")


def join(objs, name: str):
    meshes = [o for o in objs if o.type == "MESH"]
    _select_only(meshes)
    bpy.ops.object.join()
    ob = bpy.context.view_layer.objects.active
    ob.name = name
    return ob


def union_solid(objs, name: str, voxel_fallback: float = 0.002):
    """Merge overlapping parts into ONE watertight solid (needed for printing).

    Exact boolean self-union first; if that leaves holes (it can on coplanar
    faces), fall back to voxel remesh, which is always watertight but rounds
    detail smaller than ``voxel_fallback``."""
    ob = join(objs, name)
    mod = ob.modifiers.new("cg_union", "BOOLEAN")
    mod.operation = "UNION"
    mod.solver = "EXACT"
    mod.use_self = True
    mod.operand_type = "COLLECTION"
    mod.collection = bpy.data.collections.get("cg_empty") or bpy.data.collections.new("cg_empty")
    _select_only([ob])
    bpy.ops.object.modifier_apply(modifier=mod.name)
    _select_only([ob])
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.dissolve_degenerate(threshold=1e-6)   # boolean slivers
    bpy.ops.mesh.normals_make_consistent(inside=False)
    bpy.ops.object.mode_set(mode="OBJECT")
    rep = _audit.topology(object_to_mesh(ob))
    if not rep["watertight"]:
        remesh(ob, voxel_fallback)
    return ob


def remesh(ob, voxel: float) -> None:
    mod = ob.modifiers.new("cg_remesh", "REMESH")
    mod.mode = "VOXEL"
    mod.voxel_size = voxel
    mod.use_smooth_shade = False
    _select_only([ob])
    bpy.ops.object.modifier_apply(modifier=mod.name)


def decimate_to(ob, tris: int) -> None:
    cur = sum(len(p.vertices) - 2 for p in ob.data.polygons)
    if cur <= tris:
        return
    mod = ob.modifiers.new("cg_decimate", "DECIMATE")
    mod.ratio = max(0.001, tris / cur)
    mod.use_collapse_triangulate = True
    _select_only([ob])
    bpy.ops.object.modifier_apply(modifier=mod.name)


def make_lods(ob, ratios=(0.5, 0.25, 0.1)):
    """Duplicate + decimate.  Names follow the Unity/Unreal ``_LOD<n>`` convention."""
    out = []
    base = ob.name
    ob.name = f"{base}_LOD0"
    for i, r in enumerate(ratios, 1):
        dup = ob.copy()
        dup.data = ob.data.copy()
        dup.name = f"{base}_LOD{i}"
        for c in ob.users_collection:
            c.objects.link(dup)
        cur = sum(len(p.vertices) - 2 for p in dup.data.polygons)
        decimate_to(dup, max(12, int(cur * r)))
        out.append(dup)
    return out


# ── export ──────────────────────────────────────────────────────────────

def export(objs, path: str | Path, fmt: str, print_scale: float = 1.0) -> str:
    path = str(path)
    _select_only([o for o in objs if o.type in ("MESH", "EMPTY")])
    if fmt == "glb":
        bpy.ops.export_scene.gltf(filepath=path, export_format="GLB", use_selection=True,
                                  export_apply=True)
    elif fmt == "fbx":
        bpy.ops.export_scene.fbx(filepath=path, use_selection=True, apply_unit_scale=True,
                                 apply_scale_options="FBX_SCALE_ALL", object_types={"MESH", "EMPTY"},
                                 mesh_smooth_type="FACE", use_mesh_modifiers=True)
    elif fmt == "obj":
        bpy.ops.wm.obj_export(filepath=path, export_selected_objects=True, apply_modifiers=True)
    elif fmt == "stl":
        # slicers read STL numbers as millimetres
        if hasattr(bpy.ops.wm, "stl_export"):
            bpy.ops.wm.stl_export(filepath=path, export_selected_objects=True,
                                  global_scale=1000.0 * print_scale, apply_modifiers=True)
        else:
            bpy.ops.export_mesh.stl(filepath=path, use_selection=True,
                                    global_scale=1000.0 * print_scale, use_mesh_modifiers=True)
    elif fmt == "blend":
        bpy.ops.wm.save_as_mainfile(filepath=path, copy=True)
    else:
        raise ValueError(f"unsupported export format {fmt!r} (3mf: export stl, convert in the slicer)")
    return path


def import_model(path: str | Path):
    path = str(path)
    ext = Path(path).suffix.lower()
    before = set(bpy.data.objects)
    if ext in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=path)
    elif ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=path)
    elif ext == ".obj":
        bpy.ops.wm.obj_import(filepath=path)
    elif ext == ".stl":
        if hasattr(bpy.ops.wm, "stl_import"):
            bpy.ops.wm.stl_import(filepath=path)
        else:
            bpy.ops.import_mesh.stl(filepath=path)
    elif ext == ".ply":
        bpy.ops.wm.ply_import(filepath=path)
    elif ext == ".blend":
        bpy.ops.wm.open_mainfile(filepath=path)
        return [o for o in bpy.data.objects if o.type == "MESH"]
    else:
        raise ValueError(f"cannot import {ext}")
    return [o for o in bpy.data.objects if o not in before and o.type == "MESH"]


# ── building ────────────────────────────────────────────────────────────

def _asset_to_objects(asset: Asset, roles: dict, collection, parent=None):
    objs = []
    for p in asset.parts:
        ob = mesh_to_object(p, f"{asset.name}.{p.name}", collection, get_material(roles.get(p.role, "clay")))
        if parent is not None:
            ob.parent = parent
        objs.append(ob)
    return objs


def build_asset(spec: dict, out_dir: str | Path | None = None, render: bool = False,
                clear: bool = True) -> dict:
    """spec = {"asset", "name", "params", "materials", "target", "print_scale", "expect"}"""
    if clear:
        clear_scene()
    name = spec.get("name") or spec["asset"]
    target = spec.get("target", "game_prop")
    t = targets.get(target)
    asset, issues = furniture.build(spec["asset"], spec.get("params"), name, spec.get("strict", False))
    roles = materials.resolve(asset.category, spec.get("materials"))
    coll = _collection(name)
    objs = _asset_to_objects(asset, roles, coll)
    print_target = "min_wall_mm" in t
    scale = spec.get("print_scale", t.get("default_scale", 1.0))
    # Pre-finish audit on exact geometry: dimensions, thickness, budget
    exp = spec.get("expect") or {}
    rep = _audit.audit_asset(asset, target, exp or None, scale if print_target else None,
                             materials=[roles.get(p.role, "clay") for p in asset.parts])
    if print_target:
        solid = union_solid(objs, name)
        objs = [solid]
        post = audit_objects(objs, name, target, None, scale, split=False)
        rep["post_union"] = {k: post[k] for k in ("tris", "shells", "ok")}
        rep["issues"] = [i for i in rep["issues"] if i["code"] != "multi_shell"] + \
                        [i for i in post["issues"] if i["code"] in ("not_watertight", "nonmanifold")]
    else:
        finish(objs, target)
        post = audit_objects(objs, name, target, None, split=False)
        rep["tris_final"] = post["tris"]
        if post["tris"] > t["max_tris"]:
            rep["issues"].append({"severity": "error", "code": "over_budget",
                                  "message": f"after bevel: {post['tris']:,} tris > {t['max_tris']:,}"})
    rep["issues"] = [i.as_dict() for i in issues] + rep["issues"]
    rep["ok"] = not any(i["severity"] == "error" for i in rep["issues"])
    rep["params"] = asset.params
    if out_dir:
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        rep["files"] = [export(objs, out / f"{name}.{fmt}", fmt, scale if print_target else 1.0)
                        for fmt in t["formats"] if fmt != "3mf"]
        if render:
            rep["renders"] = render_views(out, objs, name, human_ref=not print_target)
        (out / f"{name}.report.json").write_text(json.dumps(rep, indent=2))
    return rep


def build_scene(scene: dict, out_dir: str | Path | None = None, render: bool = False,
                samples: int = 64) -> dict:
    """Room + furniture from a layout spec.  Each item gets an Empty at its
    footprint centre so it can be moved as one piece in Blender."""
    clear_scene()
    placed, issues = layout.resolve(scene, scene.get("strict", False))
    world = layout.scene_assets(scene, placed)
    target = scene.get("target", "archviz")
    root = _collection(scene.get("name", "scene"))
    room_c = _collection("room", root)
    room_objs = _asset_to_objects(world[0], materials.resolve("room", scene["room"].get("materials")), room_c)
    furn = []
    for p in placed:
        c = _collection(p.id, root)
        empty = bpy.data.objects.new(p.id, None)
        empty.empty_display_type = "ARROWS"
        empty.location = (p.position[0], p.position[1], 0.0)
        empty.rotation_euler = (0.0, 0.0, math.radians(p.rotation))
        c.objects.link(empty)
        roles = materials.resolve(p.asset.category, p.spec.get("materials"))
        objs = _asset_to_objects(p.asset, roles, c, parent=empty)
        finish(objs, target)
        furn += objs
    uv_unwrap(room_objs, "cube")
    rep = {"name": scene.get("name", "scene"), "issues": [i.as_dict() for i in issues],
           "placements": [{"id": p.id, "position": [round(v, 3) for v in p.position],
                           "rotation": round(p.rotation, 1)} for p in placed]}
    rep["ok"] = not any(i["severity"] == "error" for i in rep["issues"])
    setup_archviz(scene, samples)
    if out_dir:
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        name = rep["name"]
        rep["files"] = [export(furn + room_objs, out / f"{name}.blend", "blend"),
                        export(furn + room_objs, out / f"{name}.glb", "glb")]
        if render:
            rep["renders"] = [render_camera(out / f"{name}_camera.png", samples)]
            ceil = [o for o in room_objs if o.get("cg_role") == "ceiling"]
            for o in ceil:
                o.hide_render = True
            rep["renders"] += render_views(out, furn + room_objs, f"{name}_plan", views=("top",))
            for o in ceil:
                o.hide_render = False
        (out / f"{name}.report.json").write_text(json.dumps(rep, indent=2))
    return rep


# ── lighting / cameras / rendering ──────────────────────────────────────

def setup_archviz(scene: dict, samples: int = 64) -> None:
    """Interior camera rules a pro uses: eye height ~1.5 m, camera LEVEL
    (pitch 90 deg exactly -> verticals stay vertical, '2-point perspective'),
    24 mm lens, framing from the corner opposite the main wall.  Light =
    procedural sky + sun (no HDRI file needed) and AgX/Filmic tone mapping."""
    room = scene["room"]
    W, D, H = room["width"], room["depth"], room.get("height", 2.5)
    sc = bpy.context.scene
    world = sc.world or bpy.data.worlds.new("World")
    sc.world = world
    world.use_nodes = True
    nt = world.node_tree
    bg = nt.nodes.get("Background")
    sky = nt.nodes.new("ShaderNodeTexSky")
    sky.sky_type = "NISHITA" if BV < (4, 5, 0) else sky.sky_type
    sky.sun_elevation = math.radians(35)
    sky.sun_rotation = math.radians(200)
    nt.links.new(sky.outputs["Color"], bg.inputs["Color"])
    bg.inputs["Strength"].default_value = 1.0
    sun_d = bpy.data.lights.new("cg_sun", "SUN")
    sun_d.energy = 4.0
    sun_d.angle = math.radians(1.5)
    sun = bpy.data.objects.new("cg_sun", sun_d)
    sun.rotation_euler = (math.radians(55), 0, math.radians(200))
    sc.collection.objects.link(sun)
    # soft ceiling fill (~15 W per m2 of floor): interiors lit only through
    # windows read as gloomy at low sample counts; real shoots add fill too
    fill_d = bpy.data.lights.new("cg_fill", "AREA")
    fill_d.energy = 15.0 * W * D
    fill_d.size = min(W, D) * 0.8
    fill = bpy.data.objects.new("cg_fill", fill_d)
    fill.location = (W / 2, D / 2, H - 0.02)
    sc.collection.objects.link(fill)
    cam_d = bpy.data.cameras.new("cg_camera")
    cam_d.lens = 24
    cam_d.sensor_width = 36
    cam = bpy.data.objects.new("cg_camera", cam_d)
    sc.collection.objects.link(cam)
    cam.location = (W * 0.08, D * 0.06, 1.5)
    look = Vector((W * 0.6, D * 0.7, 1.5)) - cam.location
    cam.rotation_euler = (math.radians(90), 0.0, math.atan2(look.y, look.x) - math.pi / 2)
    cam_d.shift_y = -0.08     # shows a little more floor without tilting
    sc.camera = cam
    try:
        sc.view_settings.view_transform = "AgX"
    except TypeError:
        sc.view_settings.view_transform = "Filmic"
    sc.render.engine = "CYCLES"
    sc.cycles.samples = samples
    sc.cycles.use_denoising = True
    sc.cycles.device = "CPU"


def _bounds(objs):
    pts = [o.matrix_world @ Vector(c) for o in objs if o.type == "MESH" for c in o.bound_box]
    lo = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    hi = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    return lo, hi


def _human_reference(location):
    """1.75 m stand-in figure: the fastest way to SEE a scale error."""
    c = _collection("cg_scale_ref")
    mat = bpy.data.materials.get("cg_scale_ref") or bpy.data.materials.new("cg_scale_ref")
    mat.diffuse_color = (0.12, 0.3, 0.75, 1.0)       # distinct from any asset
    mat.use_nodes = True
    mat.node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value = mat.diffuse_color
    x, y = location
    parts = [
        ("legs", box_from_bounds("legs", (x - 0.17, y - 0.1, 0), (x + 0.17, y + 0.1, 0.85))),
        ("torso", box_from_bounds("torso", (x - 0.22, y - 0.12, 0.85), (x + 0.22, y + 0.12, 1.45))),
        ("head", cylinder("head", 0.1, 0.24, (x, y, 1.51))),
        ("neck", cylinder("neck", 0.05, 0.06, (x, y, 1.45))),
    ]
    return [mesh_to_object(m, f"cg_ref_{n}", c, mat) for n, m in parts]


def preview_engine() -> str:
    """Workbench needs an OpenGL/EGL context.  Headless Linux boxes often
    have none, and Blender ABORTS (not raises) when it can't get one — so
    probe first and use CPU Cycles instead."""
    if not bpy.app.background or sys.platform != "linux":
        return "BLENDER_WORKBENCH"
    import ctypes
    import ctypes.util
    for lib in ("libEGL.so.1", ctypes.util.find_library("EGL")):
        if not lib:
            continue
        try:
            ctypes.CDLL(lib)
            return "BLENDER_WORKBENCH"
        except OSError:
            pass
    return "CYCLES"


def render_views(out_dir, objs=None, name: str = "views", views=("front", "right", "top", "persp"),
                 size: int = 768, human_ref: bool = False) -> list:
    """Workbench clay renders from fixed views + a 2x2 contact sheet.

    Orthographic front/right/top show proportions with zero perspective
    distortion, so the agent (via vision) can compare silhouettes to the
    spec; persp shows form.  Same views every time -> comparable revisions."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    objs = [o for o in (objs or bpy.context.scene.objects) if o.type == "MESH"]
    ref = []
    if human_ref:
        lo, hi = _bounds(objs)
        # diagonal offset: beside the object in front, side AND top views
        ref = _human_reference((hi.x + 0.45, hi.y + 0.35))
    lo, hi = _bounds(objs + ref)
    ctr = (lo + hi) / 2
    ext = hi - lo
    span = max(ext) * 1.2 + 0.05
    sc = bpy.context.scene
    prev = (sc.render.engine, sc.camera, sc.render.resolution_x, sc.render.resolution_y)
    engine = preview_engine()
    world_prev = sc.world
    if engine == "BLENDER_WORKBENCH":
        sc.render.engine = engine
        sh = sc.display.shading
        sh.light = "STUDIO"
        sh.color_type = "MATERIAL"
        sh.show_cavity = True
        sh.show_object_outline = True
    else:
        # No OpenGL: Cycles on CPU with an even grey "studio" world.
        sc.render.engine = "CYCLES"
        sc.cycles.device = "CPU"
        sc.cycles.samples = 16
        sc.cycles.use_denoising = True
        w = bpy.data.worlds.get("cg_studio") or bpy.data.worlds.new("cg_studio")
        w.use_nodes = True
        w.node_tree.nodes["Background"].inputs["Color"].default_value = (0.8, 0.8, 0.8, 1)
        w.node_tree.nodes["Background"].inputs["Strength"].default_value = 1.0
        sc.world = w
    sc.render.resolution_x = sc.render.resolution_y = size
    sc.render.film_transparent = False
    cam_d = bpy.data.cameras.new("cg_view_cam")
    cam = bpy.data.objects.new("cg_view_cam", cam_d)
    sc.collection.objects.link(cam)
    sc.camera = cam
    files = []
    dist = span * 3
    for v in views:
        if v == "persp":
            cam_d.type = "PERSP"
            cam_d.lens = 50
            d = Vector((1.0, -1.3, 0.8)).normalized()
            cam.location = ctr + d * (span / (2 * math.tan(cam_d.angle / 2)) + max(ext) * 0.4)
            cam.rotation_euler = (-d).to_track_quat("-Z", "Y").to_euler()
        else:
            cam_d.type = "ORTHO"
            cam_d.ortho_scale = span
            dirs = {"front": (Vector((0, -1, 0)), (math.radians(90), 0, 0)),
                    "right": (Vector((1, 0, 0)), (math.radians(90), 0, math.radians(90))),
                    "top": (Vector((0, 0, 1)), (0, 0, 0)),
                    "back": (Vector((0, 1, 0)), (math.radians(90), 0, math.radians(180)))}
            d, rot = dirs[v]
            cam.location = ctr + d * dist
            cam.rotation_euler = rot
        cam_d.clip_end = dist * 4
        f = out / f"{name}_{v}.png"
        sc.render.filepath = str(f)
        bpy.ops.render.render(write_still=True)
        files.append(str(f))
    _remove([cam] + ref)
    sc.render.engine, sc.camera, sc.render.resolution_x, sc.render.resolution_y = prev
    sc.world = world_prev
    if len(files) == 4:
        files.append(contact_sheet(files, out / f"{name}_sheet.png"))
    return files


def contact_sheet(paths, out_path) -> str:
    """2x2 grid (front | right / top | persp) for one vision call."""
    import numpy as np
    imgs = [bpy.data.images.load(str(p)) for p in paths]
    w, h = imgs[0].size
    sheet = np.zeros((h * 2, w * 2, 4), dtype=np.float32)
    for i, im in enumerate(imgs):
        px = np.empty(w * h * 4, dtype=np.float32)
        im.pixels.foreach_get(px)
        r, c = divmod(i, 2)
        sheet[(1 - r) * h:(2 - r) * h, c * w:(c + 1) * w] = px.reshape(h, w, 4)
    out = bpy.data.images.new("cg_sheet", w * 2, h * 2, alpha=True)
    out.pixels.foreach_set(sheet.ravel())
    out.filepath_raw = str(out_path)
    out.file_format = "PNG"
    out.save()
    for im in imgs + [out]:
        bpy.data.images.remove(im)
    return str(out_path)


def render_camera(path, samples: int = 64) -> str:
    sc = bpy.context.scene
    sc.render.resolution_x, sc.render.resolution_y = 1600, 1000
    sc.cycles.samples = samples
    sc.render.filepath = str(path)
    bpy.ops.render.render(write_still=True)
    return str(path)


# ── organic: AI-generated / scanned / sculpted meshes ───────────────────

def normalize(ob, height: float | None = None, ground: bool = True, center: bool = True) -> None:
    """Apply transforms, scale to a real height, origin bottom-centre on the floor."""
    _select_only([ob])
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    lo, hi = _bounds([ob])
    if height:
        k = height / max(hi.z - lo.z, 1e-9)
        ob.data.transform(Matrix.Scale(k, 4))
        lo, hi = lo * k, hi * k
    shift = Vector((-(lo.x + hi.x) / 2 if center else 0, -(lo.y + hi.y) / 2 if center else 0,
                    -lo.z if ground else 0))
    ob.data.transform(Matrix.Translation(shift))
    ob.data.update()


def clean(ob, merge_distance: float = 1e-5) -> None:
    """Weld duplicate verts, drop loose geometry, recalc normals outward."""
    _select_only([ob])
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.remove_doubles(threshold=merge_distance)
    bpy.ops.mesh.delete_loose()
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.normals_make_consistent(inside=False)
    bpy.ops.object.mode_set(mode="OBJECT")


def apply_ops(ob, ops: list) -> None:
    """Deterministic 'sculpt recipe': a list of modifier steps applied in order.

    Each op is {"op": name, ...}.  Same list + same input -> same result,
    which is how organic edits stay repeatable and reviewable.
      remesh   voxel             -> even topology, watertight
      smooth   iterations factor -> relax lumps
      inflate  amount (m)        -> push along normals (neg = shrink)
      noise    strength scale seed -> organic surface variation (rock, bark)
      taper/twist/bend  factor|angle axis -> SimpleDeform
      spherify factor            -> Cast
      mirror   axis              -> symmetry (characters: X)
      subdivide levels           -> Catmull-Clark
      solidify thickness         -> give a shell real wall thickness (print)
      decimate tris              -> hit a triangle budget
    """
    for step in ops:
        op = step["op"]
        if op == "remesh":
            remesh(ob, step["voxel"])
            continue
        if op == "decimate":
            decimate_to(ob, int(step["tris"]))
            continue
        if op == "smooth":
            m = ob.modifiers.new(op, "SMOOTH")
            m.iterations = int(step.get("iterations", 5))
            m.factor = step.get("factor", 0.5)
        elif op == "inflate":
            m = ob.modifiers.new(op, "DISPLACE")
            m.mid_level = 0.0
            m.strength = step["amount"]
        elif op == "noise":
            tex = bpy.data.textures.new(f"cg_noise_{step.get('seed', 0)}", "CLOUDS")
            tex.noise_scale = step.get("scale", 0.25)
            tex.noise_depth = int(step.get("detail", 2))
            seed = step.get("seed", 0)
            anchor = bpy.data.objects.new(f"cg_noise_anchor_{seed}", None)
            anchor.location = (seed * 13.37, seed * 7.31, seed * 3.17)
            bpy.context.scene.collection.objects.link(anchor)
            m = ob.modifiers.new(op, "DISPLACE")
            m.texture = tex
            m.texture_coords = "OBJECT"
            m.texture_coords_object = anchor
            m.strength = step.get("strength", 0.02)
            m.mid_level = 0.5
        elif op in ("taper", "twist", "bend"):
            m = ob.modifiers.new(op, "SIMPLE_DEFORM")
            m.deform_method = op.upper()
            m.deform_axis = step.get("axis", "Z")
            if op == "taper":
                m.factor = step.get("factor", 0.3)
            else:
                m.angle = math.radians(step.get("angle", 30))
        elif op == "spherify":
            m = ob.modifiers.new(op, "CAST")
            m.factor = step.get("factor", 0.5)
        elif op == "mirror":
            m = ob.modifiers.new(op, "MIRROR")
            ax = step.get("axis", "X")
            m.use_axis = (ax == "X", ax == "Y", ax == "Z")
            m.use_bisect_axis = (ax == "X", ax == "Y", ax == "Z")
            m.use_clip = True
        elif op == "subdivide":
            m = ob.modifiers.new(op, "SUBSURF")
            m.levels = m.render_levels = int(step.get("levels", 1))
        elif op == "solidify":
            m = ob.modifiers.new(op, "SOLIDIFY")
            m.thickness = step["thickness"]
            m.offset = -1.0
        else:
            raise ValueError(f"unknown op {op!r}")
        _select_only([ob])
        bpy.ops.object.modifier_apply(modifier=m.name)
    _remove([o for o in bpy.data.objects if o.name.startswith("cg_noise_anchor_")])


def bake_normals(high, low, out_png, size: int = 2048, cage_extrusion: float = 0.02) -> str:
    """Bake high-poly detail into a tangent-space normal map on the low-poly."""
    sc = bpy.context.scene
    sc.render.engine = "CYCLES"
    sc.cycles.samples = 1
    img = bpy.data.images.new(f"{low.name}_normal", size, size, alpha=False, float_buffer=False)
    img.colorspace_settings.name = "Non-Color"
    if not low.data.materials:
        low.data.materials.append(get_material("clay"))
    mat = low.data.materials[0]
    node = mat.node_tree.nodes.new("ShaderNodeTexImage")
    node.image = img
    mat.node_tree.nodes.active = node
    _select_only([high, low])
    bpy.context.view_layer.objects.active = low
    bpy.ops.object.bake(type="NORMAL", use_selected_to_active=True, cage_extrusion=cage_extrusion,
                        normal_space="TANGENT", margin=8)
    img.filepath_raw = str(out_png)
    img.file_format = "PNG"
    img.save()
    return str(out_png)


def organic(model: str, out_dir: str, height: float | None = None, target: str = "game_hero",
            tris: int | None = None, ops: list | None = None, voxel: float | None = None,
            bake: bool = True, render: bool = True) -> dict:
    """Import -> normalise to real height -> clean -> (recipe ops) -> remesh ->
    optional bake high->low -> decimate to budget -> UV -> export -> audit."""
    clear_scene()
    objs = import_model(model)
    if not objs:
        raise RuntimeError(f"no meshes imported from {model}")
    ob = join(objs, Path(model).stem) if len(objs) > 1 else objs[0]
    normalize(ob, height)
    clean(ob)
    t = targets.get(target)
    if ops:
        apply_ops(ob, ops)
    lo, hi = _bounds([ob])
    voxel = voxel or max(hi - lo) / 256        # ~256 voxels across the longest side
    remesh(ob, voxel)
    # Deform ops + remesh move the bounds: re-measure BEFORE copying the
    # high-poly for baking, so high and low stay aligned at the final size.
    normalize(ob, height)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    budget = tris or t["max_tris"]
    files = []
    high = None
    cur = sum(len(p.vertices) - 2 for p in ob.data.polygons)
    if bake and cur > budget and not t["require_manifold"]:
        high = ob.copy()
        high.data = ob.data.copy()
        high.name = f"{ob.name}_high"
        bpy.context.scene.collection.objects.link(high)
    decimate_to(ob, budget)
    uv_unwrap([ob], "smart")
    if high is not None:
        files.append(bake_normals(high, ob, out / f"{ob.name}_normal.png"))
        _remove([high])
    scale = t.get("default_scale", 1.0)
    for fmt in t["formats"]:
        if fmt != "3mf":
            files.append(export([ob], out / f"{ob.name}.{fmt}", fmt, scale))
    rep = audit_objects([ob], ob.name, target, None, scale if "min_wall_mm" in t else None, split=False)
    rep["files"] = files
    if render:
        rep["renders"] = render_views(out, [ob], ob.name, human_ref="min_wall_mm" not in t)
    (out / f"{ob.name}.report.json").write_text(json.dumps(rep, indent=2))
    return rep


# ── CLI ─────────────────────────────────────────────────────────────────

def _argv():
    return sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else sys.argv[1:]


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="cg_blender", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for n in ("build", "scene"):
        s = sub.add_parser(n); s.add_argument("spec"); s.add_argument("out")
        s.add_argument("--render", action="store_true"); s.add_argument("--samples", type=int, default=64)
    s = sub.add_parser("audit"); s.add_argument("model"); s.add_argument("--target")
    s.add_argument("--expect"); s.add_argument("--print-scale", type=float)
    s = sub.add_parser("render"); s.add_argument("model"); s.add_argument("out")
    s = sub.add_parser("organic"); s.add_argument("model"); s.add_argument("out")
    s.add_argument("--height", type=float); s.add_argument("--tris", type=int)
    s.add_argument("--target", default="game_hero"); s.add_argument("--ops")
    s.add_argument("--voxel", type=float); s.add_argument("--no-bake", action="store_true")
    a = ap.parse_args(argv if argv is not None else _argv())

    if a.cmd == "build":
        rep = build_asset(json.loads(Path(a.spec).read_text()), a.out, a.render)
    elif a.cmd == "scene":
        rep = build_scene(json.loads(Path(a.spec).read_text()), a.out, a.render, a.samples)
    elif a.cmd == "audit":
        clear_scene()
        objs = import_model(a.model)
        exp = None
        if a.expect:
            w, d, h = (float(v) for v in a.expect.lower().split("x"))
            exp = {"width": w, "depth": d, "height": h}
        rep = audit_objects(objs, Path(a.model).stem, a.target, exp, a.print_scale)
    elif a.cmd == "render":
        clear_scene()
        objs = import_model(a.model)
        rep = {"renders": render_views(a.out, objs, Path(a.model).stem, human_ref=True), "ok": True}
    else:
        ops = json.loads(Path(a.ops).read_text()) if a.ops else None
        rep = organic(a.model, a.out, a.height, a.target, a.tris, ops, a.voxel, not a.no_bake)
    print(json.dumps(rep, indent=2))
    return 0 if rep.get("ok", True) else 1


if __name__ == "__main__":
    code = main()
    # The pip ``bpy`` module can segfault during interpreter teardown; all
    # files are written by now, so skip teardown and keep the exit code honest.
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)
