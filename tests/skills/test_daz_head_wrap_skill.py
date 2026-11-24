"""Behaviour tests for the daz-head-wrap skill's pure-numpy core and OBJ I/O.

Synthetic stand-ins: a connected "G9" body (torso->neck->head lathe) plus a
disconnected interior shell (mouth bag), and a "FaceBuilder" head with a
different topology placed in its own frame.  Contracts: body never moves,
transferred head lands on the new FB surface, features move the right way,
morph OBJ keeps everything but head vertex lines byte-identical.
"""
from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest
import yaml

np = pytest.importorskip("numpy")

SKILL_DIR = Path(__file__).resolve().parents[2] / "optional-skills" / "creative" / "daz-head-wrap"


def _load(name):
    """Load a pure-numpy module straight from its file: the add-on package's
    __init__ imports bpy, which only exists inside Blender."""
    path = SKILL_DIR / "scripts" / "g9_head_wrap" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"g9_head_wrap_{name}", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


core = _load("core")
objio = _load("objio")


# ── synthetic meshes ────────────────────────────────────────────────────

def _lathe(profile, seg):
    V, F, rings = [], [], []
    for r, z in profile:
        if r == 0:
            rings.append([len(V)]); V.append((0, 0, z))
        else:
            rings.append(list(range(len(V), len(V) + seg)))
            V += [(r * np.cos(2 * np.pi * k / seg), r * np.sin(2 * np.pi * k / seg), z) for k in range(seg)]
    for lo, hi in zip(rings, rings[1:]):
        for k in range(seg):
            if len(lo) == 1:
                F.append((lo[0], hi[(k + 1) % seg], hi[k]))
            elif len(hi) == 1:
                F.append((lo[k], lo[(k + 1) % seg], hi[0]))
            else:
                F.append((lo[k], lo[(k + 1) % seg], hi[(k + 1) % seg], hi[k]))
    return np.array(V, float), F


def _sphere(r, nu, nv, c=(0, 0, 0)):
    prof = [(0, -r)] + [(r * np.sin(np.pi * i / nv), -r * np.cos(np.pi * i / nv)) for i in range(1, nv)] + [(0, r)]
    V, F = _lathe(prof, nu)
    return V + np.array(c), F


HC, HR = 1.60, 0.11
DIRS = {"nose_tip": (0, -1, 0), "chin": (0, -0.55, -0.83), "eye_outer_L": (0.6, -0.7, 0.38),
        "eye_outer_R": (-0.6, -0.7, 0.38), "eye_inner_L": (0.25, -0.92, 0.3), "eye_inner_R": (-0.25, -0.92, 0.3),
        "mouth_L": (0.35, -0.85, -0.38), "mouth_R": (-0.35, -0.85, -0.38), "ear_L": (1, 0, 0),
        "ear_R": (-1, 0, 0), "head_top": (0, 0, 1), "head_back": (0, 1, 0)}


def _rotz(a):
    c, s = np.cos(a), np.sin(a)
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])


def _pick(V, centre, r, n=None):
    cand = V if n is None else V[:n]
    out = []
    for name in core.LANDMARKS:
        d = np.array(DIRS[name], float); d /= np.linalg.norm(d)
        out.append(int(np.linalg.norm(cand - (np.array(centre) + r * d), axis=1).argmin()))
    return np.array(out)


def _bump(V):
    u = V / np.linalg.norm(V, axis=1, keepdims=True)
    b = lambda d, a, w: a * np.exp(-((1 - u @ (np.array(d) / np.linalg.norm(d))) / w))
    return V * (1 + b((0, -1, 0), 0.18, 0.02) + b((1, 0, 0), 0.08, 0.03) + b((-1, 0, 0), 0.08, 0.03)
                + b((0, 1, 0.3), 0.10, 0.15))[:, None]


@pytest.fixture(scope="module")
def rig():
    prof = [(0, 1.0), (0.15, 1.0), (0.16, 1.3), (0.06, 1.46), (0.055, 1.49)]
    for i in range(1, 20):
        th = np.pi * i / 20
        z = HC - HR * np.cos(th)
        if z > 1.50:
            prof.append((HR * np.sin(th), z))
    prof.append((0, HC + HR))
    G, GF = _lathe(prof, 24)
    n_body = len(G)
    mb, mf = _sphere(0.018, 8, 6, (0, -0.05, 1.575))
    GF = GF + [tuple(i + n_body for i in f) for f in mf]
    G = np.vstack([G, mb])
    FB, FF = _sphere(0.105, 16, 12)
    neutral = FB @ _rotz(0.4).T + np.array([1.0, 2.0, 0.3])
    cal = core.calibrate(neutral, FF, G, GF, _pick(FB, (0, 0, 0), 0.105), _pick(G, (0, 0, HC), HR, n_body),
                         outer=15)
    return {"G": G, "GF": GF, "n_body": n_body, "FB": FB, "FF": FF, "cal": cal}


# ── geometry primitives ─────────────────────────────────────────────────

def test_umeyama_recovers_similarity() -> None:
    rng = np.random.default_rng(0)
    X = rng.normal(size=(50, 3))
    s, R, t = 1.7, _rotz(0.9), np.array([3.0, -2.0, 0.5])
    s2, R2, t2 = core.umeyama(X, s * X @ R.T + t)
    assert abs(s2 - s) < 1e-9 and np.allclose(R2, R) and np.allclose(t2, t)


def test_closest_point_never_beaten_by_samples() -> None:
    rng = np.random.default_rng(1)
    A, B, C = (rng.normal(size=3) for _ in range(3))
    u, v = rng.random((2, 4000))
    m = u + v > 1; u[m], v[m] = 1 - u[m], 1 - v[m]
    S = A + u[:, None] * (B - A) + v[:, None] * (C - A)
    for P in rng.normal(size=(20, 3)) * 2:
        q = core.closest_on_triangles(P[None], A[None], B[None], C[None])[0]
        assert np.linalg.norm(q - P) <= np.linalg.norm(S - P, axis=1).min() + 1e-9


# ── calibration + transfer contracts ────────────────────────────────────

def test_calibration_pins_most_of_the_head(rig) -> None:
    cal = rig["cal"]
    assert len(cal["bind_idx"]) / (cal["g9_weight"] > 0).sum() > 0.75
    assert float(cal["fit_residual"]) / float(cal["head_height"]) < 0.01


def test_transfer_moves_head_not_body_and_hits_new_surface(rig) -> None:
    cal, G, n = rig["cal"], rig["G"], rig["n_body"]
    Y = _bump(rig["FB"]) @ _rotz(-0.3).T + np.array([-3.0, 1.0, 0.5])     # new head, new placement
    new, st = core.transfer(cal, Y)
    w = cal["g9_weight"]
    assert st["body_moved"] == 0 and np.allclose(new[w == 0], G[w == 0])
    Ya = core.apply_sim(core.umeyama(Y, cal["fb_neutral"]), Y)
    Yg = core.apply_sim((float(cal["sim_s"]), cal["sim_R"], cal["sim_t"]), Ya)
    head = np.nonzero(w[:n] > 0.99)[0]
    _, _, d = core.make_nearest(Yg, cal["fb_tris"])(new[head])
    assert np.median(d) < 0.01 * float(cal["head_height"])
    hv = np.nonzero(G[:n, 2] > 1.55)[0]
    nose = hv[G[hv, 1].argmin()]
    mv = new[nose] - G[nose]
    assert mv[1] < -0.005 and abs(mv[0]) < 0.3 * abs(mv[1])          # forward, not sideways
    mb = np.arange(n, len(G))                                          # interior shell follows
    assert np.linalg.norm(new[mb] - G[mb], axis=1).max() > 0


def test_transferring_the_neutral_gives_its_shape(rig) -> None:
    """Transfer is absolute (likeness): G9 takes the FaceBuilder surface, so
    the neutral head itself lands G9's head ON the neutral, closer than before."""
    cal, n = rig["cal"], rig["n_body"]
    G0, H, w = cal["g9_base"], float(cal["head_height"]), cal["g9_weight"]
    new, st = core.transfer(cal, cal["fb_neutral"].copy())
    Ng = core.apply_sim((float(cal["sim_s"]), cal["sim_R"], cal["sim_t"]), cal["fb_neutral"])
    near = core.make_nearest(Ng, cal["fb_tris"])
    head = np.nonzero(w[:n] > 0.99)[0]
    after, before = np.median(near(new[head])[2]), np.median(near(G0[head])[2])
    assert after < before and after < 0.015 * H
    assert st["body_moved"] == 0


def test_topology_mismatch_is_explained(rig) -> None:
    with pytest.raises(ValueError, match="topology"):
        core.transfer(rig["cal"], rig["FB"][:-5])


def test_calibration_roundtrips_through_disk(rig, tmp_path) -> None:
    p = tmp_path / "cal.npz"
    core.save_calibration(p, rig["cal"])
    back = core.load_calibration(p)
    Y = _bump(rig["FB"])
    assert np.allclose(core.transfer(back, Y)[0], core.transfer(rig["cal"], Y)[0])


def test_missing_landmark_rejected(rig) -> None:
    lm = _pick(rig["FB"], (0, 0, 0), 0.105); lm[3] = -1
    with pytest.raises(ValueError, match="landmark"):
        core.calibrate(rig["FB"], rig["FF"], rig["G"], rig["GF"], lm, lm, outer=2)


# ── OBJ I/O ─────────────────────────────────────────────────────────────

def test_axis_conversion_is_exact_inverse() -> None:
    V = np.random.default_rng(2).normal(size=(30, 3)) * 50
    assert np.allclose(objio.blender_to_file(objio.file_to_blender(V)), V)
    up = objio.file_to_blender(np.array([[0.0, 10.0, 0.0], [0.0, 0.0, 10.0]]))
    assert np.allclose(up[0], [0, 0, 0.1]) and np.allclose(up[1], [0, -0.1, 0])  # Daz +Y up, +Z front


@pytest.mark.parametrize("eol", ["\n", "\r\n"])
def test_write_morph_changes_only_moved_vertex_lines(tmp_path, eol) -> None:
    src = tmp_path / "base.obj"
    lines = ["# daz", "g figure", "v 1.000000 2.000000 3.000000", "v 4.5 5.5 6.5", "vt 0 1",
             "usemtl Skin", "f 1/1 2/1 1/1"]
    src.write_bytes(eol.join(lines).encode() + eol.encode())
    V, F = objio.read_obj(src)
    V2 = V.copy(); V2[1] += [0.0, 0.25, 0.0]
    out = objio.write_morph(src, tmp_path / "m.obj", V2)
    a, b = src.read_bytes().split(eol.encode()), out.read_bytes().split(eol.encode())
    assert len(a) == len(b)
    diff = [i for i, (x, y) in enumerate(zip(a, b)) if x != y]
    assert diff == [3]
    assert np.allclose(objio.read_obj(out)[0], V2) and objio.read_obj(out)[1] == F
    with pytest.raises(ValueError):
        objio.write_morph(src, tmp_path / "bad.obj", V2[:1])


def test_skill_frontmatter() -> None:
    src = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    fm = yaml.safe_load(re.search(r"^---\n(.*?)\n---", src, re.S).group(1))
    assert fm["name"] == SKILL_DIR.name
    assert len(fm["description"]) <= 60 and fm["description"].endswith(".")
    for rel in re.findall(r"`(scripts/[\w./-]+)`", src):
        assert (SKILL_DIR / rel.split()[0]).exists(), rel
