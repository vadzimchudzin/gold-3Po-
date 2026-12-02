# Vendored from vadzimchudzin/aegis python/aegis_lab/live/sleeves.py @ 9d48cc4. Edit it there and run tools/sync-aegis.sh.
"""The five sleeves of catalog_portfolio as live state machines.

Times are New York. A session runs 17:00 -> 17:00 and is named by the date it ends on, exactly as
catalog_bt.Mkt does. The engine calls Sleeve.step once a minute, at minute `now`, after the bar
that started at now-1 has closed. Decisions match the backtest: a range from r0 to r1 uses the bars
that start in [r0, r1); the OCO stop orders are live from the r1 bar on.

Every sleeve returns Intents; the engine turns them into broker calls after the risk manager
has approved them.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import List, Optional

H = dt.timedelta(hours=1)


def session_of(t: dt.datetime) -> dt.date:
    return (t + 7 * H).date()


def at(session: dt.date, hhmm: int) -> dt.datetime:
    """NY wall time of hhmm in a session (17:00 and later fall on the evening before)."""
    hh, mm = divmod(hhmm, 100)
    d = dt.datetime.combine(session, dt.time(hh, mm))
    return d - dt.timedelta(days=1) if hh >= 17 else d


@dataclass
class Bar:
    t: dt.datetime  # NY minute the bar starts
    o: float
    h: float
    l: float
    c: float


@dataclass
class Intent:
    kind: str  # "oco" | "market" | "close" | "cancel"
    sleeve: str
    side: int = 0  # for market
    hi: float = 0.0  # buy stop level
    lo: float = 0.0  # sell stop level
    risk_pct: float = 0.0  # % equity risked per trade (range sleeves)
    notional_x: float = 0.0  # x equity notional (Asia)
    stop_long: float = 0.0
    stop_short: float = 0.0
    target_r: float = 0.0
    be_r: float = 0.0
    cap_pct: Optional[float] = None
    reason: str = ""


@dataclass
class SleeveState:
    session: Optional[dt.date] = None
    done: bool = False  # traded or skipped this session
    placed: bool = False
    closed: bool = False
    cancelled: bool = False


@dataclass
class Sleeve:
    name: str
    weight: float  # risk % per trade, or x notional for timed sleeves
    state: SleeveState = field(default_factory=SleeveState)

    def reset(self, session: dt.date) -> None:
        if self.state.session != session:
            self.state = SleeveState(session=session)

    def step(self, now: dt.datetime, bars: List[Bar], price: float) -> List[Intent]:
        raise NotImplementedError

    def _close(self) -> List[Intent]:
        self.state.done = True
        if self.state.closed or not self.state.placed:
            return []
        self.state.closed = True
        return [Intent("close", self.name, reason="exit time")]


def _mins(a: int, b: int) -> int:
    m = (b // 100 * 60 + b % 100) - (a // 100 * 60 + a % 100)
    return m if m > 0 else m + 1440


@dataclass
class RangeBreakout(Sleeve):
    r0: int = 0
    r1: int = 0
    w1: int = 0
    x: int = 0
    target_r: float = 2.0
    be_r: float = 0.0
    cap_pct: Optional[float] = None
    buffer_pct: float = 0.0

    def step(self, now, bars, price):
        s = session_of(now)
        self.reset(s)
        out: List[Intent] = []
        t1, tw, tx = at(s, self.r1), at(s, self.w1), at(s, self.x)
        if now >= tx:
            return self._close()
        if now >= tw and self.state.placed and not self.state.cancelled:
            self.state.cancelled = True
            out.append(Intent("cancel", self.name, reason="entry window over"))
        if self.state.done or self.state.placed or not (t1 <= now < min(t1 + dt.timedelta(minutes=5), tw)):
            return out
        t0 = at(s, self.r0)
        rb = [b for b in bars if t0 <= b.t < t1]
        self.state.done = True
        if len(rb) < 0.6 * _mins(self.r0, self.r1):
            return [Intent("cancel", self.name, reason="range has too few bars")]
        hi, lo = max(b.h for b in rb), min(b.l for b in rb)
        if hi <= lo:
            return out
        buf = self.buffer_pct / 100 * price
        self.state.placed = True
        out.append(Intent("oco", self.name, hi=hi + buf, lo=lo - buf, risk_pct=self.weight,
                          stop_long=lo - buf, stop_short=hi + buf, target_r=self.target_r,
                          be_r=self.be_r, cap_pct=self.cap_pct, reason=f"range {lo:.2f}-{hi:.2f}"))
        return out


@dataclass
class Williams(Sleeve):
    k: float = 0.5
    start: int = 1805
    x: int = 1630

    def step(self, now, bars, price):
        s = session_of(now)
        self.reset(s)
        ta, tx = at(s, self.start), at(s, self.x)
        if now >= tx:
            return self._close()
        if self.state.done or not (ta <= now < ta + dt.timedelta(minutes=10)):
            return []
        # previous trading session (Friday for a Monday session), as in catalog_bt
        before = [b for b in bars if session_of(b.t) < s]
        prev = session_of(before[-1].t) if before else None
        pb = [b for b in before if session_of(b.t) == prev]
        self.state.done = True
        if len(pb) < 300:
            return []
        rng = max(b.h for b in pb) - min(b.l for b in pb)
        if rng <= 0:
            return []
        dist = self.k * rng
        self.state.placed = True
        # stop at the open, target far away: the trade ends at the stop or at 16:30
        return [Intent("oco", self.name, hi=price + dist, lo=price - dist, risk_pct=self.weight,
                       stop_long=price, stop_short=price, target_r=100.0,
                       reason=f"open {price:.2f} +/- {dist:.2f}")]


@dataclass
class Timed(Sleeve):
    enter: int = 1805
    leave: int = 200
    weekdays: tuple = (1, 2, 3, 4)  # NY weekday of the session date (Tue-Fri)

    def step(self, now, bars, price):
        s = session_of(now)
        self.reset(s)
        ta, tx = at(s, self.enter), at(s, self.leave)
        if now >= tx:
            return self._close()
        if self.state.done or not (ta <= now < ta + dt.timedelta(minutes=10)):
            return []
        self.state.done = True
        if s.weekday() not in self.weekdays:
            return []
        self.state.placed = True
        return [Intent("market", self.name, side=1, notional_x=self.weight, reason="session long")]


def portfolio(scale: float = 1.0) -> List[Sleeve]:
    """catalog_portfolio weights (costs A, each sleeve at 5% vol on 2008-2018), times `scale`."""
    return [
        Timed("asia", 0.83 * scale, enter=1805, leave=200),
        RangeBreakout("london_range", 0.25 * scale, r0=2000, r1=100, w1=1400, x=1400,
                      target_r=2.5, be_r=1.5, cap_pct=0.6, buffer_pct=0.02),
        RangeBreakout("london_30m", 0.25 * scale, r0=300, r1=330, w1=1200, x=1600, target_r=2.0),
        RangeBreakout("ny_orb15", 0.27 * scale, r0=930, r1=945, w1=1200, x=1600, target_r=2.0),
        Williams("williams", 0.32 * scale, k=0.5),
    ]
