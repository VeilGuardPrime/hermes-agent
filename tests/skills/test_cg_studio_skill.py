"""Behaviour tests for the cg-studio optional skill (cgkit core).

These assert invariants, not snapshots: every generator — including ones
added later — must hit its requested dimensions exactly, sit on the floor,
and produce closed outward-wound shells; the audit must catch each defect
class it claims to; writers must round-trip.  Blender is not required.
"""
from __future__ import annotations

import importlib
import json
import math
import re
import struct
import sys
from pathlib import Path

import pytest
import yaml

SKILL_DIR = Path(__file__).resolve().parents[2] / "optional-skills" / "creative" / "cg-studio"
sys.path.insert(0, str(SKILL_DIR / "scripts"))

audit = importlib.import_module("cgkit.audit")
furniture = importlib.import_module("cgkit.furniture")
io = importlib.import_module("cgkit.io")
layout = importlib.import_module("cgkit.layout")
materials = importlib.import_module("cgkit.materials")
mesh = importlib.import_module("cgkit.mesh")
standards = importlib.import_module("cgkit.standards")
targets = importlib.import_module("cgkit.targets")
cli = importlib.import_module("cgkit.__main__")

TOL = 1e-9


# ── skill metadata ──────────────────────────────────────────────────────

def test_frontmatter_meets_authoring_standard() -> None:
    src = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    m = re.search(r"^---\n(.*?)\n---", src, re.DOTALL)
    assert m
    fm = yaml.safe_load(m.group(1))
    assert fm["name"] == SKILL_DIR.name
    assert len(fm["description"]) <= 60 and fm["description"].endswith(".")
    for ref in re.findall(r"`(references/[\w./-]+|templates/[\w./-]+)`", src):
        assert (SKILL_DIR / ref).exists(), ref


# ── generators ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("kind", sorted(furniture.GENERATORS))
def test_generator_contract(kind: str) -> None:
    asset, _ = furniture.build(kind)
    lo, hi = asset.bbox()
    assert abs(lo[2]) < TOL, "asset must sit on z=0"
    # centred in X/Y
    assert abs(lo[0] + hi[0]) < 1e-6 and abs(lo[1] + hi[1]) < 1e-6
    w, d, h = asset.dimensions()
    p = asset.params
    for key, got in (("width", w), ("depth", d), ("height", h)):
        if key in p:
            assert abs(got - p[key]) < 1e-9, f"{kind}.{key}: {got} != {p[key]}"
    for part in asset.parts:
        t = audit.topology(part)
        assert t["watertight"], (kind, part.name, t)
        assert not t["inside_out"], (kind, part.name)
        assert t["volume_m3"] > 0
        assert t["degenerate_faces"] == 0


@pytest.mark.parametrize("kind", sorted(furniture.GENERATORS))
def test_generator_defaults_meet_their_own_standard(kind: str) -> None:
    _, issues = furniture.build(kind)
    assert not [i for i in issues if i.severity in ("warn", "error")], issues


def test_generators_are_deterministic() -> None:
    for kind in furniture.GENERATORS:
        a, _ = furniture.build(kind)
        b, _ = furniture.build(kind)
        assert [p.verts for p in a.parts] == [p.verts for p in b.parts]


@pytest.mark.parametrize("w,d,h", [(1.2, 0.8, 0.74), (2.4, 1.0, 0.76), (0.9, 0.9, 0.72)])
def test_table_hits_requested_size(w: float, d: float, h: float) -> None:
    a, _ = furniture.build("dining_table", {"width": w, "depth": d, "height": h})
    got = a.dimensions()
    assert all(abs(g - e) < 1e-9 for g, e in zip(got, (w, d, h)))


def test_bed_size_follows_mattress_preset() -> None:
    for preset, (mw, ml) in standards.MATTRESSES.items():
        a, _ = furniture.build("bed", {"mattress": preset})
        mat = next(p for p in a.parts if p.role == "mattress")
        lo, hi = mat.bbox()
        assert abs((hi[0] - lo[0]) - mw) < 1e-9 and abs((hi[1] - lo[1]) - ml) < 1e-9
        assert abs(hi[2] - a.params["top_height"]) < 1e-9


def test_impossible_params_raise() -> None:
    with pytest.raises(ValueError):
        furniture.build("dining_chair", {"seat_height": 0.46, "height": 0.5})
    with pytest.raises(ValueError):
        furniture.build("sofa", {"arm_height": 1.2, "height": 0.85})


def test_bookshelf_sag_warning() -> None:
    _, issues = furniture.build("bookshelf", {"width": 1.2, "board": 0.018})
    assert any(i.code == "shelf_sag" for i in issues)


# ── standards & materials ───────────────────────────────────────────────

def test_standard_ranges_are_ordered() -> None:
    for cat, s in standards.STANDARDS.items():
        for k, (lo, typ, hi) in s["dims"].items():
            assert lo <= typ <= hi, (cat, k)


def test_out_of_range_is_warn_or_error_when_strict() -> None:
    p = {"seat_height": 0.70}
    assert standards.check_params("dining_chair", p)[0].severity == "warn"
    assert standards.check_params("dining_chair", p, strict=True)[0].severity == "error"


def test_every_generated_role_has_a_valid_material() -> None:
    for kind in furniture.GENERATORS:
        asset, _ = furniture.build(kind)
        roles = materials.resolve(asset.category)
        for part in asset.parts:
            assert part.role in roles, (kind, part.role)
    for name, m in materials.PRESETS.items():
        assert not [i for i in materials.check_pbr(name, m)], name


def test_pbr_checker_flags_bad_values() -> None:
    assert materials.check_pbr("x", {"base": "#ffffff", "roughness": 0.5, "metallic": 0.0})
    assert materials.check_pbr("x", {"base": "#333333", "roughness": 0.5, "metallic": 1.0})
    assert materials.check_pbr("x", {"base": "#aaaaaa", "roughness": 0.5, "metallic": 0.5})


# ── audit catches each defect class ─────────────────────────────────────

def _codes(rep: dict) -> set:
    return {i["code"] for i in rep["issues"]}


def test_audit_detects_hole_flip_insideout_float() -> None:
    b = mesh.box("b", (1, 1, 1), (0, 0, 0.5))
    holed = mesh.Mesh("holed", b.verts, b.faces[1:])
    flipped = mesh.Mesh("flipped", b.verts, [tuple(reversed(b.faces[0]))] + b.faces[1:])
    inside = mesh.Mesh("inside", b.verts, [tuple(reversed(f)) for f in b.faces])
    for m, code in ((holed, "open_shell"), (flipped, "flipped_normals"), (inside, "inside_out")):
        assert code in _codes(audit.audit_asset(mesh.Asset("t", "x", [m])))
    floating = mesh.Asset("f", "x", [b.translated((0, 0, 0.1))])
    assert "floating" in _codes(audit.audit_asset(floating))
    sunk = mesh.Asset("s", "x", [b.translated((0, 0, -0.1))])
    assert "below_floor" in _codes(audit.audit_asset(sunk))


def test_audit_dimension_and_budget() -> None:
    a, _ = furniture.build("dining_table")
    rep = audit.audit_asset(a, "game_mobile", expect={"width": 1.5})
    assert {"dimension_mismatch"} <= _codes(rep)
    big = mesh.Asset("big", "x", [mesh.cylinder("c", 1, 1, segments=4000)])
    assert "over_budget" in _codes(audit.audit_asset(big, "game_mobile"))


def test_print_thickness_scales_with_print_scale() -> None:
    a, _ = furniture.build("dining_chair")
    small = audit.audit_asset(a, "print_fdm", print_scale=0.02)
    assert "too_thin" in _codes(small) and not small["ok"]
    hint = next(i for i in small["issues"] if i["code"] == "scale_hint")
    need = float(re.search(r">= ([0-9.]+)", hint["message"]).group(1))
    ok = audit.audit_asset(a, "print_fdm", print_scale=need + 0.001)
    assert "too_thin" not in _codes(ok)


def test_split_shells_counts_components() -> None:
    merged = mesh.merge("m", [mesh.box("a", (1, 1, 1)), mesh.box("b", (1, 1, 1), (3, 0, 0))])
    assert len(audit.split_shells(merged)) == 2


# ── writers round-trip ──────────────────────────────────────────────────

def test_stl_roundtrip_mm_and_watertight(tmp_path: Path) -> None:
    solid = mesh.cylinder("c", 0.2, 0.5, segments=24)
    f = io.write_stl(tmp_path / "c.stl", [solid], scale=0.1)
    back = io.read_stl(f)                      # mm -> m, welded
    lo, hi = back.bbox()
    assert abs((hi[2] - lo[2]) - 0.05) < 1e-6 and abs((hi[0] - lo[0]) - 0.04) < 1e-6
    assert audit.topology(back)["watertight"]


def test_touching_parts_in_stl_are_flagged(tmp_path: Path) -> None:
    """STL has no part boundaries: separate parts that share corners weld into
    non-manifold edges on re-read — the reason print targets must union."""
    a, _ = furniture.build("cabinet")
    f = io.write_stl(tmp_path / "c.stl", a.parts)
    rep = cli.cmd_audit(str(f), "print_fdm", None, 1.0, True)
    assert not rep["ok"] and {"nonmanifold"} & _codes(rep)
    pre = audit.audit_asset(a, "print_fdm", print_scale=0.1)
    assert next(i for i in pre["issues"] if i["code"] == "multi_shell")["severity"] == "warn"


def test_obj_roundtrip_keeps_parts(tmp_path: Path) -> None:
    a, _ = furniture.build("sofa")
    f = io.write_obj(tmp_path / "s.obj", [a])
    parts = io.read_obj(f)
    assert len(parts) == len(a.parts)
    assert (tmp_path / "s.mtl").exists()


def test_glb_is_valid_and_y_up(tmp_path: Path) -> None:
    a, _ = furniture.build("bookshelf")
    f = io.write_glb(tmp_path / "b.glb", [a])
    data = f.read_bytes()
    magic, version, total = struct.unpack("<III", data[:12])
    assert magic == 0x46546C67 and version == 2 and total == len(data)
    jlen = struct.unpack("<I", data[12:16])[0]
    gltf = json.loads(data[20:20 + jlen])
    assert len(gltf["nodes"]) == len(a.parts)
    top = max(acc["max"][1] for acc in gltf["accessors"] if "max" in acc)
    assert abs(top - a.dimensions()[2]) < 1e-5     # glTF Y == our Z (height)


# ── layout ──────────────────────────────────────────────────────────────

def _room(items, **kw):
    return {"room": {"width": 4.0, "depth": 4.0, "height": 2.5, **kw}, "items": items}


def test_against_wall_is_flush_and_faces_room() -> None:
    for wall in ("north", "south", "east", "west"):
        placed, _ = layout.resolve(_room([{"id": "s", "asset": "sofa", "position": [2, 2],
                                           "against": wall, "gap": 0.0}]))
        p = placed[0]
        xs, ys = zip(*p.footprint())
        edge = {"north": max(ys), "south": min(ys), "east": max(xs), "west": min(xs)}[wall]
        assert abs(edge - {"north": 4, "south": 0, "east": 4, "west": 0}[wall]) < 1e-9
        fx, fy = layout.front_vector(p.rotation)
        assert (fx * (2 - p.position[0]) + fy * (2 - p.position[1])) > 0  # front faces room centre


def test_face_rotation_points_at_target() -> None:
    placed, _ = layout.resolve(_room([
        {"id": "tv", "asset": "media_console", "position": [3.0, 0.5], "rotation": 180},
        {"id": "chair", "asset": "dining_chair", "position": [1.0, 3.0], "rotation": "face:tv"}]))
    c = placed[1]
    fx, fy = layout.front_vector(c.rotation)
    dx, dy = 2.0, -2.5
    assert math.isclose(fx * dx + fy * dy, math.hypot(dx, dy), rel_tol=1e-9)


def test_layout_errors() -> None:
    _, iss = layout.resolve(_room([{"id": "a", "asset": "cabinet", "position": [2, 2]},
                                   {"id": "b", "asset": "cabinet", "position": [2.3, 2]}]))
    assert any(i.code == "collision" for i in iss)
    _, iss = layout.resolve(_room([{"id": "a", "asset": "bed", "position": [0.2, 2]}]))
    assert any(i.code == "outside_room" for i in iss)
    _, iss = layout.resolve(_room([{"id": "a", "asset": "cabinet", "position": [1.0, 0.45]}],
                                  doors=[{"wall": "south", "center": 1.0, "width": 0.84}]))
    assert any(i.code == "door_blocked" for i in iss)


def test_chair_table_ergonomics() -> None:
    items = [{"id": "t", "asset": "dining_table", "position": [2, 2]},
             {"id": "c", "asset": "dining_chair", "position": [2, 1.4], "params": {"seat_height": 0.40}}]
    _, iss = layout.resolve(_room(items))
    assert any(i.code == "ergonomics" for i in iss)


def test_template_scene_is_clean(tmp_path: Path, capsys) -> None:
    code = cli.main(["scene", str(SKILL_DIR / "templates" / "scene_living_room.json"),
                     "-o", str(tmp_path)])
    rep = json.loads(capsys.readouterr().out)
    assert code == 0 and rep["ok"], rep["issues"]
    assert not [i for i in rep["issues"] if i["severity"] == "warn"], rep["issues"]
    for f in rep["files"]:
        assert Path(f).exists()


def test_cli_build_template_and_audit_output(tmp_path: Path, capsys) -> None:
    assert cli.main(["build", str(SKILL_DIR / "templates" / "asset_chair.json"), "-o", str(tmp_path)]) == 0
    rep = json.loads(capsys.readouterr().out)
    obj = next(f for f in rep["files"] if f.endswith(".obj"))
    assert cli.main(["audit", obj, "--target", "game_prop", "--expect", "0.45x0.44x0.88"]) == 0


def test_every_target_is_well_formed() -> None:
    for name, t in targets.TARGETS.items():
        assert t["max_tris"] > 0 and t["max_materials"] >= 1 and t["formats"], name
        if "min_wall_mm" in t:
            assert t["require_manifold"] and "stl" in t["formats"], name


def test_seam_split_vertices_are_welded_before_audit() -> None:
    """Exporters duplicate vertices per face (flat normals / UV seams); a
    closed box must still audit as closed."""
    b = mesh.box("b", (1, 1, 1), (0, 0, 0.5))
    verts, faces = [], []
    for f in b.faces:                      # every face gets its own vertices
        faces.append(tuple(range(len(verts), len(verts) + len(f))))
        verts += [b.verts[i] for i in f]
    split = mesh.Mesh("split", verts, faces)
    assert not audit.topology(split)["watertight"]
    rep = audit.audit_mesh_file_parts([split], "split")
    assert rep["ok"] and len(rep["shells"]) == 1 and rep["shells"][0]["watertight"]


def test_repeated_issues_are_grouped() -> None:
    open_parts = [mesh.Mesh(f"p{i}", mesh.box("b", (1, 1, 1), (i * 2, 0, 0.5)).verts,
                            mesh.box("b", (1, 1, 1)).faces[1:]) for i in range(12)]
    rep = audit.audit_asset(mesh.Asset("t", "x", open_parts))
    opens = [i for i in rep["issues"] if i["code"] == "open_shell"]
    assert len(opens) == 5 and "12 total" in opens[-1]["message"]
