"""Pure-Python mesh primitives — the geometry layer every other module builds on.

Conventions (identical to Blender, so nothing needs converting):
  * Units are METERS.
  * Z is up.  An asset's origin sits at floor level, centred in X/Y.
  * "Front" of an asset is local -Y (Blender's Front view looks along +Y).
  * Faces are wound counter-clockwise seen from outside, so normals point out.

Every primitive is a closed, consistently-wound shell.  Keeping that
invariant at the primitive level is what makes the audit (manifold, winding,
volume) meaningful for everything assembled from them.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Iterable, List, Sequence, Tuple

Vec3 = Tuple[float, float, float]
Face = Tuple[int, ...]


@dataclass
class Mesh:
    """One shell (part) of an asset.

    ``role`` drives material assignment (``"top"``, ``"leg"``, ``"cushion"``…)
    ``min_thickness`` is the thinnest real-world dimension of the part, in
    meters — known exactly for generated parts, used by the 3D-print check.
    """

    name: str
    verts: List[Vec3]
    faces: List[Face]
    role: str = "body"
    min_thickness: float | None = None

    # ── metrics ────────────────────────────────────────────────────────
    def tri_count(self) -> int:
        return sum(len(f) - 2 for f in self.faces)

    def bbox(self) -> Tuple[Vec3, Vec3]:
        xs, ys, zs = zip(*self.verts)
        return (min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs))

    # ── transforms (return new meshes; primitives stay immutable-ish) ──
    def translated(self, d: Vec3) -> "Mesh":
        dx, dy, dz = d
        return Mesh(self.name, [(x + dx, y + dy, z + dz) for x, y, z in self.verts],
                    list(self.faces), self.role, self.min_thickness)

    def rotated_z(self, degrees: float) -> "Mesh":
        """Rotate counter-clockwise about the Z axis through the origin."""
        a = math.radians(degrees)
        c, s = math.cos(a), math.sin(a)
        return Mesh(self.name, [(x * c - y * s, x * s + y * c, z) for x, y, z in self.verts],
                    list(self.faces), self.role, self.min_thickness)

    def scaled(self, k: float) -> "Mesh":
        t = None if self.min_thickness is None else self.min_thickness * k
        return Mesh(self.name, [(x * k, y * k, z * k) for x, y, z in self.verts],
                    list(self.faces), self.role, t)


@dataclass
class Asset:
    """A named collection of parts plus the parameters that produced it."""

    name: str
    category: str
    parts: List[Mesh] = field(default_factory=list)
    params: dict = field(default_factory=dict)

    def bbox(self) -> Tuple[Vec3, Vec3]:
        los, his = zip(*(p.bbox() for p in self.parts))
        return (tuple(min(v[i] for v in los) for i in range(3)),  # type: ignore[return-value]
                tuple(max(v[i] for v in his) for i in range(3)))

    def dimensions(self) -> Vec3:
        lo, hi = self.bbox()
        return (hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2])

    def tri_count(self) -> int:
        return sum(p.tri_count() for p in self.parts)

    def transformed(self, rotation_deg: float, offset: Vec3) -> "Asset":
        parts = [p.rotated_z(rotation_deg).translated(offset) for p in self.parts]
        return Asset(self.name, self.category, parts, dict(self.params))


# ── primitives ──────────────────────────────────────────────────────────

def box(name: str, size: Vec3, center: Vec3 = (0.0, 0.0, 0.0), role: str = "body") -> Mesh:
    """Axis-aligned closed box: 8 verts, 6 quads (12 tris)."""
    sx, sy, sz = size
    if min(size) <= 0:
        raise ValueError(f"box {name!r} has non-positive size {size}")
    cx, cy, cz = center
    hx, hy, hz = sx / 2, sy / 2, sz / 2
    v = [
        (cx - hx, cy - hy, cz - hz), (cx + hx, cy - hy, cz - hz),
        (cx + hx, cy + hy, cz - hz), (cx - hx, cy + hy, cz - hz),
        (cx - hx, cy - hy, cz + hz), (cx + hx, cy - hy, cz + hz),
        (cx + hx, cy + hy, cz + hz), (cx - hx, cy + hy, cz + hz),
    ]
    f = [
        (0, 3, 2, 1),  # bottom  (-Z)
        (4, 5, 6, 7),  # top     (+Z)
        (0, 1, 5, 4),  # front   (-Y)
        (2, 3, 7, 6),  # back    (+Y)
        (1, 2, 6, 5),  # right   (+X)
        (3, 0, 4, 7),  # left    (-X)
    ]
    return Mesh(name, v, f, role, min(size))


def box_from_bounds(name: str, lo: Vec3, hi: Vec3, role: str = "body") -> Mesh:
    """Box spanning two corners — the least error-prone way to place parts
    flush against each other (no centre/half-size arithmetic at call sites)."""
    size = (hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2])
    center = ((hi[0] + lo[0]) / 2, (hi[1] + lo[1]) / 2, (hi[2] + lo[2]) / 2)
    return box(name, size, center, role)


def cylinder(name: str, radius: float, height: float, base_center: Vec3 = (0.0, 0.0, 0.0),
             segments: int = 16, role: str = "body", radius_top: float | None = None) -> Mesh:
    """Closed Z-aligned cylinder (or frustum when ``radius_top`` differs).

    Caps are single n-gons; ``tri_count`` accounts for them correctly.
    """
    if segments < 3:
        raise ValueError("cylinder needs >= 3 segments")
    if radius <= 0 or height <= 0:
        raise ValueError(f"cylinder {name!r} needs positive radius/height")
    rt = radius if radius_top is None else radius_top
    if rt <= 0:
        raise ValueError(f"cylinder {name!r} needs positive top radius")
    bx, by, bz = base_center
    verts: List[Vec3] = []
    for i in range(segments):
        a = 2 * math.pi * i / segments
        verts.append((bx + radius * math.cos(a), by + radius * math.sin(a), bz))
    for i in range(segments):
        a = 2 * math.pi * i / segments
        verts.append((bx + rt * math.cos(a), by + rt * math.sin(a), bz + height))
    n = segments
    faces: List[Face] = [tuple(reversed(range(n))),            # bottom, faces -Z
                         tuple(range(n, 2 * n))]                # top, faces +Z
    for i in range(n):
        j = (i + 1) % n
        faces.append((i, j, n + j, n + i))
    return Mesh(name, verts, faces, role, min(2 * min(radius, rt), height))


def merge(name: str, parts: Sequence[Mesh], role: str = "body") -> Mesh:
    """Concatenate shells into one mesh (no boolean union — shells stay separate)."""
    verts: List[Vec3] = []
    faces: List[Face] = []
    for p in parts:
        base = len(verts)
        verts.extend(p.verts)
        faces.extend(tuple(i + base for i in f) for f in p.faces)
    thick = [p.min_thickness for p in parts if p.min_thickness is not None]
    return Mesh(name, verts, faces, role, min(thick) if thick else None)


def triangulate(faces: Iterable[Face]) -> List[Tuple[int, int, int]]:
    """Fan-triangulate convex polygons (all generated faces are convex)."""
    out: List[Tuple[int, int, int]] = []
    for f in faces:
        for i in range(1, len(f) - 1):
            out.append((f[0], f[i], f[i + 1]))
    return out
