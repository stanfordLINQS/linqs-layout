"""Parse a DXF once, then load it from a local cache.

Masks live on network shares and run to hundreds of MB; parsing is fast but
reading the file over SMB is not. The parsed `Geometry` is saved as an
uncompressed .npz under `cache_dir`, keyed by the source's path, size and
modification time, so an edited or regenerated file is re-parsed and an
unchanged one is a local read.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import numpy as np

from .geometry import Geometry

DEFAULT_CACHE_DIR = Path.home() / ".cache" / "pydxf"
#: Bump when the cached format changes.
FORMAT = 1


def _hash(*parts) -> str:
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:12]


def load_geometry(path: str | os.PathLike, cache_dir: str | os.PathLike | None = DEFAULT_CACHE_DIR
                  ) -> tuple[Geometry, bool]:
    """The file's geometry and whether it came from the cache.

    `cache_dir=None` always parses."""
    path = Path(path)
    if cache_dir is not None:
        st = path.stat()
        prefix = f"{path.stem}-{_hash(str(path.resolve()))}"
        cached = Path(cache_dir) / f"{prefix}-{_hash(st.st_size, st.st_mtime_ns, FORMAT)}.npz"
        if cached.exists():
            with np.load(cached, allow_pickle=False) as z:
                geom = Geometry(*(z[a] for a in Geometry.ARRAYS), layers=[str(n) for n in z["layers"]])
            return geom, True

    from .loader import DxfLayout
    with DxfLayout(str(path)) as doc:
        geom = Geometry.from_layout(doc)

    if cache_dir is not None:
        cached.parent.mkdir(parents=True, exist_ok=True)
        # Old cache entries for this file are stale by construction.
        for old in cached.parent.glob(f"{prefix}-*.npz"):
            old.unlink(missing_ok=True)
        tmp = cached.with_suffix(".tmp.npz")
        np.savez(tmp, **{a: getattr(geom, a) for a in Geometry.ARRAYS},
                 layers=np.array(geom.layers, dtype=str))
        os.replace(tmp, cached)
    return geom, False
