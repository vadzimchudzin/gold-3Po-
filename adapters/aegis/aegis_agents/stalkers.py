# Vendored from vadzimchudzin/aegis python/aegis_lab/agents/stalkers.py @ ff17c63. Edit it there and run tools/sync-aegis.sh.
"""Stalker swarm: many small collectors that read the public crowd around gold, in parallel.

Every source runs in its own thread: CFTC positioning (COT), Fed-decision odds on Polymarket,
each news feed (the built-in ones plus any the user adds), and retail positioning on Myfxbook
when a login is set. Then, if a language model is configured, N "stalkers" split the new gold
stories between them and each rates its share: impact on gold over the next day, -2..+2.

Everything is written forward-only to the sentiment store (seen_at = when it was read), so later
it can be tested without look-ahead. The index is shown in the app and attached to every trade
in memory. It does not open, close or size anything.
"""
from __future__ import annotations

import datetime as dt
import json
import os
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Dict, List, Optional

from aegis_sentiment import sources
from aegis_sentiment.index import build_index
from aegis_sentiment.store import Store, utc_now

MAX_RATED = 40


def swarm(store: Store, extra_feeds: Optional[Dict[str, str]] = None, chat: Optional[Callable] = None,
          stalkers: int = 4, myfxbook: Optional[dict] = None, workers: int = 8) -> dict:
    seen_at = utc_now()
    report: dict = {"seen_at": seen_at.isoformat(), "saved": {}, "errors": {}}
    feeds = dict(sources.NEWS_FEEDS)
    feeds.update(extra_feeds or {})

    def retail():
        if myfxbook and myfxbook.get("email") and myfxbook.get("password"):
            os.environ["MYFXBOOK_EMAIL"], os.environ["MYFXBOOK_PASSWORD"] = myfxbook["email"], myfxbook["password"]
        return sources.fetch_retail()

    jobs = {"cot": sources.fetch_cot, "fed_odds": sources.fetch_fed_odds, "retail": retail}
    for name, url in feeds.items():
        jobs[f"news:{name}"] = (lambda n=name, u=url: sources.parse_rss(n, sources.get(u)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {k: pool.submit(fn) for k, fn in jobs.items()}
    got = {}
    report["sources"] = {}
    for k, f in futs.items():
        try:
            got[k] = f.result()
            report["sources"][k] = {"ok": True, "n": len(got[k] or [])}
        except Exception as e:  # one dead source never stops the swarm
            report["errors"][k] = f"{type(e).__name__}: {e}"[:200]
            report["sources"][k] = {"ok": False, "n": 0, "error": report["errors"][k]}
    if got.get("cot"):
        known = store.seen_keys("cot", "report_date")
        report["saved"]["cot"] = store.append("cot", [r for r in got["cot"] if r["report_date"] not in known], seen_at)
    if got.get("fed_odds"):
        report["saved"]["fed_odds"] = store.append("fed_odds", got["fed_odds"], seen_at)
    if got.get("retail"):
        report["saved"]["retail"] = store.append("retail", got["retail"], seen_at)
    stories = [s for k, v in got.items() if k.startswith("news:") and v for s in v]
    fresh = sources.new_stories(stories, store.seen_keys("news", "story"))
    report["saved"]["news"] = store.append("news", fresh, seen_at)
    report["sources_ok"] = len(got)
    report["sources_total"] = len(jobs)
    if chat and stalkers > 0 and fresh:
        rated = rate(chat, fresh[:MAX_RATED], stalkers)
        report["saved"]["stalker"] = store.append("stalker", rated, seen_at)
        report["rated"] = rated
    index = build_index(store, seen_at)
    store.append("index", [index], seen_at)
    report["index"] = index
    return report


def rate(chat: Callable, stories: List[dict], stalkers: int) -> List[dict]:
    """Split the stories between `stalkers` model calls running at once; keep valid answers only."""
    n = max(1, min(stalkers, len(stories)))
    parts = [stories[i::n] for i in range(n)]

    def one(job) -> List[dict]:
        by, part = job
        lines = "\n".join(f"{i}. {s['title']}" for i, s in enumerate(part))
        prompt = ("Оцени каждый заголовок: как он повлияет на цену золота в ближайшие сутки. "
                  "-2 сильно вниз, -1 вниз, 0 не влияет, 1 вверх, 2 сильно вверх. "
                  'Ответ строго JSON: [{"n": номер, "impact": число, "why": "до 10 слов"}].\n\n' + lines)
        try:
            raw = chat([{"role": "user", "content": prompt}])
            items = json.loads(raw[raw.find("["): raw.rfind("]") + 1])
        except Exception:
            return []
        out = []
        for it in items:
            try:
                i, v = int(it["n"]), float(it["impact"])
            except (KeyError, TypeError, ValueError):
                continue
            if 0 <= i < len(part) and -2 <= v <= 2:
                out.append({"story": part[i]["story"], "title": part[i]["title"][:200], "impact": v,
                            "why": str(it.get("why", ""))[:120], "by": by + 1})
        return out

    with ThreadPoolExecutor(max_workers=n) as pool:
        return [r for res in pool.map(one, enumerate(parts)) for r in res]


def context_at(store: Store, when) -> dict:
    """The last index row seen at or before `when` (aware UTC datetime): what was known then."""
    last = None
    for row in store.read("index", until=when):
        last = row
    if not last:
        return {}
    keep = ("crowded", "news_gold_tone_24h", "news_tone_24h", "stalker_impact_24h", "retail_long_share",
            "cot_mm_net_percentile_3y")
    return {k: last[k] for k in keep if k in last and last[k] is not None}


def index_text(row: dict) -> str:
    if not row:
        return "Данных сталкеров пока нет."
    out = [f"Настроение по золоту на {str(row.get('at', ''))[:16].replace('T', ' ')} UTC"]
    if row.get("news_stories_24h") is not None:
        out.append(f"Новости за сутки: {row['news_stories_24h']}, про золото {row.get('news_gold_stories_24h', 0)}, "
                   f"тон {row.get('news_gold_tone_24h') if row.get('news_gold_tone_24h') is not None else '—'}")
    if row.get("stalker_impact_24h") is not None:
        out.append(f"Оценка сталкеров: {row['stalker_impact_24h']:+.2f} по {row['stalker_stories_24h']} новостям")
    if row.get("retail_long_share") is not None:
        out.append(f"Розница в лонге: {row['retail_long_share']:.0f}%")
    if row.get("cot_mm_net_percentile_3y") is not None:
        out.append(f"Фонды (COT), позиция за 3 года: {row['cot_mm_net_percentile_3y']:.0f}-й процентиль")
    if row.get("crowded"):
        out.append("Перекос толпы: " + ", ".join(row["crowded"]))
    return "\n".join(out)


HISTORY = 48
RATED_SHOWN = 30


class SwarmView:
    """What the app draws for the swarm: every source with its last result, the stalkers' latest
    ratings and the recent index. Kept in memory by the agents process, written into its status."""

    def __init__(self, store: Optional[Store] = None, every_min: float = 30, count: int = 4):
        self.every_min, self.count = every_min, count
        self.busy, self.last_at, self.next_at, self.seconds = False, None, None, None
        self.sources: Dict[str, dict] = {}
        self.rated: List[dict] = []
        self.history: List[dict] = []
        self.last_index: dict = {}
        if store is not None:
            rows = list(store.read("index"))[-HISTORY:]
            self.last_index = dict(rows[-1]) if rows else {}
            self.history = [_point(r) for r in rows]
            for r in reversed(list(store.read("stalker"))[-RATED_SHOWN:]):
                self.rated.append({k: r.get(k) for k in ("title", "impact", "why", "by", "seen_at")})

    def start(self):
        self.busy = True

    def done(self, report: Optional[dict], seconds: float, error: Optional[str] = None):
        self.busy, self.seconds = False, round(seconds, 1)
        now = utc_now()
        self.last_at = now.isoformat()
        self.next_at = (now + dt.timedelta(minutes=self.every_min)).isoformat()
        if error:
            self.sources = {k: {**v, "ok": False, "error": error} for k, v in self.sources.items()} or {"swarm": {"ok": False, "n": 0, "error": error}}
            return
        self.sources = dict(report.get("sources") or {})
        for r in report.get("rated") or []:
            self.rated.insert(0, {**{k: r.get(k) for k in ("title", "impact", "why", "by")}, "seen_at": report["seen_at"]})
        del self.rated[RATED_SHOWN:]
        if report.get("index"):
            self.history.append(_point(report["index"]))
            del self.history[:-HISTORY]

    def view(self) -> dict:
        return {"busy": self.busy, "last_at": self.last_at, "next_at": self.next_at, "seconds": self.seconds,
                "every_min": self.every_min, "count": self.count, "sources": self.sources,
                "rated": self.rated, "history": self.history}


def _point(row: dict) -> dict:
    return {"at": row.get("at") or row.get("seen_at"), "impact": row.get("stalker_impact_24h"),
            "tone": row.get("news_gold_tone_24h"), "stories": row.get("news_gold_stories_24h")}
