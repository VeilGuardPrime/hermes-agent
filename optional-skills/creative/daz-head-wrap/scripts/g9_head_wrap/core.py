"""Pure-numpy core of the FaceBuilder -> Genesis 9 head wrap.

Why this works without per-head wrapping
----------------------------------------
Every FaceBuilder head (same topology setting) is the SAME mesh template
deformed — identical vertex count and order.  So the hard problem (which
point on FaceBuilder corresponds to which G9 vertex?) is solved ONCE:

  calibrate:  neutral FB head --(landmarks + non-rigid fit)--> G9 head shape
              every G9 head vertex is then pinned to a spot on the FB
              surface: (triangle, barycentric coords, small local offset)

  transfer:   new FB head --(exact Procrustes to the neutral)--> G9 space
              each pinned G9 vertex goes to the same spot on the NEW head,
              plus its offset (keeps G9's own nostril / lip / lid detail)

G9 vertices that do not lie on the FB surface (mouth bag, eye-socket
interior, nostril insides) are not pinned; they inherit a smoothly
diffused displacement from their pinned neighbours.  The whole result is
blended out across the neck by a head weight, so the body seam never moves.

Everything here is numpy only.  Closest-point queries are injected
(``nearest_fn``) so Blender can pass a fast BVHTree, while tests use the
brute-force version below.
"""
from __future__ import annotations

from typing import Callable, Dict, Tuple

import numpy as np

# Landmarks are picked once per mesh, character's own left/right.
LANDMARKS = (
    "nose_tip", "chin", "eye_outer_L", "eye_outer_R", "eye_inner_L", "eye_inner_R",
    "mouth_L", "mouth_R", "ear_L", "ear_R", "head_top", "head_back",
)

NearestFn = Callable[[np.ndarray], Tuple[np.ndarray, np.ndarray, np.ndarray]]


# ── basic geometry ──────────────────────────────────────────────────────

def triangulate(faces) -> np.ndarray:
    """Fan-triangulate polygons (lists of vertex indices) -> (T, 3) int array."""
    tris = [(f[0], f[i], f[i + 1]) for f in faces for i in range(1, len(f) - 1)]
    return np.asarray(tris, dtype=np.int64).reshape(-1, 3)


def edges_from_faces(faces) -> np.ndarray:
    e = set()
    for f in faces:
        for i in range(len(f)):
            a, b = f[i], f[(i + 1) % len(f)]
            e.add((a, b) if a < b else (b, a))
    return np.asarray(sorted(e), dtype=np.int64).reshape(-1, 2)


def tri_normals(V: np.ndarray, tris: np.ndarray) -> np.ndarray:
    n = np.cross(V[tris[:, 1]] - V[tris[:, 0]], V[tris[:, 2]] - V[tris[:, 0]])
    return n / np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-20)


def vertex_normals(V: np.ndarray, tris: np.ndarray) -> np.ndarray:
    fn = np.cross(V[tris[:, 1]] - V[tris[:, 0]], V[tris[:, 2]] - V[tris[:, 0]])  # area-weighted
    vn = np.zeros_like(V)
    for k in range(3):
        np.add.at(vn, tris[:, k], fn)
    return vn / np.maximum(np.linalg.norm(vn, axis=1, keepdims=True), 1e-20)


def tri_frames(V: np.ndarray, tris: np.ndarray, idx: np.ndarray) -> np.ndarray:
    """Orthonormal frame per triangle (rows: edge dir, bitangent, normal) -> (N,3,3)."""
    a, b, c = V[tris[idx, 0]], V[tris[idx, 1]], V[tris[idx, 2]]
    e1 = b - a
    e1 /= np.maximum(np.linalg.norm(e1, axis=1, keepdims=True), 1e-20)
    n = np.cross(b - a, c - a)
    n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-20)
    e2 = np.cross(n, e1)
    return np.stack([e1, e2, n], axis=1)


def barycentric(P: np.ndarray, A: np.ndarray, B: np.ndarray, C: np.ndarray) -> np.ndarray:
    v0, v1, v2 = B - A, C - A, P - A
    d00 = (v0 * v0).sum(1); d01 = (v0 * v1).sum(1); d11 = (v1 * v1).sum(1)
    d20 = (v2 * v0).sum(1); d21 = (v2 * v1).sum(1)
    den = np.where(np.abs(d00 * d11 - d01 * d01) < 1e-30, 1e-30, d00 * d11 - d01 * d01)
    v = (d11 * d20 - d01 * d21) / den
    w = (d00 * d21 - d01 * d20) / den
    return np.stack([1 - v - w, v, w], axis=1)


def closest_on_triangles(P: np.ndarray, A: np.ndarray, B: np.ndarray, C: np.ndarray) -> np.ndarray:
    """Closest point on triangle (A,B,C)[k] to P[k], vectorised (Ericson, RTCD 5.1.5)."""
    ab, ac, ap = B - A, C - A, P - A
    d1, d2 = (ab * ap).sum(-1), (ac * ap).sum(-1)
    bp = P - B
    d3, d4 = (ab * bp).sum(-1), (ac * bp).sum(-1)
    cp = P - C
    d5, d6 = (ab * cp).sum(-1), (ac * cp).sum(-1)
    va = d3 * d6 - d5 * d4
    vb = d5 * d2 - d1 * d6
    vc = d1 * d4 - d3 * d2
    den = np.where(np.abs(va + vb + vc) < 1e-30, 1e-30, va + vb + vc)
    v, w = vb / den, vc / den
    out = A + ab * v[..., None] + ac * w[..., None]                      # interior
    def put(mask, val):
        nonlocal out
        out = np.where(mask[..., None], val, out)
    # edges
    m = (vc <= 0) & (d1 >= 0) & (d3 <= 0)
    put(m, A + ab * (d1 / np.where(d1 - d3 == 0, 1e-30, d1 - d3))[..., None])
    m = (vb <= 0) & (d2 >= 0) & (d6 <= 0)
    put(m, A + ac * (d2 / np.where(d2 - d6 == 0, 1e-30, d2 - d6))[..., None])
    m = (va <= 0) & ((d4 - d3) >= 0) & ((d5 - d6) >= 0)
    t = (d4 - d3) / np.where((d4 - d3) + (d5 - d6) == 0, 1e-30, (d4 - d3) + (d5 - d6))
    put(m, B + (C - B) * t[..., None])
    # vertices (checked last so they win)
    put((d1 <= 0) & (d2 <= 0), A)
    put((d3 >= 0) & (d4 <= d3), B)
    put((d6 >= 0) & (d5 <= d6), C)
    return out


def make_nearest(V: np.ndarray, tris: np.ndarray, chunk: int = 256) -> NearestFn:
    """Brute-force closest point on a triangle mesh (fine for tests / small meshes).
    Returns fn(points) -> (closest points, triangle index, distance)."""
    A, B, C = V[tris[:, 0]], V[tris[:, 1]], V[tris[:, 2]]

    def fn(P: np.ndarray):
        P = np.asarray(P, dtype=np.float64)
        best_p = np.empty_like(P)
        best_i = np.empty(len(P), dtype=np.int64)
        best_d = np.empty(len(P))
        for s in range(0, len(P), chunk):
            p = P[s:s + chunk, None, :]
            q = closest_on_triangles(p, A[None], B[None], C[None])
            d = np.linalg.norm(q - p, axis=-1)
            i = d.argmin(1)
            r = np.arange(len(i))
            best_p[s:s + chunk] = q[r, i]
            best_i[s:s + chunk] = i
            best_d[s:s + chunk] = d[r, i]
        return best_p, best_i, best_d
    return fn


# ── alignment ───────────────────────────────────────────────────────────

def umeyama(src: np.ndarray, dst: np.ndarray, with_scale: bool = True):
    """Least-squares similarity transform dst ~ s * R @ src + t (Umeyama 1991)."""
    mu_s, mu_d = src.mean(0), dst.mean(0)
    xs, xd = src - mu_s, dst - mu_d
    cov = xd.T @ xs / len(src)
    U, S, Vt = np.linalg.svd(cov)
    D = np.eye(3)
    if np.linalg.det(U) * np.linalg.det(Vt) < 0:
        D[2, 2] = -1          # no reflections
    R = U @ D @ Vt
    s = (S * np.diag(D)).sum() / max((xs ** 2).sum() / len(src), 1e-30) if with_scale else 1.0
    t = mu_d - s * R @ mu_s
    return float(s), R, t


def apply_sim(sim, X: np.ndarray) -> np.ndarray:
    s, R, t = sim
    return s * X @ R.T + t


# ── smoothing / diffusion on a mesh graph ───────────────────────────────

def _neighbour_sum(D: np.ndarray, edges: np.ndarray) -> np.ndarray:
    out = np.zeros_like(D)
    np.add.at(out, edges[:, 0], D[edges[:, 1]])
    np.add.at(out, edges[:, 1], D[edges[:, 0]])
    return out


def degree(n: int, edges: np.ndarray) -> np.ndarray:
    return np.bincount(edges.ravel(), minlength=n).astype(np.float64)


def smooth_fit_field(target: np.ndarray, w: np.ndarray, edges: np.ndarray, lam: float,
                     iters: int, init: np.ndarray | None = None) -> np.ndarray:
    """Minimise sum w_i|d_i - target_i|^2 + lam * sum_edges |d_i - d_j|^2 (Jacobi)."""
    deg = degree(len(target), edges)
    d = np.zeros_like(target) if init is None else init.copy()
    wt = w[:, None] * target
    den = (w + lam * deg)[:, None]
    den = np.where(den == 0, 1.0, den)
    for _ in range(iters):
        d = (wt + lam * _neighbour_sum(d, edges)) / den
    return d


def diffuse(D: np.ndarray, fixed: np.ndarray, edges: np.ndarray, iters: int = 400) -> np.ndarray:
    """Harmonic fill: free vertices take the average of their neighbours,
    fixed vertices keep their value (Dirichlet)."""
    deg = degree(len(D), edges)[:, None]
    deg = np.where(deg == 0, 1.0, deg)
    D = D.copy()
    free = ~fixed
    for _ in range(iters):
        D[free] = (_neighbour_sum(D, edges) / deg)[free]
    return D


def nearest_index(P: np.ndarray, Q: np.ndarray, chunk: int = 2048) -> np.ndarray:
    out = np.empty(len(P), dtype=np.int64)
    for s in range(0, len(P), chunk):
        d = ((P[s:s + chunk, None, :] - Q[None]) ** 2).sum(-1)
        out[s:s + chunk] = d.argmin(1)
    return out


# ── head weight (neck fade) ─────────────────────────────────────────────

def head_weights(V: np.ndarray, chin_z: float, top_z: float,
                 full_below_chin: float = 0.02, zero_below_chin: float = 0.30) -> np.ndarray:
    """1 on the head, smooth fade to 0 down the neck (Z-up).  Fractions are of
    head height (chin to crown), so it scales with any character."""
    H = top_z - chin_z
    z1 = chin_z - full_below_chin * H
    z0 = chin_z - zero_below_chin * H
    t = np.clip((V[:, 2] - z0) / max(z1 - z0, 1e-12), 0.0, 1.0)
    return t * t * (3 - 2 * t)


# ── calibration ─────────────────────────────────────────────────────────

def fit_nonrigid(X: np.ndarray, tris_x: np.ndarray, edges_x: np.ndarray,
                 nearest_target: NearestFn, target_tri_normals: np.ndarray,
                 lm_idx: np.ndarray, lm_pos: np.ndarray, scale: float,
                 outer: int = 30, inner: int = 25, log: Callable | None = None) -> np.ndarray:
    """Deform X onto the target surface: closest-point pulls with a normal
    check, landmark pins, and a stiffness that relaxes over iterations
    (stiff = keeps FB's shape, loose = hugs G9)."""
    X = X.copy()
    lams = np.geomspace(40.0, 0.5, outer)
    tols = np.geomspace(0.30, 0.04, outer) * scale
    # Landmarks steer early, then fade: a hand-picked vertex is never exactly
    # on the anatomical point, and holding it hard drags the whole surface
    # sideways.  Late iterations let the real geometry (nose, brow, ears) lock in.
    lm_ws = np.geomspace(50.0, 0.5, outer)
    for k in range(outer):
        lm_w = lm_ws[k]
        q, ti, dist = nearest_target(X)
        nx = vertex_normals(X, tris_x)
        ok = (dist < tols[k]) & ((nx * target_tri_normals[ti]).sum(1) > 0.4)
        w = ok.astype(np.float64)
        tgt = np.where(ok[:, None], q - X, 0.0)
        w[lm_idx] = lm_w
        tgt[lm_idx] = lm_pos - X[lm_idx]
        X += smooth_fit_field(tgt, w, edges_x, lams[k], inner)
        if log:
            log(f"fit {k + 1}/{outer}: matched {ok.mean() * 100:.0f}%  "
                f"mean gap {dist[ok].mean() / scale * 100 if ok.any() else 0:.2f}% of head")
    return X


def bind(G: np.ndarray, G_normals: np.ndarray, active: np.ndarray, F: np.ndarray,
         tris_f: np.ndarray, nearest_f: NearestFn, tol: float) -> Dict[str, np.ndarray]:
    """Pin active G9 vertices that lie on the fitted FB surface."""
    idx = np.nonzero(active)[0]
    q, ti, dist = nearest_f(G[idx])
    tn = tri_normals(F, tris_f)[ti]
    ok = (dist < tol) & ((G_normals[idx] * tn).sum(1) > 0.5)
    idx, q, ti = idx[ok], q[ok], ti[ok]
    A, B, C = (F[tris_f[ti, k]] for k in range(3))
    bc = barycentric(q, A, B, C)
    fr = tri_frames(F, tris_f, ti)
    off = np.einsum("nij,nj->ni", fr, G[idx] - q)       # offset in the triangle's frame
    return {"idx": idx, "tri": ti, "bary": bc, "offset": off}


# ── transfer ────────────────────────────────────────────────────────────

def transfer(cal: Dict[str, np.ndarray], Y: np.ndarray, keep_size: bool = False,
             smooth: int = 1, log: Callable | None = None) -> Tuple[np.ndarray, dict]:
    """New FaceBuilder head (FB space, any placement) -> new G9 vertex array."""
    N0 = cal["fb_neutral"]
    if Y.shape != N0.shape:
        raise ValueError(f"FaceBuilder head has {len(Y)} vertices, calibration expects "
                         f"{len(N0)}: different FaceBuilder topology setting? Recalibrate for it.")
    # 1) remove placement/rotation (and size, unless kept) relative to the neutral
    Ya = apply_sim(umeyama(Y, N0, with_scale=not keep_size), Y)
    # 2) into G9 space with the calibration's similarity transform
    Yg = apply_sim((float(cal["sim_s"]), cal["sim_R"], cal["sim_t"]), Ya)
    tris_f = cal["fb_tris"]
    G0, w = cal["g9_base"], cal["g9_weight"]
    b_idx, b_tri, b_bc, b_off = cal["bind_idx"], cal["bind_tri"], cal["bind_bary"], cal["bind_offset"]
    P = sum(b_bc[:, k:k + 1] * Yg[tris_f[b_tri, k]] for k in range(3))
    fr = tri_frames(Yg, tris_f, b_tri)
    target = P + np.einsum("nji,nj->ni", fr, b_off)        # frame^T @ offset
    D = np.zeros_like(G0)
    D[b_idx] = target - G0[b_idx]
    fixed = np.zeros(len(G0), dtype=bool)
    fixed[b_idx] = True
    active = w > 0
    e = cal["g9_edges"]
    edges = e[active[e[:, 0]] & active[e[:, 1]]]   # diffuse within the head region only;
    free_active = active & ~fixed                  # the neck fade is applied once, by w
    if free_active.any() and len(b_idx):
        # seed unpinned verts from the spatially nearest pinned one (handles
        # disconnected interior shells), then harmonic-fill for smoothness
        near = nearest_index(G0[free_active], G0[b_idx])
        D[free_active] = D[b_idx][near]
        D = diffuse(D, fixed | ~active, edges, iters=int(cal.get("diffuse_iters", 400)))
    if smooth:
        D = _relax(D, active, edges, smooth)
    new = G0 + w[:, None] * D
    disp = np.linalg.norm(new - G0, axis=1)
    H = float(cal["head_height"])
    seam = (w > 0) & (w < 0.05)
    stats = {
        "vertices": int(len(G0)), "pinned": int(len(b_idx)),
        "pinned_pct_of_head": round(100.0 * len(b_idx) / max(int(active.sum()), 1), 1),
        "max_move_pct_head": round(float(100.0 * disp.max() / H), 2),
        "body_moved": int((disp[w == 0] > 1e-9).sum()),
        "seam_max_move_pct_head": round(float(100.0 * disp[seam].max() / H), 3) if seam.any() else 0.0,
        "fit_residual_pct_head": round(100.0 * float(cal.get("fit_residual", 0.0)) / H, 3),
    }
    if log:
        log(f"transfer: {stats}")
    return new, stats


def _relax(D: np.ndarray, active: np.ndarray, edges: np.ndarray, iters: int, f: float = 0.5) -> np.ndarray:
    """Light Laplacian relax of the DISPLACEMENT (not the shape): removes
    stair-stepping from FB's coarser triangles, keeps G9's own detail."""
    deg = degree(len(D), edges)[:, None]
    deg = np.where(deg == 0, 1.0, deg)
    for _ in range(iters):
        avg = _neighbour_sum(D, edges) / deg
        D = np.where(active[:, None], D + f * (avg - D), D)
    return D


def calibrate(fb_neutral: np.ndarray, fb_faces, g9_base: np.ndarray, g9_faces,
              fb_lm: np.ndarray, g9_lm: np.ndarray, g9_weight: np.ndarray | None = None,
              nearest_factory: Callable[[np.ndarray, np.ndarray], NearestFn] = make_nearest,
              outer: int = 30, log: Callable | None = None) -> Dict[str, np.ndarray]:
    """One-time: map FaceBuilder's template onto the G9 head.

    fb_lm / g9_lm: vertex indices for LANDMARKS (same order) on each mesh.
    g9_base must be Z-up (the add-on imports Daz OBJ that way)."""
    fb_lm, g9_lm = np.asarray(fb_lm), np.asarray(g9_lm)
    if (fb_lm < 0).any() or (g9_lm < 0).any():
        raise ValueError("every landmark must be set on both meshes")
    tris_f, edges_f = triangulate(fb_faces), edges_from_faces(fb_faces)
    tris_g, edges_g = triangulate(g9_faces), edges_from_faces(g9_faces)
    lmG = g9_base[g9_lm]
    names = list(LANDMARKS)
    chin_z = lmG[names.index("chin"), 2]
    top_z = lmG[names.index("head_top"), 2]
    H = float(top_z - chin_z)
    if H <= 0:
        raise ValueError("G9 head_top must be above chin (is the mesh Z-up?)")
    w = head_weights(g9_base, chin_z, top_z) if g9_weight is None else np.asarray(g9_weight, float)
    sim = umeyama(fb_neutral[fb_lm], lmG, with_scale=True)
    X = apply_sim(sim, fb_neutral)
    if log:
        err = np.linalg.norm(X[fb_lm] - lmG, axis=1).mean() / H * 100
        log(f"landmark alignment: mean error {err:.1f}% of head height")
    head_tris = tris_g[(w[tris_g] > 0).all(1)]
    near_g = nearest_factory(g9_base, head_tris)
    X = fit_nonrigid(X, tris_f, edges_f, near_g, tri_normals(g9_base, head_tris),
                     fb_lm, lmG, H, outer=outer, log=log)
    _, _, d = near_g(X)
    G_n = vertex_normals(g9_base, tris_g)
    b = bind(g9_base, G_n, w > 0, X, tris_f, nearest_factory(X, tris_f), tol=0.03 * H)
    if log:
        log(f"pinned {len(b['idx'])} of {int((w > 0).sum())} head vertices "
            "(the rest - mouth bag, socket interiors - follow smoothly)")
    return {
        "fb_neutral": fb_neutral, "fb_tris": tris_f, "fb_fitted": X,
        "sim_s": np.float64(sim[0]), "sim_R": sim[1], "sim_t": sim[2],
        "g9_base": g9_base, "g9_edges": edges_g, "g9_weight": w,
        "bind_idx": b["idx"], "bind_tri": b["tri"], "bind_bary": b["bary"],
        "bind_offset": b["offset"], "head_height": np.float64(H),
        "fit_residual": np.float64(np.median(d)),
        "fb_landmarks": fb_lm, "g9_landmarks": g9_lm,
    }


def save_calibration(path, cal: Dict[str, np.ndarray]) -> None:
    np.savez_compressed(path, **{k: np.asarray(v) for k, v in cal.items()})


def load_calibration(path) -> Dict[str, np.ndarray]:
    with np.load(path) as z:
        return {k: z[k] for k in z.files}
