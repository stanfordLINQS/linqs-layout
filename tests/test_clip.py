"""The vectorised polyline clipper against a scalar Liang-Barsky reference."""

import numpy as np
import pytest

from pydxf.geometry import Geometry, Rect


def _clip_segment(p, q, r):
    dx, dy = q[0] - p[0], q[1] - p[1]
    t0, t1 = 0.0, 1.0
    for num, den in ((p[0] - r.x_min, -dx), (r.x_max - p[0], dx),
                     (p[1] - r.y_min, -dy), (r.y_max - p[1], dy)):
        if den == 0.0:
            if num < 0.0:
                return None
            continue
        t = num / den
        if den < 0.0:
            if t > t1:
                return None
            t0 = max(t0, t)
        else:
            if t < t0:
                return None
            t1 = min(t1, t)
    if t1 < t0:
        return None
    return p + t0 * np.array([dx, dy]), p + t1 * np.array([dx, dy])


def reference(v, rect, closed):
    pts = np.vstack([v, v[:1]]) if closed else v
    runs, cur = [], []
    for a, b in zip(pts[:-1], pts[1:]):
        seg = _clip_segment(a, b, rect)
        if seg is None:
            if len(cur) >= 2:
                runs.append(np.asarray(cur))
            cur = []
            continue
        p, q = seg
        if cur and abs(cur[-1][0] - p[0]) < 1e-9 and abs(cur[-1][1] - p[1]) < 1e-9:
            cur.append(q)
        else:
            if len(cur) >= 2:
                runs.append(np.asarray(cur))
            cur = [p, q]
    if len(cur) >= 2:
        runs.append(np.asarray(cur))
    return runs


def test_matches_reference_on_random_polylines():
    rng = np.random.default_rng(0)
    rect = Rect(-1.0, 1.0, -0.5, 0.5)
    for trial in range(5000):
        n = int(rng.integers(2, 12))
        v = rng.uniform(-2, 2, (n, 2))
        if trial % 5 == 0:          # axis-aligned segments and on-edge vertices
            v = np.round(v * 2) / 2
        closed = bool(trial % 2)
        got = Geometry._clip_polyline(v, rect, closed)
        want = reference(v, rect, closed)
        assert len(got) == len(want), trial
        for g, w in zip(got, want):
            assert np.allclose(g, w), trial
