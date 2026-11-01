"""Mesh audit — the "measure twice" step.

The agent must never declare a model done on vibes.  ``audit_asset`` returns
numbers (dimensions, triangle count, ground contact) and topology facts
(holes, non-manifold edges, flipped faces, inside-out shells) and compares
them with the requested spec and the output target.

Topology checks work per shell on the half-edge principle: in a closed,
consistently wound surface every directed edge (a->b) appears exactly once
and its twin (b->a) appears exactly once.
  * edge used once overall          -> boundary / hole
  * edge used > 2 times             -> non-manifold (fins, T-junctions)
  * same directed edge twice        -> neighbouring faces wound oppositely
  * negative signed volume          -> whole shell inside-out
"""
from __future__ import annotations

from collections import Counter
from typing import Dict, Iterable, List, Sequence, Tuple

from . import targets as _targets
from .mesh import Asset, Mesh, Vec3, triangulate
from .standards import Issue

TOL = 1e-4  # 0.1 mm


def topology(mesh: Mesh) -> dict:
    directed: Counter = Counter()
    undirected: Counter = Counter()
    for f in mesh.faces:
        for i in range(len(f)):
            a, b = f[i], f[(i + 1) % len(f)]
            directed[(a, b)] += 1
            undirected[(min(a, b), max(a, b))] += 1
    boundary = sum(1 for c in undirected.values() if c == 1)
    nonmanifold = sum(1 for c in undirected.values() if c > 2)
    flipped = sum(1 for c in directed.values() if c > 1)
    degenerate = 0
    for f in mesh.faces:
        # Newell's method: polygon area vector, robust for concave n-gons and
        # collinear vertices (boolean output has both) — a fan split is not.
        nx = ny = nz = 0.0
        for i in range(len(f)):
            x0, y0, z0 = mesh.verts[f[i]]
            x1, y1, z1 = mesh.verts[f[(i + 1) % len(f)]]
            nx += (y0 - y1) * (z0 + z1)
            ny += (z0 - z1) * (x0 + x1)
            nz += (x0 - x1) * (y0 + y1)
        if (nx * nx + ny * ny + nz * nz) ** 0.5 < 1e-10:
            degenerate += 1
    vol = 0.0
    for a, b, c in triangulate(mesh.faces):
        va, vb, vc = mesh.verts[a], mesh.verts[b], mesh.verts[c]
        vol += (va[0] * (vb[1] * vc[2] - vb[2] * vc[1])
                - va[1] * (vb[0] * vc[2] - vb[2] * vc[0])
                + va[2] * (vb[0] * vc[1] - vb[1] * vc[0])) / 6.0
    closed = boundary == 0 and nonmanifold == 0
    return {
        "boundary_edges": boundary, "nonmanifold_edges": nonmanifold,
        "flipped_edges": flipped, "degenerate_faces": degenerate,
        "volume_m3": vol, "watertight": closed and flipped == 0,
        "inside_out": closed and flipped == 0 and vol < 0,
    }


def split_shells(mesh: Mesh) -> List[Mesh]:
    """Connected components by shared vertices (for imported, merged meshes)."""
    parent = list(range(len(mesh.verts)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for f in mesh.faces:
        r0 = find(f[0])
        for v in f[1:]:
            r = find(v)
            if r != r0:
                parent[r] = r0
    groups: Dict[int, List[Tuple[int, ...]]] = {}
    for f in mesh.faces:
        groups.setdefault(find(f[0]), []).append(f)
    shells = []
    for k, faces in enumerate(groups.values()):
        used = sorted({v for f in faces for v in f})
        remap = {old: new for new, old in enumerate(used)}
        shells.append(Mesh(f"{mesh.name}.{k}", [mesh.verts[i] for i in used],
                           [tuple(remap[v] for v in f) for f in faces], mesh.role, None))
    return shells


def weld(mesh: Mesh, tol: float = 1e-6) -> Mesh:
    """Merge vertices at the same position.  Exporters split vertices along
    flat-shading and UV seams (glTF/FBX store per-vertex normals/UVs), which
    makes a closed surface look like hundreds of open faces until welded."""
    index: Dict[Tuple[int, int, int], int] = {}
    verts: List[Vec3] = []
    remap: List[int] = []
    for v in mesh.verts:
        key = (round(v[0] / tol), round(v[1] / tol), round(v[2] / tol))
        if key not in index:
            index[key] = len(verts)
            verts.append(v)
        remap.append(index[key])
    faces = []
    for f in mesh.faces:
        nf = tuple(remap[i] for i in f)
        dedup = tuple(v for i, v in enumerate(nf) if v != nf[i - 1])
        if len(dedup) >= 3:
            faces.append(dedup)
    return Mesh(mesh.name, verts, faces, mesh.role, mesh.min_thickness)


def _group(issues: List[Issue], limit: int = 4) -> List[Issue]:
    """Keep the first few of each issue code, then one summary line."""
    seen: Dict[str, int] = {}
    out: List[Issue] = []
    for i in issues:
        seen[i.code] = seen.get(i.code, 0) + 1
        if seen[i.code] <= limit:
            out.append(i)
    for code, n in seen.items():
        if n > limit:
            sev = next(i.severity for i in issues if i.code == code)
            out.append(Issue(sev, code, f"... and {n - limit} more '{code}' issues ({n} total)."))
    return out


def audit_asset(asset: Asset, target: str | None = None, expect: Dict[str, float] | None = None,
                print_scale: float | None = None, grounded: bool = True,
                materials: Iterable[str] = ()) -> dict:
    """Full report.  ``expect`` = {"width": m, "depth": m, "height": m}."""
    issues: List[Issue] = []
    w, d, h = asset.dimensions()
    lo, _ = asset.bbox()
    shells: List[dict] = []
    for p in asset.parts:
        t = topology(p)
        t["name"] = p.name
        shells.append(t)
        if t["boundary_edges"]:
            issues.append(Issue("warn", "open_shell", f"{p.name}: {t['boundary_edges']} boundary edges (hole)."))
        if t["nonmanifold_edges"]:
            issues.append(Issue("error", "nonmanifold", f"{p.name}: {t['nonmanifold_edges']} non-manifold edges."))
        if t["flipped_edges"]:
            issues.append(Issue("error", "flipped_normals", f"{p.name}: inconsistent face winding."))
        if t["inside_out"]:
            issues.append(Issue("error", "inside_out", f"{p.name}: shell is inside-out (normals point in)."))
        if t["degenerate_faces"]:
            issues.append(Issue("warn", "degenerate", f"{p.name}: {t['degenerate_faces']} zero-area faces."))

    if grounded:
        if lo[2] < -TOL:
            issues.append(Issue("error", "below_floor", f"lowest point z={lo[2]*1000:.1f} mm is below the floor."))
        elif lo[2] > TOL:
            issues.append(Issue("warn", "floating", f"lowest point z={lo[2]*1000:.1f} mm — object floats."))

    for key, got in (("width", w), ("depth", d), ("height", h)):
        if expect and key in expect:
            want = expect[key]
            if abs(got - want) > max(TOL, want * 0.002):
                issues.append(Issue("error", "dimension_mismatch",
                                    f"{key}: built {got*100:.2f} cm, spec {want*100:.2f} cm."))

    tris = asset.tri_count()
    report: dict = {
        "name": asset.name, "category": asset.category,
        "dimensions_m": {"width": round(w, 5), "depth": round(d, 5), "height": round(h, 5)},
        "tris": tris, "parts": len(asset.parts), "shells": shells,
    }

    if target:
        t = _targets.get(target)
        report["target"] = target
        if tris > t["max_tris"]:
            issues.append(Issue("error", "over_budget", f"{tris:,} tris > {target} budget {t['max_tris']:,}."))
        mats = sorted(set(materials))
        if mats and len(mats) > t["max_materials"]:
            issues.append(Issue("warn", "too_many_materials",
                                f"{len(mats)} materials > {t['max_materials']} for {target}; "
                                "merge into an atlas/trim sheet."))
        if t["require_manifold"]:
            bad = [s["name"] for s in shells if not s["watertight"]]
            if bad:
                issues.append(Issue("error", "not_watertight", f"not watertight: {', '.join(bad[:8])}."))
            if len(asset.parts) > 1:
                issues.append(Issue("warn", "multi_shell",
                                    f"{len(asset.parts)} separate shells; touching parts become "
                                    "non-manifold in STL. Union them first (cg_blender.py build "
                                    "does this for print targets)."))
        if "min_wall_mm" in t:
            scale = print_scale if print_scale is not None else t["default_scale"]
            report["print_scale"] = scale
            report["printed_size_mm"] = [round(v * scale * 1000, 2) for v in (w, d, h)]
            thin = [(p.name, p.min_thickness * scale * 1000) for p in asset.parts
                    if p.min_thickness is not None and p.min_thickness * scale * 1000 < t["min_wall_mm"]]
            for name, mm in thin[:12]:
                issues.append(Issue("error", "too_thin",
                                    f"{name}: {mm:.2f} mm at scale {scale} < {t['min_wall_mm']} mm min wall."))
            if thin:
                need = max(t["min_wall_mm"] / (mm / scale) for _, mm in thin)
                issues.append(Issue("info", "scale_hint",
                                    f"thin parts print at scale >= {need:.3f}, or thicken them."))
            bv = t["build_volume_m"]
            dims = sorted((w * scale, d * scale, h * scale))
            if any(a > b for a, b in zip(dims, sorted(bv))):
                issues.append(Issue("error", "exceeds_build_volume",
                                    f"printed size {report['printed_size_mm']} mm exceeds build volume."))

    report["issues"] = [i.as_dict() for i in _group(issues)]
    report["ok"] = not any(i.severity == "error" for i in issues)
    return report


def audit_mesh_file_parts(parts: Sequence[Mesh], name: str, target: str | None = None,
                          expect: Dict[str, float] | None = None, print_scale: float | None = None,
                          grounded: bool = True) -> dict:
    """Audit arbitrary (e.g. imported / AI-generated) geometry: weld seam
    vertices, then split into connected shells, since loaders merge them."""
    shells: List[Mesh] = []
    for p in parts:
        shells.extend(split_shells(weld(p)))
    return audit_asset(Asset(name, "imported", shells), target, expect, print_scale, grounded)
