# Vendored from vadzimchudzin/aegis python/aegis_lab/sentiment/store.py @ 1938d81. Edit it there and run tools/sync-aegis.sh.
"""Append-only JSONL store, one file per source per UTC month.

Every record carries ``seen_at`` (UTC, ISO 8601, when the collector read it). Records are never
rewritten. Readers decide what was knowable at a moment by filtering on ``seen_at``, never on the
source's own date, so a late or revised publication cannot leak into the past.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
from typing import Iterable, Iterator


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def iso(moment: dt.datetime) -> str:
    return moment.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(text: str) -> dt.datetime:
    return dt.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)


class Store:
    def __init__(self, root: os.PathLike | str):
        self.root = pathlib.Path(root)

    def _file(self, source: str, moment: dt.datetime) -> pathlib.Path:
        if not source.replace("_", "").isalnum():
            raise ValueError(f"bad source name: {source!r}")
        return self.root / source / f"{moment:%Y-%m}.jsonl"

    def append(self, source: str, records: Iterable[dict], seen_at: dt.datetime | None = None) -> int:
        seen_at = seen_at or utc_now()
        path = self._file(source, seen_at)
        path.parent.mkdir(parents=True, exist_ok=True)
        count = 0
        with path.open("a", encoding="utf-8") as fh:
            for record in records:
                row = {"seen_at": iso(seen_at), "source": source, **record}
                fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
                count += 1
        return count

    def read(self, source: str, until: dt.datetime | None = None) -> Iterator[dict]:
        """Rows of one source in file order, optionally only those seen at or before ``until``."""
        folder = self.root / source
        if not folder.is_dir():
            return
        for path in sorted(folder.glob("*.jsonl")):
            with path.open(encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        continue  # a torn last line from a crash is skipped, never repaired
                    if until is not None and parse_iso(row["seen_at"]) > until:
                        continue
                    yield row

    def seen_keys(self, source: str, key: str) -> set:
        return {row[key] for row in self.read(source) if key in row}
