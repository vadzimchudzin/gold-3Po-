# Vendored from vadzimchudzin/aegis python/aegis_lab/sentiment/__init__.py @ ff17c63. Edit it there and run tools/sync-aegis.sh.
"""Crowd and positioning record for gold (XAUUSD).

The collector appends what each public source says *right now* to an append-only JSONL log,
stamped with the moment it was seen. Nothing is back-filled from memory or from a model, so the
series can later be tested forward-only, without look-ahead.

    python -m aegis_lab.sentiment collect --out data/sentiment            # one pass
    python -m aegis_lab.sentiment collect --out data/sentiment --loop 900 # every 15 minutes
    python -m aegis_lab.sentiment index --out data/sentiment              # rebuild the index
    python -m aegis_lab.sentiment backfill-cot --out data/sentiment --since 2010-01-01

The index is research input only. It never opens trades by itself; a filter built on it has to
pass the same statistical gate as any other strategy card.

Standard library only.
"""

from .index import build_index, latest_index  # noqa: F401
from .store import Store  # noqa: F401
