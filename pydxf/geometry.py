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


def _clip_segment(p: np.ndarray, q: np.ndarray,
                  r: Rect) -> tuple[np.ndarray, np.ndarray] | None:
    """Liang-Barsky: the part of segment p->q inside `r`, or None."""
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
    return (p + t0 * np.array([dx, dy]), p + t1 * np.array([dx, dy]))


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

        pts = np.vstack([v, v[:1]]) if closed else v
        runs: list[np.ndarray] = []
        cur: list[np.ndarray] = []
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

    def _clip_circles(self, rect: Rect) -> tuple[np.ndarray, np.ndarray]:
        """Circles kept whole or not at all: a cut circle is an arc."""
        if not self.n_circles:
            return np.empty((0, 3), np.float64), np.empty(0, np.uint16)
        cx, cy, r = self.circ[:, 0], self.circ[:, 1], self.circ[:, 2]
        eps = EDGE_EPS_UM
        keep = ((cx - r >= rect.x_min - eps) & (cx + r <= rect.x_max + eps)
                & (cy - r >= rect.y_min - eps) & (cy + r <= rect.y_max + eps))
        return self.circ[keep], self.circ_layer[keep]
