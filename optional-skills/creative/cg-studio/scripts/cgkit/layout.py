"""Scene layout: a JSON description -> placed assets + an interior-design check.

Why a layout file instead of "place the sofa somewhere nice": the file is the
single source of truth.  Re-running it rebuilds the identical scene; editing
one line moves one object; and every rule a designer applies (walkways, door
swing, viewing distance, chair/table heights) is checked mechanically.

Coordinates: room interior spans x 0..width, y 0..depth (meters), z up.
Walls: south (y=0), north (y=depth), west (x=0), east (x=width).
An item's front is its local -Y; ``rotation`` (degrees CCW) turns it.

Item fields:
  id, asset, params, name, materials        - what to build
  position [x, y]                           - footprint centre
  rotation <deg> | "face:<id>"              - orientation
  against "north|south|east|west"           - back flush to that wall
                                              (sets rotation; keeps the
                                              along-wall coordinate)
  gap <m>                                   - distance from wall (default 0.01)
  clearance <m>                             - override front clearance
Scene fields: room {width, depth, height, doors[], windows[]},
  constraints [{type: distance|faces, a, b, min, max, tolerance_deg}]
"""
from __future__ import annotations

import math
from typing import Dict, List, Tuple

from . import furniture, standards
from .mesh import Asset
from .standards import Issue

Pt = Tuple[float, float]

_WALL_ROT = {"north": 0.0, "south": 180.0, "east": 270.0, "west": 90.0}


def front_vector(rotation_deg: float) -> Pt:
    a = math.radians(rotation_deg)
    return (math.sin(a), -math.cos(a))


def rect_corners(center: Pt, half: Pt, rotation_deg: float) -> List[Pt]:
    a = math.radians(rotation_deg)
    c, s = math.cos(a), math.sin(a)
    out = []
    for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
        x, y = sx * half[0], sy * half[1]
        out.append((center[0] + x * c - y * s, center[1] + x * s + y * c))
    return out


def _axes(poly: List[Pt]) -> List[Pt]:
    out = []
    for i in range(len(poly)):
        x0, y0 = poly[i]
        x1, y1 = poly[(i + 1) % len(poly)]
        out.append((-(y1 - y0), x1 - x0))
    return out


def overlap_depth(p: List[Pt], q: List[Pt]) -> float:
    """Separating-axis test for convex polygons.  Returns penetration depth
    (meters along the best axis); <= 0 means they do not overlap."""
    best = math.inf
    for ax, ay in _axes(p) + _axes(q):
        n = math.hypot(ax, ay)
        if n < 1e-12:
            continue
        ax, ay = ax / n, ay / n
        pp = [x * ax + y * ay for x, y in p]
        qq = [x * ax + y * ay for x, y in q]
        d = min(max(pp), max(qq)) - max(min(pp), min(qq))
        if d <= 0:
            return d
        best = min(best, d)
    return best


class Placed:
    def __init__(self, spec: dict, asset: Asset, issues: List[Issue]):
        self.spec = spec
        self.id: str = spec["id"]
        self.asset = asset
        self.issues = issues
        w, d, h = asset.dimensions()
        self.size = (w, d, h)
        self.position: Pt = tuple(spec.get("position", (0.0, 0.0)))  # type: ignore[assignment]
        self.rotation: float = 0.0

    def footprint(self) -> List[Pt]:
        return rect_corners(self.position, (self.size[0] / 2, self.size[1] / 2), self.rotation)

    def clearance_zone(self, depth: float) -> List[Pt]:
        fx, fy = front_vector(self.rotation)
        off = self.size[1] / 2 + depth / 2
        c = (self.position[0] + fx * off, self.position[1] + fy * off)
        return rect_corners(c, (self.size[0] / 2, depth / 2), self.rotation)

    def top(self) -> float:
        return self.size[2]


def _door_zone(room: dict, door: dict) -> List[Pt]:
    """Square swing zone (door width x door width) inside the room."""
    W, D = room["width"], room["depth"]
    dw, c = door["width"], door["center"]
    r = dw / 2
    if door["wall"] == "south":
        return rect_corners((c, r), (r, r), 0)
    if door["wall"] == "north":
        return rect_corners((c, D - r), (r, r), 0)
    if door["wall"] == "west":
        return rect_corners((r, c), (r, r), 0)
    return rect_corners((W - r, c), (r, r), 0)


def resolve(scene: dict, strict: bool = False) -> Tuple[List[Placed], List[Issue]]:
    room = scene["room"]
    W, D = room["width"], room["depth"]
    issues: List[Issue] = []
    placed: Dict[str, Placed] = {}
    order: List[Placed] = []
    for spec in scene.get("items", []):
        if spec["id"] in placed:
            raise ValueError(f"duplicate item id {spec['id']!r}")
        asset, iss = furniture.build(spec["asset"], spec.get("params"), spec.get("name", spec["id"]), strict)
        for i in iss:
            i.message = f"[{spec['id']}] {i.message}"
        issues += iss
        p = Placed(spec, asset, iss)
        placed[p.id] = p
        order.append(p)

    # pass 1: wall snapping + numeric rotations
    for p in order:
        rot = p.spec.get("rotation", 0.0)
        wall = p.spec.get("against")
        gap = p.spec.get("gap", 0.01)
        if wall:
            if wall not in _WALL_ROT:
                raise ValueError(f"[{p.id}] against must be one of {list(_WALL_ROT)}")
            p.rotation = _WALL_ROT[wall]
            x, y = p.position
            half_d = p.size[1] / 2 + gap
            if wall == "north":
                y = D - half_d
            elif wall == "south":
                y = half_d
            elif wall == "east":
                x = W - half_d
            else:
                x = half_d
            p.position = (x, y)
        elif isinstance(rot, (int, float)):
            p.rotation = float(rot)
    # pass 2: "face:<id>" rotations (targets are now positioned)
    for p in order:
        rot = p.spec.get("rotation")
        if isinstance(rot, str) and rot.startswith("face:"):
            tgt = placed.get(rot[5:])
            if tgt is None:
                raise ValueError(f"[{p.id}] faces unknown item {rot[5:]!r}")
            dx, dy = tgt.position[0] - p.position[0], tgt.position[1] - p.position[1]
            p.rotation = math.degrees(math.atan2(dx, -dy))

    # checks: inside room
    for p in order:
        xs, ys = zip(*p.footprint())
        if min(xs) < -1e-6 or min(ys) < -1e-6 or max(xs) > W + 1e-6 or max(ys) > D + 1e-6:
            issues.append(Issue("error", "outside_room", f"[{p.id}] footprint crosses a wall."))
        if room.get("height") and p.top() > room["height"]:
            issues.append(Issue("error", "too_tall", f"[{p.id}] is taller than the ceiling."))

    # checks: collisions (furniture is allowed to tuck: chairs under tables)
    tuck = {("dining_chair", "dining_table"), ("dining_chair", "desk"), ("stool", "cabinet"),
            ("dining_chair", "coffee_table")}
    for i, a in enumerate(order):
        for b in order[i + 1:]:
            pair = (a.asset.category, b.asset.category)
            if pair in tuck or pair[::-1] in tuck:
                continue
            depth = overlap_depth(a.footprint(), b.footprint())
            if depth > 0.005:
                issues.append(Issue("error", "collision", f"[{a.id}] overlaps [{b.id}] by {depth*100:.1f} cm."))

    # checks: front clearance (walkable space in front of the item)
    for p in order:
        std = standards.STANDARDS.get(p.asset.category, {})
        need = p.spec.get("clearance", std.get("clearance_front", 0.0))
        if not need:
            continue
        zone = p.clearance_zone(need)
        xs, ys = zip(*zone)
        if min(xs) < -1e-6 or min(ys) < -1e-6 or max(xs) > W + 1e-6 or max(ys) > D + 1e-6:
            issues.append(Issue("warn", "clearance_wall",
                                f"[{p.id}] needs {need*100:.0f} cm in front but a wall is closer."))
        for q in order:
            if q is p:
                continue
            pair = (p.asset.category, q.asset.category)
            if pair in tuck or pair[::-1] in tuck:
                continue
            if overlap_depth(zone, q.footprint()) > 0.02:
                issues.append(Issue("warn", "clearance_blocked",
                                    f"[{q.id}] blocks the {need*100:.0f} cm front clearance of [{p.id}]."))

    # checks: door swings stay clear
    for k, door in enumerate(room.get("doors", [])):
        z = _door_zone(room, door)
        for p in order:
            if overlap_depth(z, p.footprint()) > 0.005:
                issues.append(Issue("error", "door_blocked", f"[{p.id}] blocks door #{k} swing on the {door['wall']} wall."))

    # checks: ergonomic pairings (chair next to table -> height difference)
    for a in order:
        for b in order:
            key = (a.asset.category, b.asset.category)
            if key not in standards.PAIRINGS:
                continue
            dist = math.dist(a.position, b.position)
            if dist > max(a.size[0], a.size[1]) / 2 + 0.8:
                continue
            lo, hi, label = standards.PAIRINGS[key]
            diff = a.top() - b.asset.params.get("seat_height", 0)
            if not lo <= diff <= hi:
                issues.append(Issue("warn", "ergonomics",
                                    f"[{a.id}]/[{b.id}] {label} = {diff*100:.1f} cm (want {lo*100:.0f}-{hi*100:.0f})."))

    # explicit constraints
    for c in scene.get("constraints", []):
        a, b = placed.get(c["a"]), placed.get(c["b"])
        if a is None or b is None:
            issues.append(Issue("error", "bad_constraint", f"constraint refers to unknown id: {c}"))
            continue
        dist = math.dist(a.position, b.position)
        if c["type"] == "distance":
            if dist < c.get("min", 0) or dist > c.get("max", math.inf):
                issues.append(Issue("error", "constraint_distance",
                                    f"[{a.id}]-[{b.id}] distance {dist:.2f} m not in "
                                    f"{c.get('min', 0)}-{c.get('max', 'inf')} m."))
        elif c["type"] == "faces":
            fx, fy = front_vector(a.rotation)
            dx, dy = b.position[0] - a.position[0], b.position[1] - a.position[1]
            ang = math.degrees(math.acos(max(-1.0, min(1.0, (fx * dx + fy * dy) / max(dist, 1e-9)))))
            if ang > c.get("tolerance_deg", 15):
                issues.append(Issue("error", "constraint_faces", f"[{a.id}] is {ang:.0f} deg off facing [{b.id}]."))
        else:
            issues.append(Issue("error", "bad_constraint", f"unknown constraint type {c['type']!r}"))
    return order, issues


def scene_assets(scene: dict, placed: List[Placed]) -> List[Asset]:
    """World-space assets: the room shell first, then every placed item."""
    room = scene["room"]
    openings = [dict(o, bottom=0.0, top=o.get("height", 2.03)) for o in room.get("doors", [])]
    openings += [dict(o, bottom=o.get("sill", 0.9), top=o.get("sill", 0.9) + o.get("height", 1.2))
                 for o in room.get("windows", [])]
    out = [Asset("room", "room", furniture.room(room["width"], room["depth"], room.get("height", 2.5),
                                               room.get("wall", 0.12), openings=openings,
                                               ceiling=room.get("ceiling", True)))]
    for p in placed:
        out.append(p.asset.transformed(p.rotation, (p.position[0], p.position[1], 0.0)))
    return out
