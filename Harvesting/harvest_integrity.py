"""Harvest evidence handling. Does not infer or change the GPU block layout.

Row validation, reconciliation, atomic writes and the writer lock live in the package-root
`coeff_table`, shared with `coeff_store.merge` so imports and harvests obey one rule set. They are
re-exported here for existing callers.
"""
import hashlib
import json
import math
import os

import _hpaths  # noqa: F401  (puts the package root on sys.path)
from coeff_table import (  # noqa: F401,E402  (re-exported)
    FIELDS, SEED_FIELDS, TableBusy, atomic_json, commit, conflict_seeds, locked, read_report,
    read_table, reconcile, report_path, signature, validate,
)


def capture_mapping(path, work_dir, supplied=None):
    """Explicit, immutable sweep snapshot for one capture, never the latest sweep.

    Path, size and mtime identify the capture locally (not a cryptographic file
    identity). Replacing or moving it requires an explicit new association.
    """
    stat = os.stat(path)
    identity = [os.path.normcase(os.path.abspath(path)), stat.st_size, stat.st_mtime_ns]
    token = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    target = os.path.join(work_dir, 'capture_tables', token + '.json')
    saved = None
    if os.path.isfile(target):
        with open(target, encoding='utf-8') as fh:
            saved = json.load(fh)
    if supplied:
        with open(supplied, encoding='utf-8') as fh:
            rows = json.load(fh)
        if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
            raise ValueError('sweep table must be a list of variant rows')
        numeric = ('u_globalPaletteSeed', 'u_globalPaletteMaximumComplexity',
                   'u_globalColourBrightnessBase', 'u_globalColourBrightnessPalette',
                   'u_globalColourSaturationBase', 'u_globalColourSaturationPalette',
                   'u_globalColourRotationOffsetBase', 'u_globalColourRotationOffsetPalette')
        for row in rows:
            if any(type(row.get(k)) not in (int, float) or not math.isfinite(row[k])
                   for k in numeric):
                raise ValueError('sweep row has missing or invalid fingerprint fields')
            seed, cx = row[numeric[0]], row[numeric[1]]
            if seed != int(seed) or not 0 <= seed <= 255 or cx != int(cx) or cx < 0:
                raise ValueError('invalid sweep seed/complexity')
            if any(not isinstance(row.get(k), str) for k in ('ovl', 'fgm')):
                raise ValueError('sweep row requires ovl and fgm provenance')
        if saved is not None and saved['rows'] != rows:
            raise ValueError('capture already bound to a different sweep table')
        if saved is None:
            atomic_json(target, {'capture': identity, 'rows': rows})
        return rows
    return saved['rows'] if saved is not None else []
