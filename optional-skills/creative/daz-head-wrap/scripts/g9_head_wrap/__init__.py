"""G9 Head Wrap — FaceBuilder heads onto Daz Genesis 9, as a morph.

Sidebar (N) > "G9 Wrap".  One-time calibration per FaceBuilder topology
setting, then one click per head.  See SKILL.md for the full procedure.
"""
bl_info = {
    "name": "G9 Head Wrap (FaceBuilder -> Genesis 9)",
    "author": "Matt Bray + Hermes Agent",
    "version": (1, 0, 0),
    "blender": (4, 2, 0),
    "location": "View3D > Sidebar > G9 Wrap",
    "description": "Transfer KeenTools FaceBuilder heads onto a Genesis 9 base mesh and export a Morph Loader Pro OBJ",
    "category": "Mesh",
}

import json
import os

import bmesh
import bpy
import numpy as np
from bpy.props import (BoolProperty, EnumProperty, FloatProperty, IntProperty,
                       PointerProperty, StringProperty)
from bpy_extras.io_utils import ExportHelper, ImportHelper
from mathutils.bvhtree import BVHTree

from . import core, objio

LM_PROP = "g9wrap_landmarks"
GROUP = "G9Wrap_Head"
_CACHE: dict = {}


# ── helpers ─────────────────────────────────────────────────────────────

def bvh_nearest_factory(V: np.ndarray, tris: np.ndarray):
    """Fast closest-point queries through Blender's BVH tree."""
    tree = BVHTree.FromPolygons([tuple(v) for v in V], [tuple(t) for t in tris])

    def fn(P):
        q = np.empty((len(P), 3)); ti = np.empty(len(P), dtype=np.int64); d = np.empty(len(P))
        for i, p in enumerate(P):
            loc, _n, idx, dist = tree.find_nearest(tuple(p))
            if loc is None:
                q[i], ti[i], d[i] = p, 0, np.inf
            else:
                q[i], ti[i], d[i] = loc, idx, dist
        return q, ti, d
    return fn


def mesh_arrays(ob, world: bool):
    me = ob.data
    V = np.empty(len(me.vertices) * 3)
    me.vertices.foreach_get("co", V)
    V = V.reshape(-1, 3)
    if world:
        M = np.array(ob.matrix_world)
        V = V @ M[:3, :3].T + M[:3, 3]
    faces = [tuple(p.vertices) for p in me.polygons]
    return V, faces


def landmarks(ob):
    lm = list(ob.get(LM_PROP, [-1] * len(core.LANDMARKS)))
    return lm + [-1] * (len(core.LANDMARKS) - len(lm))


def head_weight_array(ob):
    vg = ob.vertex_groups.get(GROUP)
    if vg is None:
        return None
    w = np.zeros(len(ob.data.vertices))
    for v in ob.data.vertices:
        for g in v.groups:
            if g.group == vg.index:
                w[v.index] = g.weight
    return w


def get_calibration(props):
    path = bpy.path.abspath(props.calibration_path)
    cal = _CACHE.get(path)
    if cal is None:
        if not os.path.exists(path):
            raise FileNotFoundError(f"no calibration at {path} — run step 3 or load one")
        cal = core.load_calibration(path)
        _CACHE[path] = cal
    return cal


def status(props, msg):
    props.status = msg
    print("[G9 Wrap]", msg)


# ── properties ──────────────────────────────────────────────────────────

def _is_mesh(_self, ob):
    return ob.type == "MESH"


class G9WrapProps(bpy.types.PropertyGroup):
    g9: PointerProperty(name="G9 base", type=bpy.types.Object, poll=_is_mesh,
                        description="Genesis 9 base mesh imported with step 1")
    fb_neutral: PointerProperty(name="FB neutral", type=bpy.types.Object, poll=_is_mesh,
                                description="A FaceBuilder head with no pins (default shape), same topology setting as your heads")
    fb_head: PointerProperty(name="FB head", type=bpy.types.Object, poll=_is_mesh,
                             description="The finished FaceBuilder head to transfer")
    landmark: EnumProperty(name="Landmark", items=[(n, n.replace("_", " "), "") for n in core.LANDMARKS])
    calibration_path: StringProperty(name="Calibration", subtype="FILE_PATH",
                                     default="//g9_facebuilder_calibration.npz")
    fit_iterations: IntProperty(name="Fit iterations", default=30, min=5, max=200)
    keep_size: BoolProperty(name="Keep FaceBuilder head size", default=False,
                            description="Off: head is normalised to the calibrated (G9-proportioned) size. On: keep the FaceBuilder head's own scale")
    smooth: IntProperty(name="Smooth", default=1, min=0, max=10,
                        description="Relax passes on the displacement (not the shape) - removes faceting from FaceBuilder's coarser triangles")
    strength: FloatProperty(name="Morph strength", default=1.0, min=0.0, max=1.5)
    status: StringProperty(default="")
    last_stats: StringProperty(default="")


# ── operators ───────────────────────────────────────────────────────────

class G9WRAP_OT_import_g9(bpy.types.Operator, ImportHelper):
    """Import the Daz-exported Genesis 9 base OBJ, keeping exact vertex order"""
    bl_idname = "g9wrap.import_g9"
    bl_label = "Import G9 Base OBJ"
    filename_ext = ".obj"
    filter_glob: StringProperty(default="*.obj", options={"HIDDEN"})
    unit_scale: FloatProperty(name="File unit (m)", default=0.01,
                              description="Daz 'Daz Studio' OBJ preset writes centimetres: 0.01")

    def execute(self, context):
        V, faces = objio.read_obj(self.filepath)
        Vb = objio.file_to_blender(V, self.unit_scale)
        me = bpy.data.meshes.new("G9_Base")
        me.from_pydata(Vb.tolist(), [], [list(f) for f in faces])
        me.update()
        ob = bpy.data.objects.new("G9_Base", me)
        context.collection.objects.link(ob)
        ob["g9wrap_src_obj"] = bpy.path.abspath(self.filepath)
        ob["g9wrap_unit_scale"] = self.unit_scale
        ob[LM_PROP] = [-1] * len(core.LANDMARKS)
        context.scene.g9wrap.g9 = ob
        status(context.scene.g9wrap, f"G9 imported: {len(V)} vertices (order preserved)")
        return {"FINISHED"}


class G9WRAP_OT_set_landmark(bpy.types.Operator):
    """Store the single selected vertex (Edit Mode) as the current landmark"""
    bl_idname = "g9wrap.set_landmark"
    bl_label = "Set Landmark"
    which: EnumProperty(items=[("FB", "FaceBuilder", ""), ("G9", "Genesis 9", "")])

    def execute(self, context):
        props = context.scene.g9wrap
        ob = props.fb_neutral if self.which == "FB" else props.g9
        if ob is None:
            self.report({"ERROR"}, "Pick the object in the panel first")
            return {"CANCELLED"}
        if context.edit_object is not ob:
            self.report({"ERROR"}, f"Enter Edit Mode on '{ob.name}' and select one vertex")
            return {"CANCELLED"}
        bm = bmesh.from_edit_mesh(ob.data)
        sel = [v.index for v in bm.verts if v.select]
        if len(sel) != 1:
            self.report({"ERROR"}, f"Select exactly ONE vertex (selected: {len(sel)})")
            return {"CANCELLED"}
        lm = landmarks(ob)
        i = core.LANDMARKS.index(props.landmark)
        lm[i] = sel[0]
        ob[LM_PROP] = lm
        # advance to the next unset landmark for this mesh: fast clicking
        nxt = next((n for k, n in enumerate(core.LANDMARKS) if lm[k] < 0), props.landmark)
        props.landmark = nxt
        status(props, f"{self.which} {core.LANDMARKS[i]} = vertex {sel[0]}")
        return {"FINISHED"}


class G9WRAP_OT_auto_mask(bpy.types.Operator):
    """Create the head weight group (1 = head incl. ears/back, fading to 0 down the neck). Weight-paint it to adjust"""
    bl_idname = "g9wrap.auto_mask"
    bl_label = "Auto Head Mask"

    def execute(self, context):
        props = context.scene.g9wrap
        ob = props.g9
        lm = landmarks(ob) if ob else []
        ci, ti = core.LANDMARKS.index("chin"), core.LANDMARKS.index("head_top")
        if ob is None or lm[ci] < 0 or lm[ti] < 0:
            self.report({"ERROR"}, "Set the G9 'chin' and 'head top' landmarks first")
            return {"CANCELLED"}
        V, _ = mesh_arrays(ob, world=False)
        w = core.head_weights(V, V[lm[ci], 2], V[lm[ti], 2])
        if ob.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        vg = ob.vertex_groups.get(GROUP) or ob.vertex_groups.new(name=GROUP)
        vg.remove(list(range(len(V))))
        for k in np.nonzero(w > 0)[0]:
            vg.add([int(k)], float(w[k]), "REPLACE")
        status(props, f"head mask: {int((w > 0).sum())} vertices (weight-paint '{GROUP}' to adjust)")
        return {"FINISHED"}


class G9WRAP_OT_calibrate(bpy.types.Operator):
    """One-time fit of the FaceBuilder template onto the G9 head; saves a calibration file"""
    bl_idname = "g9wrap.calibrate"
    bl_label = "Calibrate"

    def execute(self, context):
        props = context.scene.g9wrap
        fb, g9 = props.fb_neutral, props.g9
        if fb is None or g9 is None:
            self.report({"ERROR"}, "Set both 'FB neutral' and 'G9 base'")
            return {"CANCELLED"}
        if context.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        lf, lg = landmarks(fb), landmarks(g9)
        missing = [n for n, a, b in zip(core.LANDMARKS, lf, lg) if a < 0 or b < 0]
        if missing:
            self.report({"ERROR"}, "Landmarks not set: " + ", ".join(missing))
            return {"CANCELLED"}
        FV, FF = mesh_arrays(fb, world=True)
        GV, GF = mesh_arrays(g9, world=False)
        try:
            cal = core.calibrate(FV, FF, GV, GF, np.array(lf), np.array(lg),
                                 g9_weight=head_weight_array(g9), nearest_factory=bvh_nearest_factory,
                                 outer=props.fit_iterations, log=lambda m: status(props, m))
        except ValueError as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        cal["g9_vertex_count"] = np.int64(len(GV))
        path = bpy.path.abspath(props.calibration_path)
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        core.save_calibration(path, cal)
        _CACHE[path] = cal
        pinned = 100.0 * len(cal["bind_idx"]) / max(int((cal["g9_weight"] > 0).sum()), 1)
        status(props, f"calibrated: {pinned:.0f}% of head pinned -> {os.path.basename(path)}")
        self.report({"INFO"}, props.status)
        return {"FINISHED"}


class G9WRAP_OT_show_fit(bpy.types.Operator):
    """Add the fitted FaceBuilder template as an object to inspect the calibration"""
    bl_idname = "g9wrap.show_fit"
    bl_label = "Show Calibration Fit"

    def execute(self, context):
        props = context.scene.g9wrap
        try:
            cal = get_calibration(props)
        except FileNotFoundError as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        me = bpy.data.meshes.new("G9Wrap_FB_fit")
        me.from_pydata(cal["fb_fitted"].tolist(), [], cal["fb_tris"].tolist())
        ob = bpy.data.objects.new("G9Wrap_FB_fit", me)
        ob.display_type = "WIRE"
        context.collection.objects.link(ob)
        if props.g9 is not None:
            ob.matrix_world = props.g9.matrix_world
        return {"FINISHED"}


class G9WRAP_OT_transfer(bpy.types.Operator):
    """Transfer the FaceBuilder head onto G9 as a shape key"""
    bl_idname = "g9wrap.transfer"
    bl_label = "Transfer Head to G9"

    def execute(self, context):
        props = context.scene.g9wrap
        fb, g9 = props.fb_head, props.g9
        if fb is None or g9 is None:
            self.report({"ERROR"}, "Set 'FB head' and 'G9 base'")
            return {"CANCELLED"}
        if context.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        try:
            cal = get_calibration(props)
            if len(g9.data.vertices) != int(cal["g9_vertex_count"]):
                raise ValueError("G9 object vertex count differs from the calibration's G9")
            Y, _ = mesh_arrays(fb, world=True)
            new, stats = core.transfer(cal, Y, keep_size=props.keep_size, smooth=props.smooth)
        except (FileNotFoundError, ValueError) as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        G0 = cal["g9_base"]
        new = G0 + props.strength * (new - G0)
        if g9.data.shape_keys is None:
            g9.shape_key_add(name="Basis", from_mix=False)
        name = fb.name
        kb = g9.data.shape_keys.key_blocks.get(name) or g9.shape_key_add(name=name, from_mix=False)
        kb.data.foreach_set("co", new.ravel())
        kb.value = 1.0
        g9.data.update()
        props.last_stats = json.dumps(stats)
        g9["g9wrap_last_key"] = name
        warn = []
        if stats["body_moved"]:
            warn.append(f"{stats['body_moved']} body vertices moved")
        if stats["pinned_pct_of_head"] < 70:
            warn.append("low pin coverage - check calibration")
        status(props, f"shape key '{name}': max move {stats['max_move_pct_head']}% of head"
               + ("; WARNING " + "; ".join(warn) if warn else ""))
        self.report({"WARNING" if warn else "INFO"}, props.status)
        return {"FINISHED"}


class G9WRAP_OT_export_morph(bpy.types.Operator, ExportHelper):
    """Write the shape key as an OBJ for Daz Morph Loader Pro (original file, only vertex positions replaced)"""
    bl_idname = "g9wrap.export_morph"
    bl_label = "Export Morph OBJ"
    filename_ext = ".obj"
    filter_glob: StringProperty(default="*.obj", options={"HIDDEN"})

    def invoke(self, context, event):
        g9 = context.scene.g9wrap.g9
        if g9 is not None and g9.get("g9wrap_last_key"):
            self.filepath = bpy.path.clean_name(g9["g9wrap_last_key"]) + ".obj"
        return super().invoke(context, event)

    def execute(self, context):
        g9 = context.scene.g9wrap.g9
        key = g9.get("g9wrap_last_key") if g9 else None
        if not key or g9.data.shape_keys is None or key not in g9.data.shape_keys.key_blocks:
            self.report({"ERROR"}, "Run 'Transfer Head to G9' first")
            return {"CANCELLED"}
        src = g9.get("g9wrap_src_obj")
        if not src or not os.path.exists(src):
            self.report({"ERROR"}, f"Original G9 OBJ not found: {src}")
            return {"CANCELLED"}
        kb = g9.data.shape_keys.key_blocks[key]
        V = np.empty(len(kb.data) * 3)
        kb.data.foreach_get("co", V)
        Vf = objio.blender_to_file(V.reshape(-1, 3), float(g9.get("g9wrap_unit_scale", 0.01)))
        try:
            objio.write_morph(src, self.filepath, Vf)
        except ValueError as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        status(context.scene.g9wrap, f"morph written: {os.path.basename(self.filepath)}")
        return {"FINISHED"}


# ── UI ──────────────────────────────────────────────────────────────────

class G9WRAP_PT_panel(bpy.types.Panel):
    bl_label = "G9 Head Wrap"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "G9 Wrap"

    def draw(self, context):
        p = context.scene.g9wrap
        L = self.layout
        b = L.box(); b.label(text="1. Genesis 9 base", icon="ARMATURE_DATA")
        b.operator("g9wrap.import_g9", icon="IMPORT")
        b.prop(p, "g9")

        b = L.box(); b.label(text="2. Landmarks (one time)", icon="PIVOT_CURSOR")
        b.prop(p, "fb_neutral")
        b.prop(p, "landmark")
        r = b.row(align=True)
        r.operator("g9wrap.set_landmark", text="Set on FB").which = "FB"
        r.operator("g9wrap.set_landmark", text="Set on G9").which = "G9"
        col = b.column(align=True)
        lf = landmarks(p.fb_neutral) if p.fb_neutral else [-1] * len(core.LANDMARKS)
        lg = landmarks(p.g9) if p.g9 else [-1] * len(core.LANDMARKS)
        for n, a, g in zip(core.LANDMARKS, lf, lg):
            row = col.row()
            row.label(text=n.replace("_", " "))
            row.label(text="FB ✓" if a >= 0 else "FB –")
            row.label(text="G9 ✓" if g >= 0 else "G9 –")
        b.operator("g9wrap.auto_mask", icon="MOD_VERTEX_WEIGHT")

        b = L.box(); b.label(text="3. Calibrate (one time)", icon="MOD_SHRINKWRAP")
        b.prop(p, "calibration_path", text="")
        b.prop(p, "fit_iterations")
        r = b.row(align=True)
        r.operator("g9wrap.calibrate", icon="PLAY")
        r.operator("g9wrap.show_fit", text="", icon="HIDE_OFF")

        b = L.box(); b.label(text="4. Each head", icon="USER")
        b.prop(p, "fb_head")
        b.prop(p, "keep_size")
        r = b.row(); r.prop(p, "smooth"); r.prop(p, "strength")
        b.operator("g9wrap.transfer", icon="SHAPEKEY_DATA")
        b.operator("g9wrap.export_morph", icon="EXPORT")

        if p.status:
            L.label(text=p.status[:120], icon="INFO")
        if p.last_stats:
            s = json.loads(p.last_stats)
            col = L.column(align=True)
            col.label(text=f"pinned {s['pinned_pct_of_head']}% of head · body moved {s['body_moved']}")
            col.label(text=f"max move {s['max_move_pct_head']}% · seam {s['seam_max_move_pct_head']}%")


CLASSES = (G9WrapProps, G9WRAP_OT_import_g9, G9WRAP_OT_set_landmark, G9WRAP_OT_auto_mask,
           G9WRAP_OT_calibrate, G9WRAP_OT_show_fit, G9WRAP_OT_transfer, G9WRAP_OT_export_morph,
           G9WRAP_PT_panel)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)
    bpy.types.Scene.g9wrap = PointerProperty(type=G9WrapProps)


def unregister():
    del bpy.types.Scene.g9wrap
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
