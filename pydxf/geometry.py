"""Owned, editable layout geometry: clip it to a rectangle, move it rigidly.

`DxfLayout` is a read-only view onto memory the C++ parser owns. `Geometry` is
the same structure of arrays copied into numpy, so it can outlive the parse,
be cut down to one die and be turned into another frame — the operations a
program that *uses* a layout (rather than draws all of it) needs.

Bulge arcs are not carried: a die cut and a quarter turn would both have to
re-derive them, and nothing downstream of `Geometry` draws arcs. Arcs come
through as their chords.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

#: Vertices this close to a rectangle edge count as on it rather than over it,
#: so an end cap drawn exactly on a dicing line stays inside the die.
EDGE_EPS_UM = 1e-6


@dataclass(frozen=True)
class Rect:
    """An axis-aligned rectangle in layout units (µm)."""

    x_min: float
    x_max: float
    y_min: float
    y_max: float

    def normalized(self) -> "Rect":
        return Rect(min(self.x_min, self.x_max), max(self.x_min, self.x_max),
                    min(self.y_min, self.y_max), max(self.y_min, self.y_max))

    @property
    def width(self) -> float:
        return self.x_max - self.x_min

    @property
    def height(self) -> float:
        return self.y_max - self.y_min

    @property
    def center(self) -> tuple[float, float]:
        return (0.5 * (self.x_min + self.x_max), 0.5 * (self.y_min + self.y_max))

    def as_dict(self) -> dict[str, float]:
        return {"x_min_um": self.x_min, "x_max_um": self.x_max,
                "y_min_um": self.y_min, "y_max_um": self.y_max}

    def bbox_dict(self) -> dict[str, float]:
        return {"xmin": self.x_min, "ymin": self.y_min,
                "xmax": self.x_max, "ymax": self.y_max}


class Geometry:
    """Structure-of-arrays layout geometry: polylines in CSR, plus circles."""

    ARRAYS = ("verts", "poly_start", "poly_count", "poly_layer", "poly_flags",
              "circ", "circ_layer")

    def __init__(self, verts: np.ndarray, poly_start: np.ndarray,
                 poly_count: np.ndarray, poly_layer: np.ndarray,
                 poly_flags: np.ndarray, circ: np.ndarray,
                 circ_layer: np.ndarray, layers: list[str]) -> None:
        self.verts = verts
        self.poly_start = poly_start
        self.poly_count = poly_count
        self.poly_layer = poly_layer
        self.poly_flags = poly_flags
        self.circ = circ
        self.circ_layer = circ_layer
        self.layers = layers

    @classmethod
    def from_layout(cls, doc: Any) -> "Geometry":
        """Copy a parsed `DxfLayout` out of the parser's memory."""
        start = np.array(doc.poly_start, dtype=np.int64, copy=True)
        count = np.array(doc.poly_count, dtype=np.int64, copy=True)
        # `clip` classifies polylines with `reduceat`, which reads each group
        # as running to the next start: only right if the CSR is packed.
        if len(start) > 1 and not np.all(start[1:] == start[:-1] + count[:-1]):
            raise ValueError("DXF polylines are not packed contiguously")
        # Copied, not viewed: the parser frees these buffers on close().
        return cls(
            verts=np.array(doc.verts, dtype=np.float64, copy=True, order="C"),
            poly_start=start,
            poly_count=count,
            poly_layer=np.array(doc.poly_layer, dtype=np.uint16, copy=True),
            poly_flags=np.array(doc.poly_flags, dtype=np.uint8, copy=True),
            circ=np.array(doc.circ, dtype=np.float64, copy=True, order="C").reshape(-1, 3),
            circ_layer=np.array(doc.circ_layer, dtype=np.uint16, copy=True),
            layers=list(doc.layers),
        )

    # -- counts -----------------------------------------------------------

    @property
    def n_polylines(self) -> int:
        return int(len(self.poly_start))

    @property
    def n_vertices(self) -> int:
        return int(len(self.verts))

    @property
    def n_circles(self) -> int:
        return int(len(self.circ))

    def counts(self) -> dict[str, int]:
        return {"polylines": self.n_polylines, "vertices": self.n_vertices,
                "circles": self.n_circles, "layers": len(self.layers)}

    def bbox(self) -> dict[str, float]:
        if not len(self.verts):
            return {"xmin": 0.0, "ymin": 0.0, "xmax": 0.0, "ymax": 0.0}
        lo, hi = self.verts.min(axis=0), self.verts.max(axis=0)
        return {"xmin": float(lo[0]), "ymin": float(lo[1]),
                "xmax": float(hi[0]), "ymax": float(hi[1])}

    def layer_polylines(self, layer: str) -> list[np.ndarray]:
        """Every polyline on `layer` as a vertex ring, closed ones wrapped."""
        try:
            lid = self.layers.index(layer)
        except ValueError:
            return []
        rings: list[np.ndarray] = []
        for i in np.nonzero(self.poly_layer == lid)[0]:
            s, c = int(self.poly_start[i]), int(self.poly_count[i])
            v = self.verts[s:s + c]
            closed = bool(self.poly_flags[i] & 1) and c > 1
            rings.append(np.vstack([v, v[:1]]) if closed else v)
        return rings

    @classmethod
    def concat(cls, parts: list["Geometry"]) -> "Geometry":
        """One geometry holding all of `parts`, layers merged by name."""
        layers: list[str] = []
        for g in parts:
            layers += [n for n in g.layers if n not in layers]
        verts, start, count, play, flags, circ, clay = [], [], [], [], [], [], []
        offset = 0
        for g in parts:
            remap = np.array([layers.index(n) for n in g.layers] or [0], np.uint16)
            verts.append(g.verts)
            start.append(g.poly_start + offset)
            count.append(g.poly_count)
            play.append(remap[g.poly_layer] if len(g.poly_layer) else g.poly_layer)
            flags.append(g.poly_flags)
            circ.append(g.circ)
            clay.append(remap[g.circ_layer] if len(g.circ_layer) else g.circ_layer)
            offset += len(g.verts)
        cat = (lambda xs, empty: np.concatenate(xs) if xs else empty)
        return cls(np.ascontiguousarray(cat(verts, np.empty((0, 2)))),
                   cat(start, np.empty(0, np.int64)).astype(np.int64),
                   cat(count, np.empty(0, np.int64)).astype(np.int64),
                   cat(play, np.empty(0, np.uint16)).astype(np.uint16),
                   cat(flags, np.empty(0, np.uint8)).astype(np.uint8),
                   cat(circ, np.empty((0, 3))).reshape(-1, 3),
                   cat(clay, np.empty(0, np.uint16)).astype(np.uint16), layers)

    def compact(self) -> "Geometry":
        """The same geometry with layers that hold nothing dropped (ids renumbered)."""
        used = sorted(set(np.unique(self.poly_layer).tolist()) | set(np.unique(self.circ_layer).tolist()))
        remap = np.zeros(max(len(self.layers), 1), np.uint16)
        remap[used] = np.arange(len(used), dtype=np.uint16)
        return Geometry(self.verts, self.poly_start, self.poly_count,
                        remap[self.poly_layer] if len(self.poly_layer) else self.poly_layer,
                        self.poly_flags, self.circ,
                        remap[self.circ_layer] if len(self.circ_layer) else self.circ_layer,
                        [self.layers[i] for i in used])

    def only_layers(self, names: list[str]) -> "Geometry":
        """The polylines and circles on `names`, layer ids unchanged."""
        ids = [i for i, n in enumerate(self.layers) if n in names]
        keep = np.isin(self.poly_layer, ids)
        count = self.poly_count[keep]
        starts = self.poly_start[keep]
        verts = (np.concatenate([self.verts[s:s + c] for s, c in zip(starts, count)])
                 if len(count) else self.verts[:0].copy())
        start = np.concatenate([[0], np.cumsum(count)[:-1]]).astype(np.int64) if len(count) else starts.copy()
        ck = np.isin(self.circ_layer, ids)
        return Geometry(np.ascontiguousarray(verts), start, count.copy(),
                        self.poly_layer[keep].copy(), self.poly_flags[keep].copy(),
                        self.circ[ck].copy(), self.circ_layer[ck].copy(), list(self.layers))

    def touching(self, rect: Rect) -> "Geometry":
        """The polylines and circles whose bounding box meets `rect`, uncut.

        What a cut has to look at before it cuts: an operation that needs
        whole rings (`dissolve_seams`) runs on this, then `clip` cuts."""
        n = self.poly_count
        keep = np.zeros(len(n), bool)
        if len(n):
            first = np.concatenate([[0], np.cumsum(n)[:-1]])
            v = self.verts[np.repeat(self.poly_start, n) + np.arange(n.sum()) - np.repeat(first, n)]
            lo, hi = np.minimum.reduceat(v, first), np.maximum.reduceat(v, first)
            keep = ((hi[:, 0] >= rect.x_min) & (lo[:, 0] <= rect.x_max) &
                    (hi[:, 1] >= rect.y_min) & (lo[:, 1] <= rect.y_max))
        c = self.circ
        ck = ((c[:, 0] + c[:, 2] >= rect.x_min) & (c[:, 0] - c[:, 2] <= rect.x_max) &
              (c[:, 1] + c[:, 2] >= rect.y_min) & (c[:, 1] - c[:, 2] <= rect.y_max))
        count = n[keep]
        starts = self.poly_start[keep]
        verts = (np.concatenate([self.verts[s:s + k] for s, k in zip(starts, count)])
                 if len(count) else self.verts[:0].copy())
        start = np.concatenate([[0], np.cumsum(count)[:-1]]).astype(np.int64)
        return Geometry(np.ascontiguousarray(verts), start[:len(count)], count.copy(),
                        self.poly_layer[keep].copy(), self.poly_flags[keep].copy(),
                        c[ck].copy(), self.circ_layer[ck].copy(), list(self.layers))

    def dissolve_seams(self, names: list[str] | None = None,
                       tol_um: float = 1e-4) -> "Geometry":
        """Closed polygons on `names` (default: every layer) replaced by the
        outline of their union, for pieces that tile without overlapping.

        Fractured writes and pixel-built text arrive as many abutting polygons;
        drawn as outlines, every shared edge is a zero-width seam. Orient each
        ring counter-clockwise and a seam is the same stretch of line covered
        once in each direction, so the net coverage of every collinear stretch
        is the boundary: nonzero where it is real, zero along a seam. Partial
        overlaps (a narrow bar butting into a wide pad) cancel on the shared
        sub-interval only. Overlapping interiors are not unioned; nothing a
        fracture emits needs that. The result is open two-point segments.
        """
        ids = range(len(self.layers)) if names is None else             [i for i, n in enumerate(self.layers) if n in names]
        closed = (self.poly_flags & 1).astype(bool) & np.isin(self.poly_layer, list(ids))
        if not closed.any():
            return self
        rings = np.nonzero(closed)[0]
        cnt = self.poly_count[rings]
        st = self.poly_start[rings]
        last = st + cnt - 1
        # A ring that repeats its first vertex at the end loses the repeat.
        cnt = cnt - np.all(self.verts[st] == self.verts[last], axis=1)
        ring_ok = cnt >= 3
        rings, cnt, st = rings[ring_ok], cnt[ring_ok], st[ring_ok]
        ring_of = np.repeat(np.arange(len(rings)), cnt)
        first = np.concatenate([[0], np.cumsum(cnt)[:-1]])
        pos = np.arange(cnt.sum()) - np.repeat(first, cnt)
        a = self.verts[np.repeat(st, cnt) + pos]
        b = self.verts[np.repeat(st, cnt) + (pos + 1) % np.repeat(cnt, cnt)]
        area2 = np.add.reduceat(a[:, 0] * b[:, 1] - b[:, 0] * a[:, 1], first)
        cw = (area2 < 0)[ring_of]
        a, b = np.where(cw[:, None], b, a), np.where(cw[:, None], a, b)
        lay = self.poly_layer[rings][ring_of].astype(np.int64)
        d = b - a
        length = np.hypot(d[:, 0], d[:, 1])
        ok = length > tol_um
        a, b, d, length, lay = a[ok], b[ok], d[ok], length[ok], lay[ok]
        u = d / length[:, None]
        # One direction per line: flip so u points into the right half-plane.
        flip = (u[:, 0] < -1e-12) | ((np.abs(u[:, 0]) <= 1e-12) & (u[:, 1] < 0))
        u[flip] *= -1
        sign = np.where(flip, -1, 1)
        off = a[:, 0] * -u[:, 1] + a[:, 1] * u[:, 0]
        key = np.stack([lay, np.round(np.arctan2(u[:, 1], u[:, 0]) / 1e-7),
                        np.round(off / tol_um)], 1).astype(np.int64)
        _, line = np.unique(key, axis=0, return_inverse=True)
        line = line.ravel()
        t0 = np.einsum("ij,ij->i", a, u)
        t1 = np.einsum("ij,ij->i", b, u)
        lo, hi = np.minimum(t0, t1), np.maximum(t0, t1)
        ev_line = np.concatenate([line, line])
        ev_t = np.concatenate([lo, hi])
        ev_w = np.concatenate([sign, -sign])
        order = np.lexsort((ev_t, ev_line))
        ev_line, ev_t, ev_w = ev_line[order], ev_t[order], ev_w[order]
        run = np.cumsum(ev_w)
        # Between event k and k+1 on the same line the coverage is run[k].
        same = ev_line[:-1] == ev_line[1:]
        keep = same & (run[:-1] != 0) & (ev_t[1:] - ev_t[:-1] > tol_um)
        k = np.nonzero(keep)[0]
        # Representative point and direction of each line, to map t back to xy.
        first = np.zeros(line.max() + 1, np.int64)
        first[line[::-1]] = np.arange(len(line))[::-1]
        L = ev_line[k]
        uu, base = u[first[L]], off[first[L]]
        normal = np.stack([-uu[:, 1], uu[:, 0]], 1) * base[:, None]
        p0 = normal + uu * ev_t[k][:, None]
        p1 = normal + uu * ev_t[k + 1][:, None]
        seg_layer = lay[first[L]].astype(np.uint16)

        rest = ~closed
        kept_count = self.poly_count[rest]
        kept_verts = [self.verts[s:s + c] for s, c in zip(self.poly_start[rest], kept_count)]
        n = len(k)
        verts = np.concatenate(kept_verts + [np.stack([p0, p1], 1).reshape(-1, 2)])
        count = np.concatenate([kept_count, np.full(n, 2, np.int64)]).astype(np.int64)
        start = np.concatenate([[0], np.cumsum(count)[:-1]]).astype(np.int64)
        return Geometry(np.ascontiguousarray(verts), start, count,
                        np.concatenate([self.poly_layer[rest], seg_layer]).astype(np.uint16),
                        np.concatenate([self.poly_flags[rest], np.zeros(n, np.uint8)]).astype(np.uint8),
                        self.circ, self.circ_layer, list(self.layers))

    # -- rigid motion ------------------------------------------------------

    def transformed(self, quarter_turns: int = 0,
                    translate: tuple[float, float] = (0.0, 0.0)) -> "Geometry":
        """Translate by `translate`, then turn by `quarter_turns` x 90° CCW
        about the origin. Quarter turns only: they are exact in floating point,
        and dies sit on a mask in one of four orientations."""
        k = quarter_turns % 4
        rot = [np.array([[1, 0], [0, 1]]), np.array([[0, -1], [1, 0]]),
               np.array([[-1, 0], [0, -1]]), np.array([[0, 1], [-1, 0]])][k].astype(float)
        t = np.asarray(translate, dtype=float)
        verts = (self.verts + t) @ rot.T
        circ = self.circ.copy()
        if len(circ):
            circ[:, :2] = (circ[:, :2] + t) @ rot.T
        return Geometry(np.ascontiguousarray(verts), self.poly_start.copy(),
                        self.poly_count.copy(), self.poly_layer.copy(),
                        self.poly_flags.copy(), circ, self.circ_layer.copy(),
                        list(self.layers))

    # -- clipping ----------------------------------------------------------

    def clip(self, rect: Rect) -> "Geometry":
        """The geometry inside `rect`, with straddling polylines cut at it.

        Whole polylines are classified by bounding box in two vectorised passes;
        only the few that cross an edge go through the per-segment clipper, so
        this is cheap enough to redo whenever a boundary moves.
        """
        rect = rect.normalized()
        eps = EDGE_EPS_UM
        if not self.n_polylines:
            return Geometry(self.verts[:0].copy(), self.poly_start[:0].copy(),
                            self.poly_count[:0].copy(), self.poly_layer[:0].copy(),
                            self.poly_flags[:0].copy(), *self._clip_circles(rect),
                            self.layers)

        counts = self.poly_count
        nonempty = counts > 0
        starts = self.poly_start[nonempty]
        cnts = counts[nonempty]
        idx = np.nonzero(nonempty)[0]

        xs, ys = self.verts[:, 0], self.verts[:, 1]
        xmin = np.minimum.reduceat(xs, starts)
        xmax = np.maximum.reduceat(xs, starts)
        ymin = np.minimum.reduceat(ys, starts)
        ymax = np.maximum.reduceat(ys, starts)
        # reduceat runs the last group to the end of the array; redo it exactly.
        if len(starts):
            s, c = int(starts[-1]), int(cnts[-1])
            tail = self.verts[s:s + c]
            xmin[-1], xmax[-1] = tail[:, 0].min(), tail[:, 0].max()
            ymin[-1], ymax[-1] = tail[:, 1].min(), tail[:, 1].max()

        inside = ((xmin >= rect.x_min - eps) & (xmax <= rect.x_max + eps)
                  & (ymin >= rect.y_min - eps) & (ymax <= rect.y_max + eps))
        outside = ((xmax < rect.x_min - eps) | (xmin > rect.x_max + eps)
                   | (ymax < rect.y_min - eps) | (ymin > rect.y_max + eps))
        straddle = ~inside & ~outside

        chunks: list[np.ndarray] = []
        out_start: list[int] = []
        out_count: list[int] = []
        out_layer: list[int] = []
        out_flags: list[int] = []
        offset = 0

        for i, s, c in zip(idx[inside], starts[inside], cnts[inside]):
            chunks.append(self.verts[s:s + c])
            out_start.append(offset)
            out_count.append(int(c))
            out_layer.append(int(self.poly_layer[i]))
            out_flags.append(int(self.poly_flags[i]))
            offset += int(c)

        for i, s, c in zip(idx[straddle], starts[straddle], cnts[straddle]):
            v = self.verts[s:s + c]
            closed = bool(self.poly_flags[i] & 1) and c > 1
            for run in self._clip_polyline(v, rect, closed):
                chunks.append(run)
                out_start.append(offset)
                out_count.append(len(run))
                out_layer.append(int(self.poly_layer[i]))
                out_flags.append(0)   # a cut ring is no longer closed
                offset += len(run)

        verts = np.concatenate(chunks) if chunks else np.empty((0, 2), np.float64)
        circ, circ_layer = self._clip_circles(rect)
        return Geometry(
            verts=np.ascontiguousarray(verts),
            poly_start=np.asarray(out_start, dtype=np.int64),
            poly_count=np.asarray(out_count, dtype=np.int64),
            poly_layer=np.asarray(out_layer, dtype=np.uint16),
            poly_flags=np.asarray(out_flags, dtype=np.uint8),
            circ=circ, circ_layer=circ_layer, layers=self.layers,
        )

    @staticmethod
    def _clip_polyline(v: np.ndarray, rect: Rect, closed: bool) -> list[np.ndarray]:
        """The pieces of one polyline that lie inside `rect`."""
        if len(v) == 1:
            p = v[0]
            inside = (rect.x_min - EDGE_EPS_UM <= p[0] <= rect.x_max + EDGE_EPS_UM
                      and rect.y_min - EDGE_EPS_UM <= p[1] <= rect.y_max + EDGE_EPS_UM)
            return [v.copy()] if inside else []

        # Liang-Barsky on every segment at once; a straddling waveguide can be
        # thousands of segments long and only its ends are actually cut.
        pts = np.vstack([v, v[:1]]) if closed else v
        p, q = pts[:-1], pts[1:]
        d = q - p
        t0 = np.zeros(len(p))
        t1 = np.ones(len(p))
        ok = np.ones(len(p), bool)
        for num, den in ((p[:, 0] - rect.x_min, -d[:, 0]), (rect.x_max - p[:, 0], d[:, 0]),
                         (p[:, 1] - rect.y_min, -d[:, 1]), (rect.y_max - p[:, 1], d[:, 1])):
            par = den == 0.0
            ok &= ~(par & (num < 0.0))
            with np.errstate(divide="ignore", invalid="ignore"):
                t = np.where(par, 0.0, num / np.where(par, 1.0, den))
            t0 = np.where(~par & (den < 0.0), np.maximum(t0, t), t0)
            t1 = np.where(~par & (den > 0.0), np.minimum(t1, t), t1)
        ok &= t0 <= t1
        a = p + t0[:, None] * d
        b = p + t1[:, None] * d

        runs: list[np.ndarray] = []
        idx = np.nonzero(ok)[0]
        if not len(idx):
            return runs
        # A run continues through consecutive kept segments that meet: where
        # one clipped piece ends is where the next begins.
        joined = (np.diff(idx) == 1) & np.all(np.abs(a[idx[1:]] - b[idx[:-1]]) < 1e-9, axis=1)
        breaks = np.nonzero(~joined)[0] + 1
        for group in np.split(idx, breaks):
            run = np.vstack([a[group[:1]], b[group]])
            runs.append(run)
        return runs

    def _clip_circles(self, rect: Rect) -> tuple[np.ndarray, np.ndarray]:
        """Circles kept whole or not at all: a cut circle is an arc."""
        if not self.n_circles:
            return np.empty((0, 3), np.float64), np.empty(0, np.uint16)
        cx, cy, r = self.circ[:, 0], self.circ[:, 1], self.circ[:, 2]
        eps = EDGE_EPS_UM
        keep = ((cx - r >= rect.x_min - eps) & (cx + r <= rect.x_max + eps)
                & (cy - r >= rect.y_min - eps) & (cy + r <= rect.y_max + eps))
        return self.circ[keep], self.circ_layer[keep]
