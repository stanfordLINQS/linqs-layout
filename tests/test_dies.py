"""Die finding, die-frame extraction and the parse cache."""

import numpy as np
import pytest

from pydxf import DieFrame, Geometry, Rect, die_named, find_dies, load_geometry


def _geom(polys, layers):
    """polys: list of (layer_index, [(x, y), ...], closed)."""
    verts, start, count, lay, flags = [], [], [], [], []
    for li, pts, closed in polys:
        start.append(len(verts)); count.append(len(pts))
        verts += pts; lay.append(li); flags.append(1 if closed else 0)
    return Geometry(np.array(verts, float), np.array(start, np.int64), np.array(count, np.int64),
                    np.array(lay, np.uint16), np.array(flags, np.uint8),
                    np.array([[5000.0, 5000.0, 10.0]]), np.array([2], np.uint16), layers)


def box(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


@pytest.fixture
def mask():
    # Chip1 on the left half; Chip2 top right with a waveguide running
    # south -> north from y=0 to y=11000 at x=4000; a mark circle in Chip2.
    return _geom([(0, box(-9000, -11000, 0, 11000), True),
                  (1, box(0, 0, 9000, 11000), True),
                  (2, box(3999, -100, 4001, 11100), True)],
                 ["Chip1", "Chip2", "DevLayer"])


def test_find_dies(mask):
    dies = find_dies(mask)
    assert [d.name for d in dies] == ["Chip1", "Chip2"]
    assert dies[1].rect == Rect(0, 9000, 0, 11000)
    with pytest.raises(KeyError, match="Chip1, Chip2"):
        die_named(mask, "Chip7")


def test_south_input_turns_to_west(mask):
    frame = DieFrame(die_named(mask, "Chip2"), "south")
    assert frame.rect == Rect(-5500, 5500, -4500, 4500)
    # The die's south-edge midpoint lands on the west facet, north on east.
    assert np.allclose(frame.to_die([[4500, 0], [4500, 11000]]), [[-5500, 0], [5500, 0]])
    die = frame.extract(mask)
    wg = np.concatenate(die.layer_polylines("DevLayer"))
    # Cut at the dicing lines, now horizontal, at y = -(4000-4500) = 500.
    assert wg[:, 0].min() == pytest.approx(-5500) and wg[:, 0].max() == pytest.approx(5500)
    assert np.allclose(np.unique(np.round(wg[:, 1])), [499, 501])
    # Circle moved with it; of Chip1 only the dicing line it shares is left.
    assert np.allclose(die.circ[:, :2], frame.to_die([[5000, 5000]]))
    shared = np.concatenate(die.layer_polylines("Chip1"))
    assert np.allclose(shared[:, 1], frame.rect.y_max)


def test_margin_keeps_overhang(mask):
    die = DieFrame(die_named(mask, "Chip2"), "south").extract(mask, margin_um=200)
    wg = np.concatenate(die.layer_polylines("DevLayer"))
    assert wg[:, 0].min() == pytest.approx(-5600)


@pytest.mark.parametrize("edge, turns", [("west", 0), ("north", 1), ("east", 2), ("south", 3)])
def test_every_edge_ends_up_west(mask, edge, turns):
    r = die_named(mask, "Chip2").rect
    mid = {"west": (r.x_min, 5500), "east": (r.x_max, 5500),
           "south": (4500, r.y_min), "north": (4500, r.y_max)}[edge]
    frame = DieFrame(die_named(mask, "Chip2"), edge)
    assert frame.quarter_turns == turns
    p = frame.to_die([mid])[0]
    assert p[0] == pytest.approx(frame.rect.x_min) and p[1] == pytest.approx(0)


def test_bad_edge(mask):
    with pytest.raises(ValueError):
        DieFrame(die_named(mask, "Chip2"), "up")


def test_cache_round_trip(tmp_path):
    from pathlib import Path
    sample = Path(__file__).with_name("sample.dxf")
    a, hit_a = load_geometry(sample, tmp_path)
    b, hit_b = load_geometry(sample, tmp_path)
    assert (hit_a, hit_b) == (False, True)
    assert a.layers == b.layers
    for name in Geometry.ARRAYS:
        assert np.array_equal(getattr(a, name), getattr(b, name))


def test_concat_merges_layers_by_name(mask):
    a = mask.only_layers(["DevLayer"])
    b = Geometry(np.array([[1.0, 2.0], [3.0, 4.0]]), np.array([0], np.int64),
                 np.array([2], np.int64), np.array([1], np.uint16), np.array([0], np.uint8),
                 np.empty((0, 3)), np.empty(0, np.uint16), ["MarkLayer", "DevLayer"])
    g = Geometry.concat([a, b])
    assert g.layers == ["Chip1", "Chip2", "DevLayer", "MarkLayer"]
    assert g.n_polylines == a.n_polylines + 1
    assert len(g.layer_polylines("DevLayer")) == a.n_polylines + 1
    assert np.allclose(g.layer_polylines("DevLayer")[-1], [[1, 2], [3, 4]])
    assert len(g.circ) == len(a.circ)
    assert g.layers[g.circ_layer[0]] == "DevLayer"


def test_compact_drops_empty_layers(mask):
    g = mask.only_layers(["DevLayer"]).compact()
    assert g.layers == ["DevLayer"]
    assert set(g.poly_layer.tolist()) == {0} and set(g.circ_layer.tolist()) == {0}


def _rings(rects, layer="L"):
    from pydxf import Geometry
    verts, start, count = [], [], []
    for x0, y0, x1, y1 in rects:
        start.append(sum(count)); count.append(4)
        verts += [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    n = len(rects)
    return Geometry(np.array(verts, float), np.array(start, np.int64), np.array(count, np.int64),
                    np.zeros(n, np.uint16), np.ones(n, np.uint8), np.empty((0, 3)),
                    np.empty(0, np.uint16), [layer])


def _length(g):
    v = g.verts.reshape(-1, 2, 2)
    return float(np.hypot(*(v[:, 1] - v[:, 0]).T).sum())


def test_dissolve_removes_shared_edges():
    # Two unit squares side by side: the shared edge goes, the 2x1 outline stays.
    g = _rings([(0, 0, 1, 1), (1, 0, 2, 1)]).dissolve_seams()
    assert _length(g) == pytest.approx(6.0)
    assert not (g.poly_flags & 1).any()


def test_dissolve_cancels_partial_overlap_only():
    # A 1-wide bar butting into the middle of a 3-tall pad: only the 1 um of the
    # pad's edge the bar covers cancels.
    g = _rings([(0, 0, 2, 3), (2, 1, 5, 2)]).dissolve_seams()
    assert _length(g) == pytest.approx(2 * 2 + 3 + 2 + 2 * 3 + 1)


def test_dissolve_handles_either_winding():
    g = _rings([(0, 0, 1, 1)])
    cw = g.verts.copy()[::-1].copy()
    from pydxf import Geometry
    g2 = Geometry.concat([g, Geometry(cw + [1, 0], g.poly_start, g.poly_count, g.poly_layer,
                                      g.poly_flags, g.circ, g.circ_layer, g.layers)])
    assert _length(g2.dissolve_seams()) == pytest.approx(6.0)


def test_extract_dissolves_before_the_cut():
    # Two tiles meeting at x=1 that run off the die: cut first, the seam would
    # survive as an open line.
    from pydxf.dies import Die, DieFrame
    g = _rings([(-5, -1, 1, 1), (1, -1, 5, 1)])
    frame = DieFrame(Die("Chip1", Rect(-2, 2, -2, 2)), "west")
    out = frame.extract(g, dissolve=True)
    v = out.verts.reshape(-1, 2, 2)
    vertical = np.abs(v[:, 0, 0] - v[:, 1, 0]) < 1e-9
    assert not vertical.any()
