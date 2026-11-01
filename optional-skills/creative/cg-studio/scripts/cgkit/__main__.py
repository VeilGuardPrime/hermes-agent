"""cgkit CLI.  Run from the skill's scripts/ directory:

    python -m cgkit standards [category]
    python -m cgkit targets
    python -m cgkit materials
    python -m cgkit build  spec.json  -o out/      # one asset
    python -m cgkit scene  scene.json -o out/      # room + furniture layout
    python -m cgkit audit  model.obj|model.stl [--target T] [--expect WxDxH] [--print-scale S]

Every build/scene/audit prints a JSON report and exits 1 when it contains an
error-severity issue, so a calling agent cannot miss a failed check.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import audit, furniture, io, layout, materials, standards, targets


def _load(path: str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _emit(report: dict) -> int:
    print(json.dumps(report, indent=2))
    return 0 if report.get("ok", True) else 1


def cmd_build(spec: dict, out: Path, strict: bool) -> dict:
    name = spec.get("name") or spec["asset"]
    asset, issues = furniture.build(spec["asset"], spec.get("params"), name, strict)
    roles = materials.resolve(asset.category, spec.get("materials"))
    tgt = spec.get("target")
    exp = {k: spec["expect"][k] for k in ("width", "depth", "height") if k in spec.get("expect", {})}
    rep = audit.audit_asset(asset, tgt, exp or None, spec.get("print_scale"),
                            materials=[roles.get(p.role, "clay") for p in asset.parts])
    rep["issues"] = [i.as_dict() for i in issues] + rep["issues"]
    rep["ok"] = not any(i["severity"] == "error" for i in rep["issues"])
    rep["params"] = asset.params
    rep["materials"] = roles
    out.mkdir(parents=True, exist_ok=True)
    files = []
    fmts = targets.get(tgt)["formats"] if tgt else ["glb", "obj"]
    if "glb" in fmts or not tgt:
        files.append(str(io.write_glb(out / f"{name}.glb", [asset], {name: roles})))
    files.append(str(io.write_obj(out / f"{name}.obj", [asset], {name: roles})))
    if tgt and "stl" in fmts:
        scale = rep.get("print_scale", 1.0)
        files.append(str(io.write_stl(out / f"{name}.stl", asset.parts, scale=scale)))
    rep["files"] = files
    (out / f"{name}.report.json").write_text(json.dumps(rep, indent=2), encoding="utf-8")
    return rep


def cmd_scene(scene: dict, out: Path, strict: bool) -> dict:
    placed, issues = layout.resolve(scene, strict)
    world = layout.scene_assets(scene, placed)
    name = scene.get("name", "scene")
    roles = {a.name: materials.resolve(a.category, None) for a in world}
    for p in placed:
        roles[p.asset.name] = materials.resolve(p.asset.category, p.spec.get("materials"))
    tgt = scene.get("target")
    all_issues = [i.as_dict() for i in issues]
    item_reports = []
    for a in world[1:]:
        r = audit.audit_asset(a, None)   # topology + ground contact, per placed item
        item_reports.append({"name": a.name, "tris": r["tris"], "dimensions_m": r["dimensions_m"]})
        all_issues += [dict(i, message=f"[{a.name}] {i['message']}") for i in r["issues"]]
    total_tris = sum(a.tri_count() for a in world)
    if tgt and total_tris > targets.get(tgt)["max_tris"] * max(1, len(placed)):
        all_issues.append({"severity": "warn", "code": "scene_budget",
                           "message": f"scene has {total_tris:,} tris for {len(placed)} items."})
    resolved = {"name": name, "room": scene["room"], "target": tgt, "items": [
        {"id": p.id, "asset": p.spec["asset"], "name": p.asset.name, "params": p.asset.params,
         "materials": roles[p.asset.name], "position": list(p.position), "rotation": p.rotation,
         "dimensions_m": list(p.size)} for p in placed]}
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{name}.resolved.json").write_text(json.dumps(resolved, indent=2), encoding="utf-8")
    files = [str(io.write_glb(out / f"{name}.glb", world, roles)),
             str(io.write_obj(out / f"{name}.obj", world, roles)),
             str(out / f"{name}.resolved.json")]
    rep = {"name": name, "items": item_reports, "total_tris": total_tris, "issues": all_issues,
           "ok": not any(i["severity"] == "error" for i in all_issues), "files": files,
           "placements": [{"id": i["id"], "position": [round(v, 3) for v in i["position"]],
                           "rotation": round(i["rotation"], 1)} for i in resolved["items"]]}
    (out / f"{name}.report.json").write_text(json.dumps(rep, indent=2), encoding="utf-8")
    return rep


def cmd_audit(path: str, target: str | None, expect: str | None, print_scale: float | None,
              grounded: bool, stl_mm: bool = True) -> dict:
    p = Path(path)
    if p.suffix.lower() == ".obj":
        parts = io.read_obj(p)
    elif p.suffix.lower() == ".stl":
        parts = [io.read_stl(p, 0.001 if stl_mm else 1.0)]
    else:
        raise SystemExit(f"audit reads .obj/.stl; for {p.suffix} use cg_blender.py audit")
    exp = None
    if expect:
        w, d, h = (float(v) for v in expect.lower().split("x"))
        exp = {"width": w, "depth": d, "height": h}
    return audit.audit_mesh_file_parts(parts, p.stem, target, exp, print_scale, grounded)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="cgkit", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("standards"); s.add_argument("category", nargs="?")
    sub.add_parser("targets")
    sub.add_parser("materials")
    sub.add_parser("assets")
    for n in ("build", "scene"):
        s = sub.add_parser(n); s.add_argument("spec"); s.add_argument("-o", "--out", default="out")
        s.add_argument("--strict", action="store_true", help="out-of-standard dimensions are errors")
    s = sub.add_parser("audit"); s.add_argument("file"); s.add_argument("--target")
    s.add_argument("--expect", help="WxDxH in meters, e.g. 1.6x0.9x0.75")
    s.add_argument("--print-scale", type=float)
    s.add_argument("--no-ground", action="store_true", help="skip the sits-on-floor check")
    s.add_argument("--stl-meters", action="store_true", help="STL numbers are meters, not mm")
    a = ap.parse_args(argv)

    if a.cmd == "standards":
        print(standards.describe(a.category), end="")
        return 0
    if a.cmd == "targets":
        print(targets.describe(), end="")
        return 0
    if a.cmd == "assets":
        for k, (_, cat, _) in sorted(furniture.GENERATORS.items()):
            print(f"{k:<14} standards: {cat}")
        return 0
    if a.cmd == "materials":
        for k, m in materials.PRESETS.items():
            warn = "; ".join(i.message for i in materials.check_pbr(k, m))
            print(f"{k:<14} {m['base']}  rough={m['roughness']:.2f} metal={m.get('metallic', 0):.0f}"
                  + (f"  !! {warn}" if warn else ""))
        return 0
    if a.cmd == "build":
        return _emit(cmd_build(_load(a.spec), Path(a.out), a.strict))
    if a.cmd == "scene":
        return _emit(cmd_scene(_load(a.spec), Path(a.out), a.strict))
    if a.cmd == "audit":
        return _emit(cmd_audit(a.file, a.target, a.expect, a.print_scale, not a.no_ground,
                               not a.stl_meters))
    return 2


if __name__ == "__main__":
    sys.exit(main())
