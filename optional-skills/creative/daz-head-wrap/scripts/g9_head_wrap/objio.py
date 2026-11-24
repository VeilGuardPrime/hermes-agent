"""Daz OBJ in/out that can never scramble vertex order.

Morph Loader Pro only accepts a morph OBJ whose vertices match the figure
one-for-one, in order.  Rather than trusting an importer/exporter round
trip (which can split, merge or reorder), we:

  * read the Daz OBJ ourselves, keeping file order;
  * on export, copy the ORIGINAL file line by line and replace only the
    ``v x y z`` lines with the new positions.  Faces, UVs, groups and
    materials stay byte-identical.

Axes: Daz exports Y-up; Blender is Z-up.  file (x, y, z) -> blender
(x, -z, y) * scale, and the exact inverse on the way out.  With Daz's
"Daz Studio" OBJ preset, 1 file unit = 1 cm, so scale 0.01 gives meters.
"""
from __future__ import annotations

from pathlib import Path
from typing import List, Tuple

import numpy as np


def read_obj(path) -> Tuple[np.ndarray, List[Tuple[int, ...]]]:
    verts: List[Tuple[float, float, float]] = []
    faces: List[Tuple[int, ...]] = []
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if line.startswith("v "):
                p = line.split()
                verts.append((float(p[1]), float(p[2]), float(p[3])))
            elif line.startswith("f "):
                idx = []
                for tok in line.split()[1:]:
                    i = int(tok.split("/")[0])
                    idx.append(i - 1 if i > 0 else len(verts) + i)
                faces.append(tuple(idx))
    if not verts:
        raise ValueError(f"{path}: no vertices found")
    return np.asarray(verts, dtype=np.float64), faces


def file_to_blender(V: np.ndarray, scale: float = 0.01) -> np.ndarray:
    return np.stack([V[:, 0], -V[:, 2], V[:, 1]], axis=1) * scale


def blender_to_file(V: np.ndarray, scale: float = 0.01) -> np.ndarray:
    V = V / scale
    return np.stack([V[:, 0], V[:, 2], -V[:, 1]], axis=1)


def write_morph(src_obj, dst_obj, new_file_verts: np.ndarray, precision: int = 6,
                tol: float = 1e-5) -> Path:
    """Copy ``src_obj`` replacing each ``v`` line, in order, with new positions.

    Vertices that did not move keep their ORIGINAL line byte-for-byte, so
    the body section is identical to what Daz wrote."""
    n = 0
    fmt = f"v {{:.{precision}f}} {{:.{precision}f}} {{:.{precision}f}}\n"
    with open(src_obj, "r", encoding="utf-8", errors="replace", newline="") as fi, \
            open(dst_obj, "w", encoding="utf-8", newline="") as fo:
        for line in fi:
            if line.startswith("v "):
                if n >= len(new_file_verts):
                    raise ValueError("source OBJ has more vertices than the new shape")
                old = np.array([float(x) for x in line.split()[1:4]])
                new = new_file_verts[n]
                if np.abs(new - old).max() <= tol:
                    fo.write(line)
                else:
                    fo.write(fmt.format(*new).replace("\n", "\r\n" if line.endswith("\r\n") else "\n"))
                n += 1
            else:
                fo.write(line)
    if n != len(new_file_verts):
        raise ValueError(f"source OBJ has {n} vertices, new shape has {len(new_file_verts)}")
    return Path(dst_obj)
