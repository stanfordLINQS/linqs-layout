"""Dies on a mask: find them, and cut one out into its own frame.

A mask is drawn as one layout holding several dies. The QNLO generators mark
each die with a rectangle on its own layer, `Chip1`, `Chip2`, ... (e.g.
`gen_LONGBOI01.m`: ``Rect(..., ['Chip' num2str(subchip_ind)])``), so the dies
are read off those layers rather than typed in.

A die is used in its *die frame*: origin at the die centre, and turned so a
chosen edge — the one light goes in at — faces west (-x). Whatever orientation
the die had on the mask, code downstream then sees light travelling +x, from
the west facet to the east one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import numpy as np

from .geometry import Geometry, Rect

#: Layers whose (single) rectangle outlines one die.
DIE_LAYER = re.compile(r"^Chip\d+$")

#: Quarter turns (CCW) that bring each edge to the west.
_TURNS_TO_WEST = {"west": 0, "north": 1, "east": 2, "south": 3}
EDGES = tuple(_TURNS_TO_WEST)


@dataclass(frozen=True)
class Die:
    name: str
    rect: Rect          # on the mask, layout µm

    def as_dict(self) -> dict:
        return {"name": self.name, **self.rect.as_dict(),
                "width_um": self.rect.width, "height_um": self.rect.height}


def find_dies(geom: Geometry, pattern: re.Pattern = DIE_LAYER) -> list[Die]:
    """Every die outlined on a layer matching `pattern`, sorted by name number."""
    dies = []
    for layer in geom.layers:
        if not pattern.match(layer):
            continue
        rings = geom.layer_polylines(layer)
        if not rings:
            continue
        v = np.concatenate(rings)
        dies.append(Die(layer, Rect(float(v[:, 0].min()), float(v[:, 0].max()),
                                    float(v[:, 1].min()), float(v[:, 1].max()))))
    return sorted(dies, key=lambda d: (len(d.name), d.name))


def die_named(geom: Geometry, name: str) -> Die:
    for die in find_dies(geom):
        if die.name == name:
            return die
    names = ", ".join(d.name for d in find_dies(geom)) or "none"
    raise KeyError(f"no die {name!r} on this mask (dies: {names})")


@dataclass(frozen=True)
class DieFrame:
    """How a die sits in its own frame: which mask edge became west."""

    die: Die
    input_edge: str

    def __post_init__(self) -> None:
        if self.input_edge not in _TURNS_TO_WEST:
            raise ValueError(f"input edge must be one of {EDGES}, not {self.input_edge!r}")

    @property
    def quarter_turns(self) -> int:
        return _TURNS_TO_WEST[self.input_edge]

    @property
    def rect(self) -> Rect:
        """The die outline in its own frame: centred, input facet at x_min."""
        w, h = self.die.rect.width, self.die.rect.height
        if self.quarter_turns % 2:
            w, h = h, w
        return Rect(-w / 2, w / 2, -h / 2, h / 2)

    def to_die(self, mask_xy: np.ndarray) -> np.ndarray:
        """Mask coordinates -> die-frame coordinates, (N, 2)."""
        cx, cy = self.die.rect.center
        p = np.asarray(mask_xy, float).reshape(-1, 2) - (cx, cy)
        for _ in range(self.quarter_turns):
            p = np.column_stack([-p[:, 1], p[:, 0]])
        return p

    def _move(self, geom: Geometry) -> Geometry:
        cx, cy = self.die.rect.center
        return geom.transformed(self.quarter_turns, translate=(-cx, -cy))

    def extract(self, mask: Geometry, margin_um: float = 0.0,
                dissolve: bool = False) -> Geometry:
        """The die cut out of the mask and moved into the die frame.

        `margin_um` keeps that much beyond the die outline, so geometry drawn
        to overhang the dicing line (waveguide ends) can still be seen and
        measured; the die frame itself does not change.

        `dissolve` merges abutting polygons (`Geometry.dissolve_seams`) before
        the cut, not after: a cut opens every ring it crosses, and an open ring
        has no winding left to tell a seam from an edge."""
        r = self.die.rect
        window = Rect(r.x_min - margin_um, r.x_max + margin_um,
                      r.y_min - margin_um, r.y_max + margin_um)
        if dissolve:
            mask = mask.touching(window).dissolve_seams()
        cut = mask.clip(window)
        return self._move(cut)
