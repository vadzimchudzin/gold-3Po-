# Vendored from vadzimchudzin/aegis python/aegis_lab/sentiment/sources.py @ 3c3953f. Edit it there and run tools/sync-aegis.sh.
"""Public sources of gold positioning and sentiment.

Each source has a pure ``parse_*`` function (text or JSON in, records out) that the tests drive
with fixtures, and a thin ``fetch_*`` wrapper that does the network call.

  cot        CFTC Commitments of Traders, disaggregated futures-only, COMEX gold (088691).
             Weekly: Tuesday positions, published Friday 15:30 ET. No key.
  fed_odds   Polymarket markets on Fed decisions (rate cut by meeting, number of cuts). No key.
  news       RSS headlines from a short curated list. Near-copies across feeds collapse into one
             story (the "dust storm" is mostly the same wire story reprinted), then a crude
             lexicon gives each story a tone for gold. This is a baseline the AI cleaner can
             replace; it is not a trading signal.
  retail     Myfxbook community outlook for XAUUSD (share of retail traders long/short).
             Needs a Myfxbook account: MYFXBOOK_EMAIL and MYFXBOOK_PASSWORD. Skipped without it.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Iterable

UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0 Safari/537.36",
    "Accept": "application/json, application/rss+xml, application/xml, text/xml, */*;q=0.8",
}
TIMEOUT = 25
MAX_BYTES = 5_000_000

COT_URL = "https://publicreporting.cftc.gov/resource/72hh-3qpy.json"
GOLD_COT_CODE = "088691"
POLYMARKET_EVENTS = "https://gamma-api.polymarket.com/events"
FED_EVENT_PATTERNS = (
    re.compile(r"^fed decision in ", re.I),
    re.compile(r"^fed rate cut by", re.I),
    re.compile(r"^how many fed rate cuts in \d{4}", re.I),
    re.compile(r"^fed emergency rate cut", re.I),
)
NEWS_FEEDS = {
    "investing_news": "https://www.investing.com/rss/news_11.rss",
    "investing_metals": "https://www.investing.com/rss/commodities_Metals.rss",
    "marketwatch_pulse": "https://feeds.content.dowjones.io/public/rss/mw_marketpulse",
    "cnbc_economy": "https://www.cnbc.com/id/10000664/device/rss/rss.html",
    "gold_council": "https://www.gold.org/rss.xml",
    "fed_press": "https://www.federalreserve.gov/feeds/press_all.xml",
}
MYFXBOOK = "https://www.myfxbook.com/api"


def get(url: str, params: dict | None = None, accept: str | None = None) -> bytes:
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    headers = {**UA, "Accept": accept} if accept else UA
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:  # noqa: S310 - fixed https hosts
        body = response.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise ValueError(f"response from {url} is larger than {MAX_BYTES} bytes")
    return body


def _num(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def _share(part, other) -> float | None:
    if part is None or other is None or part + other <= 0:
        return None
    return round(100.0 * part / (part + other), 3)


# --------------------------------------------------------------------------------------- COT


def parse_cot(rows: list[dict]) -> list[dict]:
    out = []
    for row in rows:
        date = str(row.get("report_date_as_yyyy_mm_dd", ""))[:10]
        oi = _num(row.get("open_interest_all"))
        mm_long = _num(row.get("m_money_positions_long_all"))
        mm_short = _num(row.get("m_money_positions_short_all"))
        small_long = _num(row.get("nonrept_positions_long_all"))
        small_short = _num(row.get("nonrept_positions_short_all"))
        prod_long = _num(row.get("prod_merc_positions_long"))
        prod_short = _num(row.get("prod_merc_positions_short"))
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) or not oi or mm_long is None or mm_short is None:
            continue
        out.append({
            "report_date": date,
            "open_interest": oi,
            "managed_money_long": mm_long,
            "managed_money_short": mm_short,
            "managed_money_net": mm_long - mm_short,
            "managed_money_net_pct_oi": round(100.0 * (mm_long - mm_short) / oi, 3),
            "managed_money_long_share": _share(mm_long, mm_short),
            "small_traders_long_share": _share(small_long, small_short),
            "producer_net": None if prod_long is None or prod_short is None else prod_long - prod_short,
        })
    out.sort(key=lambda r: r["report_date"])
    return out


def fetch_cot(since: str | None = None, limit: int = 4) -> list[dict]:
    params = {
        "cftc_contract_market_code": GOLD_COT_CODE,
        "$order": "report_date_as_yyyy_mm_dd DESC",
        "$limit": str(limit),
    }
    if since:
        params["$where"] = f"report_date_as_yyyy_mm_dd >= '{since}T00:00:00.000'"
    return parse_cot(json.loads(get(COT_URL, params, "application/json")))


def cot_published_at(report_date: str) -> dt.datetime:
    """When a report for Tuesday ``report_date`` became public: Friday 15:30 New York time.

    Used only to stamp back-filled history; holiday delays make the real moment later, never
    earlier, so this errs on the safe side by at most a few days only when a holiday moved it.
    """
    from zoneinfo import ZoneInfo

    tuesday = dt.date.fromisoformat(report_date)
    friday = tuesday + dt.timedelta(days=3)
    local = dt.datetime.combine(friday, dt.time(15, 30), ZoneInfo("America/New_York"))
    return local.astimezone(dt.timezone.utc)


# ------------------------------------------------------------------------------- Fed odds


def _end_date(text) -> str | None:
    if not isinstance(text, str) or not re.match(r"\d{4}-\d{2}-\d{2}T", text):
        return None
    return text[:19] + "Z"


def parse_fed_odds(events: list[dict]) -> list[dict]:
    out = []
    for event in events:
        title = str(event.get("title", "")).strip()
        if not any(p.search(title) for p in FED_EVENT_PATTERNS):
            continue
        for market in event.get("markets") or []:
            if market.get("closed"):
                continue
            prices = market.get("outcomePrices")
            if isinstance(prices, str):
                try:
                    prices = json.loads(prices)
                except json.JSONDecodeError:
                    continue
            yes = _num(prices[0]) if isinstance(prices, list) and prices else None
            if yes is None or not 0.0 <= yes <= 1.0:
                continue
            out.append({
                "event": title,
                "event_slug": event.get("slug"),
                "market": (market.get("groupItemTitle") or market.get("question") or "").strip(),
                "yes": yes,
                "end_date": _end_date(market.get("endDate")),
                "volume": _num(market.get("volume")),
            })
    return out


def fetch_fed_odds() -> list[dict]:
    events = []
    for tag in ("fed", "fed-rates"):
        for offset in range(0, 200, 50):  # the API refuses pages larger than 50
            page = json.loads(get(
                POLYMARKET_EVENTS,
                {"tag_slug": tag, "closed": "false", "limit": "50", "offset": str(offset)},
                "application/json",
            ))
            events += page
            if len(page) < 50:
                break
    unique = {e.get("id") or e.get("slug"): e for e in events}
    return parse_fed_odds(list(unique.values()))


# ----------------------------------------------------------------------------------- news

RELEVANT = re.compile(
    r"\b(gold|bullion|xau|precious metals?|fed|fomc|powell|inflation|cpi|pce|payrolls?|jobs report"
    r"|treasur(y|ies)|yields?|dollar|rate cuts?|rate hikes?|central banks?|geopolitic\w*|safe.haven)\b",
    re.I,
)
GOLD_SUBJECT = re.compile(r"\b(gold|bullion|xau|precious metals?)\b", re.I)
INVERSE_SUBJECT = re.compile(r"\b(dollar|greenback|yields?|treasur(y|ies)|real rates?)\b", re.I)
CLAUSE = re.compile(r"\s+(?:as|after|while|amid|despite|but|ahead of)\s+|[,;:]\s*", re.I)
UP = re.compile(r"\b(rises?|rising|rose|gains?|gained|jumps?|jumped|surges?|surged|rall(y|ies|ied)|climbs?|climbed"
                r"|soars?|soared|record high|all.time high|advances?|higher|rebounds?|firms?)\b", re.I)
DOWN = re.compile(r"\b(falls?|fell|falling|drops?|dropped|slides?|slid|slumps?|slumped|tumbles?|tumbled|declines?"
                  r"|declined|sinks?|sank|retreats?|lower|plunges?|plunged|weakens?|eases?)\b", re.I)
BULLISH = re.compile(r"\b(rate cuts?|cuts? rates|dovish|easing|safe.haven|haven demand|central bank buying"
                     r"|geopolitic\w*|tensions?|war|recession|inflation (rises|jumps|hotter)|etf inflows?)\b", re.I)
BEARISH = re.compile(r"\b(rate hikes?|hikes? rates|hawkish|tightening|profit.taking|etf outflows?|risk.on"
                     r"|strong(er)? dollar|higher for longer)\b", re.I)


def story_key(title: str) -> str:
    words = re.findall(r"[a-z0-9]+", title.lower())
    stop = {"the", "a", "an", "to", "of", "in", "on", "as", "for", "and", "at", "by", "is", "after"}
    core = [w for w in words if w not in stop][:10]
    return hashlib.sha1(" ".join(core).encode()).hexdigest()[:16]


def tone(title: str, summary: str = "") -> float:
    """Crude gold tone in [-1, 1]: +1 reads bullish for gold, -1 bearish, 0 neutral or mixed."""
    text = f"{title}. {summary}"
    score = 0.0
    # Read each clause on its own: "Gold falls as yields climb" is two moves, both bad for gold.
    for clause in CLAUSE.split(title):
        up, down = bool(UP.search(clause)), bool(DOWN.search(clause))
        if up == down:
            continue
        move = 1.0 if up else -1.0
        if GOLD_SUBJECT.search(clause):
            score += move
        elif INVERSE_SUBJECT.search(clause):
            score -= move
    score += 0.5 * len(BULLISH.findall(text)) - 0.5 * len(BEARISH.findall(text))
    return max(-1.0, min(1.0, score))


def _text(node, name: str) -> str:
    child = node.find(name)
    return (child.text or "").strip() if child is not None and child.text else ""


def parse_rss(feed: str, body: bytes) -> list[dict]:
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return []
    out = []
    atom = "{http://www.w3.org/2005/Atom}"
    items = root.iter("item")
    entries = list(items) or list(root.iter(f"{atom}entry"))
    for item in entries:
        title = _text(item, "title") or _text(item, f"{atom}title")
        link = _text(item, "link")
        if not link:
            node = item.find(f"{atom}link")
            link = node.get("href", "") if node is not None else ""
        summary = re.sub(r"<[^>]+>", " ", _text(item, "description") or _text(item, f"{atom}summary"))
        published = _text(item, "pubDate") or _text(item, f"{atom}updated") or _text(item, f"{atom}published")
        if not title or not RELEVANT.search(f"{title} {summary}"):
            continue
        out.append({
            "story": story_key(title),
            "feed": feed,
            "title": title[:300],
            "link": link[:500],
            "published": published[:64],
            "gold_subject": bool(GOLD_SUBJECT.search(title)),
            "tone": tone(title, summary[:600]),
        })
    return out


def fetch_news(feeds: dict[str, str] | None = None) -> tuple[list[dict], dict[str, str]]:
    stories, errors = [], {}
    for name, url in (feeds or NEWS_FEEDS).items():
        try:
            stories += parse_rss(name, get(url))
        except Exception as error:  # one broken feed must not stop the others
            errors[name] = f"{type(error).__name__}: {error}"[:200]
    return stories, errors


def new_stories(stories: Iterable[dict], known: set) -> list[dict]:
    """Keep the first copy of every story not recorded before; reprints are counted, not stored."""
    fresh: dict[str, dict] = {}
    for story in stories:
        key = story["story"]
        if key in known:
            continue
        if key in fresh:
            fresh[key]["copies"] += 1
        else:
            fresh[key] = {**story, "copies": 1}
    return list(fresh.values())


# --------------------------------------------------------------------------------- retail


def parse_myfxbook(body: dict, symbol: str = "XAUUSD") -> list[dict]:
    if body.get("error"):
        raise ValueError(str(body.get("message") or "myfxbook error"))
    for row in body.get("symbols") or []:
        if str(row.get("name", "")).upper() != symbol:
            continue
        long_pct, short_pct = _num(row.get("longPercentage")), _num(row.get("shortPercentage"))
        if long_pct is None or short_pct is None:
            return []
        return [{
            "symbol": symbol,
            "long_share": long_pct,
            "short_share": short_pct,
            "long_positions": _num(row.get("longPositions")),
            "short_positions": _num(row.get("shortPositions")),
            "long_volume": _num(row.get("longVolume")),
            "short_volume": _num(row.get("shortVolume")),
        }]
    return []


def fetch_retail() -> list[dict] | None:
    email, password = os.environ.get("MYFXBOOK_EMAIL"), os.environ.get("MYFXBOOK_PASSWORD")
    if not email or not password:
        return None
    login = json.loads(get(f"{MYFXBOOK}/login.json", {"email": email, "password": password}))
    if login.get("error"):
        raise ValueError(str(login.get("message") or "myfxbook login failed"))
    session = login["session"]
    try:
        return parse_myfxbook(json.loads(get(f"{MYFXBOOK}/get-community-outlook.json", {"session": session})))
    finally:
        try:
            get(f"{MYFXBOOK}/logout.json", {"session": session})
        except Exception:
            pass
