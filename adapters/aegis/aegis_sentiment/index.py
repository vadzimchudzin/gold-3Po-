# Vendored from vadzimchudzin/aegis python/aegis_lab/sentiment/index.py @ 3c3953f. Edit it there and run tools/sync-aegis.sh.
"""The cleaner: turns the raw record into one row of numbers per moment.

Only rows whose ``seen_at`` is at or before the moment are used, so an index row computed for a
past moment is exactly what a live system would have known then.

Components are kept separate on purpose. Which of them, if any, carries an edge is for the
statistical gate to decide after months of forward record; this module only measures.
"""

from __future__ import annotations

import datetime as dt
from bisect import bisect_right

from .store import Store, iso, parse_iso

COT_LOOKBACK_REPORTS = 156  # three years of weekly reports
RETAIL_EXTREME = 70.0  # % of retail traders on one side treated as a crowded trade
COT_EXTREME_PERCENTILE = 90.0


def _percentile_rank(values: list[float], value: float) -> float | None:
    if len(values) < 20:
        return None
    ordered = sorted(values)
    return round(100.0 * bisect_right(ordered, value) / len(ordered), 1)


def _cot(store: Store, at: dt.datetime) -> dict:
    reports: dict[str, dict] = {}
    for row in store.read("cot", until=at):
        reports[row["report_date"]] = row  # a later sighting of the same report wins
    if not reports:
        return {}
    ordered = [reports[k] for k in sorted(reports)][-COT_LOOKBACK_REPORTS:]
    last = ordered[-1]
    history = [r["managed_money_net_pct_oi"] for r in ordered]
    rank = _percentile_rank(history, last["managed_money_net_pct_oi"])
    prev = ordered[-2]["managed_money_net_pct_oi"] if len(ordered) > 1 else None
    return {
        "cot_report_date": last["report_date"],
        "cot_mm_net_pct_oi": last["managed_money_net_pct_oi"],
        "cot_mm_net_pct_oi_change": None if prev is None else round(last["managed_money_net_pct_oi"] - prev, 3),
        "cot_mm_net_percentile_3y": rank,
        "cot_small_traders_long_share": last.get("small_traders_long_share"),
    }


def _value_before(series: list[tuple[dt.datetime, float]], moment: dt.datetime) -> float | None:
    best = None
    for seen, value in series:
        if seen <= moment:
            best = value
        else:
            break
    return best


def _fed(store: Store, at: dt.datetime) -> dict:
    by_market: dict[tuple, list] = {}
    ends: dict[tuple, str] = {}
    for row in store.read("fed_odds", until=at):
        if not str(row.get("event", "")).lower().startswith("fed rate cut by"):
            continue
        end = row.get("end_date")
        if not end or parse_iso(end) <= at:
            continue
        key = (row.get("event_slug"), row.get("market"))
        by_market.setdefault(key, []).append((parse_iso(row["seen_at"]), row["yes"]))
        ends[key] = end
    if not by_market:
        return {}
    key = min(ends, key=lambda k: ends[k])
    series = sorted(by_market[key])
    now = series[-1][1]
    day_ago = _value_before(series, at - dt.timedelta(hours=24))
    return {
        "fed_next_market": key[1],
        "fed_cut_prob_next": now,
        "fed_cut_prob_next_change_24h": None if day_ago is None else round(now - day_ago, 4),
    }


def _news(store: Store, at: dt.datetime) -> dict:
    since = at - dt.timedelta(hours=24)
    stories = [r for r in store.read("news", until=at) if parse_iso(r["seen_at"]) > since]
    if not stories:
        return {"news_stories_24h": 0}
    gold = [s for s in stories if s.get("gold_subject")]
    tones = [s["tone"] for s in stories]
    return {
        "news_stories_24h": len(stories),
        "news_copies_24h": sum(int(s.get("copies", 1)) for s in stories),
        "news_gold_stories_24h": len(gold),
        "news_tone_24h": round(sum(tones) / len(tones), 3),
        "news_gold_tone_24h": round(sum(s["tone"] for s in gold) / len(gold), 3) if gold else None,
    }


def _retail(store: Store, at: dt.datetime) -> dict:
    series = sorted((parse_iso(r["seen_at"]), r["long_share"]) for r in store.read("retail", until=at))
    if not series:
        return {}
    seen, now = series[-1]
    if at - seen > dt.timedelta(hours=2):
        return {"retail_stale_since": iso(seen)}
    day_ago = _value_before(series, at - dt.timedelta(hours=24))
    return {
        "retail_long_share": now,
        "retail_long_share_change_24h": None if day_ago is None else round(now - day_ago, 3),
    }


def _stalkers(store: Store, at: dt.datetime) -> dict:
    """Mean impact on gold (-2..+2) the model-driven stalkers gave to the last 24 h of stories."""
    since = at - dt.timedelta(hours=24)
    rows = [r for r in store.read("stalker", until=at) if parse_iso(r["seen_at"]) > since]
    if not rows:
        return {}
    return {"stalker_stories_24h": len(rows),
            "stalker_impact_24h": round(sum(float(r["impact"]) for r in rows) / len(rows), 3)}


def _crowded(row: dict) -> list[str]:
    flags = []
    retail = row.get("retail_long_share")
    if retail is not None and retail >= RETAIL_EXTREME:
        flags.append("retail_crowded_long")
    if retail is not None and retail <= 100.0 - RETAIL_EXTREME:
        flags.append("retail_crowded_short")
    rank = row.get("cot_mm_net_percentile_3y")
    if rank is not None and rank >= COT_EXTREME_PERCENTILE:
        flags.append("funds_crowded_long")
    if rank is not None and rank <= 100.0 - COT_EXTREME_PERCENTILE:
        flags.append("funds_crowded_short")
    return flags


def build_index(store: Store, at: dt.datetime) -> dict:
    row: dict = {"at": iso(at)}
    for part in (_cot, _fed, _news, _retail, _stalkers):
        row.update(part(store, at))
    row["crowded"] = _crowded(row)
    return row


def latest_index(root) -> dict:
    return build_index(Store(root), dt.datetime.now(dt.timezone.utc).replace(microsecond=0))
