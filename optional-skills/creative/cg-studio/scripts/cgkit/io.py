"""Dependency-free writers/readers: OBJ(+MTL), binary STL, GLB (glTF 2.0).

Blender is the better exporter (UVs, bevels, normal maps) — these exist so the
pipeline still yields usable game / print files on a machine without Blender,
and so audits can read meshes back without extra packages.

Axis note: cgkit is Z-up (Blender).  glTF is Y-up by spec, so the GLB writer
maps (x, y, z) -> (x, z, -y), exactly what Blender's glTF exporter does.
OBJ and STL are written Z-up; Blender's importers default to that for STL
and to "Y forward / Z up" conversion for OBJ — use ``forward_axis='Y',
up_axis='Z'`` when importing OBJ elsewhere.
"""
from __future__ import annotations

import json
import struct
from pathlib import Path
from typing import Dict, List, Sequence, Tuple

from . import materials as _mats
from .mesh import Asset, Mesh, triangulate


def _normal(a, b, c):
    ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
    n = (uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx)
    l = (n[0] ** 2 + n[1] ** 2 + n[2] ** 2) ** 0.5 or 1.0
    return (n[0] / l, n[1] / l, n[2] / l)


# ── OBJ ─────────────────────────────────────────────────────────────────

def write_obj(path: str | Path, assets: Sequence[Asset], role_materials: Dict[str, Dict[str, str]] | None = None) -> Path:
    """One ``o`` block per part, ``usemtl`` per material preset, plus a .mtl."""
    path = Path(path)
    role_materials = role_materials or {}
    used: Dict[str, dict] = {}
    lines = [f"mtllib {path.with_suffix('.mtl').name}"]
    base = 1
    for a in assets:
        roles = role_materials.get(a.name) or _mats.DEFAULT_ROLES.get(a.category, {})
        for p in a.parts:
            preset = roles.get(p.role, "clay")
            used[preset] = _mats.PRESETS[preset]
            lines.append(f"o {a.name}.{p.name}")
            lines.append(f"usemtl {preset}")
            lines += [f"v {x:.6f} {y:.6f} {z:.6f}" for x, y, z in p.verts]
            lines += ["f " + " ".join(str(i + base) for i in f) for f in p.faces]
            base += len(p.verts)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    mtl = []
    for name, m in used.items():
        r, g, b = _mats.linear_rgb(m["base"])
        mtl += [f"newmtl {name}", f"Kd {r:.4f} {g:.4f} {b:.4f}",
                f"Pr {m['roughness']:.3f}", f"Pm {m.get('metallic', 0.0):.3f}", ""]
    path.with_suffix(".mtl").write_text("\n".join(mtl), encoding="utf-8")
    return path


def read_obj(path: str | Path) -> List[Mesh]:
    """Minimal OBJ reader: v / f (any 'v/vt/vn' form, negative indices), o/g groups."""
    verts: List[Tuple[float, float, float]] = []
    groups: Dict[str, List[Tuple[int, ...]]] = {}
    current = "default"
    for raw in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        parts = raw.split()
        if not parts:
            continue
        if parts[0] == "v":
            verts.append((float(parts[1]), float(parts[2]), float(parts[3])))
        elif parts[0] in ("o", "g"):
            current = " ".join(parts[1:]) or "default"
        elif parts[0] == "f":
            idx = []
            for tok in parts[1:]:
                i = int(tok.split("/")[0])
                idx.append(i - 1 if i > 0 else len(verts) + i)
            groups.setdefault(current, []).append(tuple(idx))
    out = []
    for name, faces in groups.items():
        used = sorted({v for f in faces for v in f})
        remap = {o: n for n, o in enumerate(used)}
        out.append(Mesh(name, [verts[i] for i in used], [tuple(remap[v] for v in f) for f in faces]))
    return out


# ── STL ─────────────────────────────────────────────────────────────────

def write_stl(path: str | Path, meshes: Sequence[Mesh], scale: float = 1.0, unit_mm: bool = True) -> Path:
    """Binary STL.  Slicers assume millimetres, so meters are converted
    (``unit_mm``) after applying the model ``scale`` (e.g. 0.05 = 1:20)."""
    k = scale * (1000.0 if unit_mm else 1.0)
    tris = []
    for m in meshes:
        for a, b, c in triangulate(m.faces):
            va, vb, vc = (tuple(x * k for x in m.verts[i]) for i in (a, b, c))
            tris.append((_normal(va, vb, vc), va, vb, vc))
    with open(path, "wb") as fh:
        fh.write(b"cgkit binary STL".ljust(80, b" "))
        fh.write(struct.pack("<I", len(tris)))
        for n, a, b, c in tris:
            fh.write(struct.pack("<12fH", *n, *a, *b, *c, 0))
    return Path(path)


def read_stl(path: str | Path, unit_scale: float = 0.001) -> Mesh:
    """Binary or ASCII STL -> one welded Mesh (welding restores topology).

    STL has no units; by convention the numbers are millimetres, so the
    default ``unit_scale`` converts them back to meters."""
    data = Path(path).read_bytes()
    raw: List[Tuple[float, float, float]] = []
    n = struct.unpack("<I", data[80:84])[0] if len(data) >= 84 else 0
    if len(data) == 84 + n * 50:
        for i in range(n):
            vals = struct.unpack("<12f", data[84 + i * 50: 84 + i * 50 + 48])
            raw += [tuple(vals[3:6]), tuple(vals[6:9]), tuple(vals[9:12])]  # type: ignore[list-item]
    else:
        for line in data.decode("utf-8", "replace").splitlines():
            t = line.split()
            if t and t[0] == "vertex":
                raw.append((float(t[1]), float(t[2]), float(t[3])))
    index: Dict[Tuple[int, int, int], int] = {}
    verts: List[Tuple[float, float, float]] = []
    faces = []
    for i in range(0, len(raw), 3):
        f = []
        for v in raw[i:i + 3]:
            key = tuple(round(c * 1e5) for c in v)
            if key not in index:
                index[key] = len(verts)
                verts.append(v)
            f.append(index[key])
        faces.append(tuple(f))
    verts = [(x * unit_scale, y * unit_scale, z * unit_scale) for x, y, z in verts]
    return Mesh(Path(path).stem, verts, faces)


# ── GLB ─────────────────────────────────────────────────────────────────

def write_glb(path: str | Path, assets: Sequence[Asset],
              role_materials: Dict[str, Dict[str, str]] | None = None) -> Path:
    """glTF 2.0 binary.  One node per part, flat-shaded (normals per face),
    PBR metallic-roughness materials from the presets."""
    role_materials = role_materials or {}
    bin_chunks: List[bytes] = []
    offset = 0
    gltf: dict = {"asset": {"version": "2.0", "generator": "cgkit"}, "scenes": [{"nodes": []}],
                  "scene": 0, "nodes": [], "meshes": [], "materials": [], "accessors": [],
                  "bufferViews": []}
    mat_index: Dict[str, int] = {}

    def add_view(data: bytes, target: int) -> int:
        nonlocal offset
        pad = (-len(data)) % 4
        bin_chunks.append(data + b"\x00" * pad)
        gltf["bufferViews"].append({"buffer": 0, "byteOffset": offset, "byteLength": len(data), "target": target})
        offset += len(data) + pad
        return len(gltf["bufferViews"]) - 1

    for a in assets:
        roles = role_materials.get(a.name) or _mats.DEFAULT_ROLES.get(a.category, {})
        for p in a.parts:
            preset = roles.get(p.role, "clay")
            if preset not in mat_index:
                m = _mats.PRESETS[preset]
                pbr = {"baseColorFactor": [*_mats.linear_rgb(m["base"]), 1.0],
                       "metallicFactor": m.get("metallic", 0.0), "roughnessFactor": m["roughness"]}
                entry: dict = {"name": preset, "pbrMetallicRoughness": pbr}
                if m.get("transmission"):
                    entry["extensions"] = {"KHR_materials_transmission": {"transmissionFactor": m["transmission"]}}
                    gltf.setdefault("extensionsUsed", []).append("KHR_materials_transmission")
                mat_index[preset] = len(gltf["materials"])
                gltf["materials"].append(entry)
            pos: List[float] = []
            nor: List[float] = []
            for ia, ib, ic in triangulate(p.faces):
                tri = [p.verts[i] for i in (ia, ib, ic)]
                yup = [(x, z, -y) for x, y, z in tri]
                n = _normal(*yup)
                for v in yup:
                    pos += v
                    nor += n
            count = len(pos) // 3
            xs, ys, zs = pos[0::3], pos[1::3], pos[2::3]
            pv = add_view(struct.pack(f"<{len(pos)}f", *pos), 34962)
            nv = add_view(struct.pack(f"<{len(nor)}f", *nor), 34962)
            gltf["accessors"].append({"bufferView": pv, "componentType": 5126, "count": count, "type": "VEC3",
                                      "min": [min(xs), min(ys), min(zs)], "max": [max(xs), max(ys), max(zs)]})
            gltf["accessors"].append({"bufferView": nv, "componentType": 5126, "count": count, "type": "VEC3"})
            gltf["meshes"].append({"name": f"{a.name}.{p.name}", "primitives": [{
                "attributes": {"POSITION": len(gltf["accessors"]) - 2, "NORMAL": len(gltf["accessors"]) - 1},
                "material": mat_index[preset]}]})
            gltf["nodes"].append({"name": f"{a.name}.{p.name}", "mesh": len(gltf["meshes"]) - 1})
            gltf["scenes"][0]["nodes"].append(len(gltf["nodes"]) - 1)
    if "extensionsUsed" in gltf:
        gltf["extensionsUsed"] = sorted(set(gltf["extensionsUsed"]))
    binary = b"".join(bin_chunks)
    gltf["buffers"] = [{"byteLength": len(binary)}]
    js = json.dumps(gltf, separators=(",", ":")).encode()
    js += b" " * ((-len(js)) % 4)
    total = 12 + 8 + len(js) + 8 + len(binary)
    with open(path, "wb") as fh:
        fh.write(struct.pack("<III", 0x46546C67, 2, total))
        fh.write(struct.pack("<II", len(js), 0x4E4F534A)); fh.write(js)
        fh.write(struct.pack("<II", len(binary), 0x004E4942)); fh.write(binary)
    return Path(path)
