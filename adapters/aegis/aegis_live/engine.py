# Vendored from vadzimchudzin/aegis python/aegis_lab/live/engine.py @ ff17c63. Edit it there and run tools/sync-aegis.sh.
"""Trader + risk manager.

The trader turns sleeve intents into orders and manages open positions (OCO cancel, stop and
target from the real fill, break-even). The risk manager has the last word: it can shrink, block
or flatten, and its halts survive a restart through the state file.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import pathlib
from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional

from .broker import OZ_PER_LOT, Broker
from .sleeves import Intent, Sleeve, SleeveState, session_of


@dataclass
class RiskLimits:
    daily_loss_pct: float = 3.0  # flatten and stop for the rest of the session
    max_dd_pct: float = 25.0  # from peak equity: flatten and stop until a person resets
    # before that, smaller size: (drawdown %, size multiplier), checked from the deepest
    dd_ladder: tuple = ((10.0, 0.5), (15.0, 0.25))
    max_spread: float = 1.5  # $/oz: no new entries while the spread is wider
    max_lots: float = 5.0  # all open and pending volume together
    asia_stop_pct: float = 2.0  # disaster stop on the stopless Asia position
    max_risk_pct: float = 1.0  # any one trade


@dataclass
class RiskState:
    peak: float = 0.0
    day: Optional[str] = None
    day_start: float = 0.0
    halted: str = ""  # "" | "day" | "dd"


class RiskManager:
    def __init__(self, limits: RiskLimits, state: RiskState):
        self.lim, self.st = limits, state

    def update(self, now: dt.datetime, equity: float) -> Optional[str]:
        """Returns a reason to flatten everything, or None."""
        day = session_of(now).isoformat()
        if self.st.day != day:
            self.st.day, self.st.day_start = day, equity
            if self.st.halted == "day":
                self.st.halted = ""
        self.st.peak = max(self.st.peak, equity)
        if self.st.halted:
            return None
        if equity < self.st.day_start * (1 - self.lim.daily_loss_pct / 100):
            self.st.halted = "day"
            return f"daily loss over {self.lim.daily_loss_pct}%"
        if equity < self.st.peak * (1 - self.lim.max_dd_pct / 100):
            self.st.halted = "dd"
            return f"drawdown over {self.lim.max_dd_pct}% from peak {self.st.peak:.0f}"
        return None

    def entry_block(self, spread: float) -> Optional[str]:
        if self.st.halted:
            return f"halted ({self.st.halted})"
        if spread > self.lim.max_spread:
            return f"spread {spread:.2f} > {self.lim.max_spread}"
        return None

    def size_mult(self, equity: float) -> float:
        dd = (1 - equity / self.st.peak) * 100 if self.st.peak else 0.0
        m = 1.0
        for level, mult in sorted(self.lim.dd_ladder):
            if dd >= level:
                m = mult
        return m

    def cap_lots(self, lots: float, open_lots: float) -> float:
        return max(0.0, min(lots, self.lim.max_lots - open_lots))


@dataclass
class Book:
    """What the trader remembers per sleeve between minutes (persisted)."""
    pending: Dict[str, List[int]] = field(default_factory=dict)
    plan: Dict[str, dict] = field(default_factory=dict)  # target_r, be_r, cap_pct, risk per sleeve
    managed: Dict[str, int] = field(default_factory=dict)  # position id -> fill fixed (1)
    # sleeves whose orders/positions must be gone; retried every minute until the broker agrees
    must_close: List[str] = field(default_factory=list)
    must_cancel: List[str] = field(default_factory=list)


@dataclass
class Control:
    """Commands from a person (the app's buttons), read from a control file each minute."""
    paused: bool = False  # no new entries; open trades are still managed and closed on time
    flatten: bool = False  # one-shot: close everything now
    reset_halt: bool = False  # one-shot: clear a drawdown halt


class Trader:
    def __init__(self, broker: Broker, sleeves: List[Sleeve], risk: RiskManager,
                 state_path: Optional[pathlib.Path] = None, log=print):
        self.b, self.sleeves, self.risk, self.path, self.log = broker, sleeves, risk, state_path, log
        self.book = Book()
        self.control = Control()
        self.events: List[str] = []
        self.trades: List[dict] = []  # finished trades, newest last, for the trade memory
        self._seen: dict = {}
        self.last_step: Optional[dt.datetime] = None
        self.last_bar: Optional[dt.datetime] = None
        self.stale_after = dt.timedelta(minutes=5)
        self._load()

    # ---------------------------------------------------------------- persistence
    def _load(self):
        if not self.path or not self.path.exists():
            return
        d = json.loads(self.path.read_text(encoding="utf-8"))
        self.risk.st = RiskState(**d.get("risk", {}))
        bk = d.get("book", {})
        self.book = Book(bk.get("pending", {}), bk.get("plan", {}), bk.get("managed", {}),
                         bk.get("must_close", []), bk.get("must_cancel", []))
        for s in self.sleeves:
            st = d.get("sleeves", {}).get(s.name)
            if st:
                st["session"] = dt.date.fromisoformat(st["session"]) if st.get("session") else None
                s.state = SleeveState(**st)

    def save(self):
        if not self.path:
            return
        sl = {}
        for s in self.sleeves:
            x = asdict(s.state)
            x["session"] = x["session"].isoformat() if x["session"] else None
            sl[s.name] = x
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"risk": asdict(self.risk.st), "book": asdict(self.book), "sleeves": sl}), encoding="utf-8")
        tmp.replace(self.path)

    def _say(self, now, msg):
        line = f"{now:%Y-%m-%d %H:%M} NY  {msg}"
        self.events.append(line)
        del self.events[:-500]
        self.log(line)

    # ---------------------------------------------------------------- one minute
    def step(self, now: dt.datetime, bars) -> None:
        self.last_step = now
        self.last_bar = bars[-1].t if bars else None
        c = self.control
        if c.reset_halt:
            c.reset_halt = False
            if self.risk.st.halted:
                self._say(now, f"halt '{self.risk.st.halted}' cleared by a person; peak reset to equity")
                self.risk.st.halted = ""
                self.risk.st.peak = self.b.equity()
        if c.flatten:
            c.flatten = False
            self._say(now, "flatten requested by a person")
            self.flatten(now)
        eq = self.b.equity()
        why = self.risk.update(now, eq)
        if why:
            self._say(now, f"RISK: {why}. Flattening everything.")
            self.flatten(now)
        self._sweep(now)
        self._manage(now)
        self._protect(now)
        self._record(now)
        price = self.b.price()
        session = session_of(now)
        for s in self.sleeves:
            st = s.state
            if st.session and st.session != session and st.placed and not st.closed:
                # the session ended before the sleeve's exit time (early close, holiday, outage)
                st.closed = True
                self._apply(now, Intent("close", s.name, reason="session ended before exit time"))
        fresh = bool(bars) and now - bars[-1].t <= self.stale_after
        for s in self.sleeves:
            for it in s.step(now, bars, price):
                if it.kind in ("oco", "market"):
                    if c.paused:
                        self._say(now, f"{it.sleeve}: skip entry, paused by a person")
                        continue
                    if not fresh:
                        self._say(now, f"{it.sleeve}: skip entry, no fresh bars "
                                       f"(last {bars[-1].t if bars else 'none'})")
                        continue
                self._apply(now, it)
        self.save()

    def _sweep(self, now):
        """Retry closes and cancels the broker refused or that got lost in a restart."""
        pos, ords = self.b.positions(), self.b.orders()
        for sleeve in list(self.book.must_close):
            left = [p for p in pos if p.sleeve == sleeve]
            for o in ords:
                if o.sleeve == sleeve:
                    self.b.cancel(o.id)
            for p in left:
                if self.b.close(p.id):
                    self._say(now, f"{sleeve}: retried close of {p.id}")
            if not left and not any(o.sleeve == sleeve for o in self.b.orders()):
                self.book.must_close.remove(sleeve)
        for sleeve in list(self.book.must_cancel):
            mine = [o for o in ords if o.sleeve == sleeve]
            for o in mine:
                self.b.cancel(o.id)
            if not any(o.sleeve == sleeve for o in self.b.orders()):
                self.book.must_cancel.remove(sleeve)
        # pending OCO legs that vanished without a fill (expired, rejected, removed by hand)
        live = {o.id for o in self.b.orders()}
        for sleeve, ids in list(self.book.pending.items()):
            if ids and not any(i in live for i in ids) and not any(p.sleeve == sleeve for p in pos):
                self.book.pending.pop(sleeve)

    def _record(self, now):
        """Note every position that disappeared since the last minute as a finished trade."""
        live = {p.id: p for p in self.b.positions()}
        for pid, p in self._seen.items():
            if pid in live:
                continue
            how = None
            try:
                how = self.b.closed_trade(pid) if hasattr(self.b, "closed_trade") else None
            except Exception:
                how = None
            how = how or {}
            sl0 = self.book.plan.get(p.sleeve, {}).get("sl0") if isinstance(self.book.plan.get(p.sleeve), dict) else None
            t = {"id": pid, "sleeve": p.sleeve, "side": p.side, "lots": p.lots, "entry": p.entry,
                 "sl": p.sl, "tp": p.tp, "opened": p.opened.isoformat(),
                 "closed": (how.get("closed") or now).isoformat(), "exit": how.get("exit"),
                 "pnl": how.get("pnl"), "why": how.get("why", "unknown")}
            if sl0:
                t["sl0"] = sl0
            self.trades.append(t)
            del self.trades[:-200]
            pnl = f"{t['pnl']:+.2f}" if t["pnl"] is not None else "?"
            self._say(now, f"{p.sleeve}: trade {pid} closed ({t['why']}), P/L {pnl}")
        self._seen = live

    def _protect(self, now):
        """Every position must carry a stop. One without (a restart lost its plan, the broker
        dropped the modify) gets the disaster stop."""
        for p in self.b.positions():
            if p.sl:
                continue
            sl = p.entry * (1 - p.side * self.risk.lim.asia_stop_pct / 100)
            if self.b.modify(p.id, sl, p.tp):
                self._say(now, f"{p.sleeve}: position {p.id} had no stop, set {sl:.2f}")

    def flatten(self, now):
        for o in self.b.orders():
            self.b.cancel(o.id)
        for p in self.b.positions():
            self.b.close(p.id)
        self.book.pending.clear()

    def _open_lots(self) -> float:
        return sum(p.lots for p in self.b.positions()) + sum(o.lots for o in self.b.orders())

    def _lots(self, x: float) -> float:
        step = self.b.lot_step()
        return math.floor(x / step + 1e-9) * step

    def _apply(self, now, it: Intent):
        if it.kind == "cancel":
            if it.sleeve not in self.book.must_cancel:
                self.book.must_cancel.append(it.sleeve)
            for o in self.b.orders():
                if o.sleeve == it.sleeve:
                    self.b.cancel(o.id)
                    self._say(now, f"{it.sleeve}: cancel unfilled order ({it.reason})")
            self.book.pending.pop(it.sleeve, None)
            return
        if it.kind == "close":
            if it.sleeve not in self.book.must_close:
                self.book.must_close.append(it.sleeve)
            for o in self.b.orders():
                if o.sleeve == it.sleeve:
                    self.b.cancel(o.id)
            for p in self.b.positions():
                if p.sleeve == it.sleeve:
                    self.b.close(p.id)
                    self._say(now, f"{it.sleeve}: close {'long' if p.side > 0 else 'short'} ({it.reason})")
            self.book.pending.pop(it.sleeve, None)
            return
        block = self.risk.entry_block(self.b.spread())
        if block:
            self._say(now, f"{it.sleeve}: skip entry, {block}")
            return
        eq = self.b.equity()
        mult = self.risk.size_mult(eq)
        if mult < 1:
            self._say(now, f"{it.sleeve}: size x{mult} (drawdown ladder)")
        if it.kind == "market" and it.risk_pct > 0 and (it.stop_long if it.side > 0 else it.stop_short):
            # market entry with a real stop: sized on risk, stop and target re-set from the fill
            px = self.b.price()
            stop = it.stop_long if it.side > 0 else it.stop_short
            risk_oz = it.side * (px - stop)
            if it.cap_pct:
                risk_oz = min(risk_oz, it.cap_pct / 100 * px)
            if risk_oz <= 0:
                self._say(now, f"{it.sleeve}: stop on the wrong side of price, skipped")
                return
            pct = min(it.risk_pct, self.risk.lim.max_risk_pct)
            lots = self._lots(self.risk.cap_lots(mult * pct / 100 * eq / (risk_oz * OZ_PER_LOT), self._open_lots()))
            if lots <= 0:
                self._say(now, f"{it.sleeve}: size below one lot step, skipped")
                return
            if self.b.market(it.sleeve, it.side, lots, px - it.side * risk_oz):
                self.book.plan[it.sleeve] = {"target_r": it.target_r, "be_r": it.be_r, "cap_pct": it.cap_pct,
                                             "stop_long": it.stop_long, "stop_short": it.stop_short}
                self._say(now, f"{it.sleeve}: {'buy' if it.side > 0 else 'sell'} {lots:.2f} lots at ~{px:.2f} ({it.reason})")
            return
        if it.kind == "market":
            px = self.b.price()
            lots = self._lots(self.risk.cap_lots(mult * it.notional_x * eq / (px * OZ_PER_LOT), self._open_lots()))
            if lots <= 0:
                return
            sl = px * (1 - it.side * self.risk.lim.asia_stop_pct / 100)
            if self.b.market(it.sleeve, it.side, lots, sl):
                self._say(now, f"{it.sleeve}: {'buy' if it.side > 0 else 'sell'} {lots:.2f} lots at ~{px:.2f} ({it.reason})")
            return
        # OCO stop pair, sized on the wider leg so neither side risks more than risk_pct
        # a leg with level 0 is switched off (long-only or short-only strategies)
        use_long, use_short = it.hi > 0, it.lo > 0
        r_long = it.hi - it.stop_long if use_long else 0.0
        r_short = it.stop_short - it.lo if use_short else 0.0
        if it.cap_pct:
            r_long = min(r_long, it.cap_pct / 100 * it.hi)
            r_short = min(r_short, it.cap_pct / 100 * it.lo)
        risk_oz = max(r_long, r_short)
        if (use_long and r_long <= 0) or (use_short and r_short <= 0):
            return
        if risk_oz <= 0:
            return
        pct = min(it.risk_pct, self.risk.lim.max_risk_pct)
        want = mult * pct / 100 * eq / (risk_oz * OZ_PER_LOT)
        lots = self._lots(self.risk.cap_lots(want, self._open_lots()) / 1.0)
        if lots <= 0:
            self._say(now, f"{it.sleeve}: size below one lot step, skipped")
            return
        ids = []
        a = self.b.buy_stop(it.sleeve, it.hi, lots, it.hi - r_long, it.hi + it.target_r * r_long) if use_long else None
        c = self.b.sell_stop(it.sleeve, it.lo, lots, it.lo + r_short, it.lo - it.target_r * r_short) if use_short else None
        ids = [x for x in (a, c) if x]
        self.book.pending[it.sleeve] = ids
        self.book.plan[it.sleeve] = {"target_r": it.target_r, "be_r": it.be_r, "cap_pct": it.cap_pct,
                                     "stop_long": it.stop_long, "stop_short": it.stop_short}
        self._say(now, f"{it.sleeve}: OCO {lots:.2f} lots, buy {it.hi:.2f} / sell {it.lo:.2f} ({it.reason})")

    def _manage(self, now):
        """OCO cancel, stop/target from the real fill, break-even."""
        pos = self.b.positions()
        live_ids = {o.id for o in self.b.orders()}
        for sleeve, ids in list(self.book.pending.items()):
            if any(p.sleeve == sleeve for p in pos):
                for oid in ids:
                    if oid in live_ids:
                        self.b.cancel(oid)
                self.book.pending.pop(sleeve)
        last = self.b.bars(1)
        for p in pos:
            plan = self.book.plan.get(p.sleeve)
            if not plan:
                continue
            key = str(p.id)
            stop0 = plan["stop_long"] if p.side == 1 else plan["stop_short"]
            if key not in self.book.managed:
                risk = abs(p.entry - stop0)
                if plan.get("cap_pct") and risk > plan["cap_pct"] / 100 * p.entry:
                    risk = plan["cap_pct"] / 100 * p.entry
                sl = p.entry - p.side * risk
                tp = p.entry + p.side * plan["target_r"] * risk
                self.b.modify(p.id, sl, tp)
                self.book.managed[key] = risk
                self._say(now, f"{p.sleeve}: filled {'long' if p.side > 0 else 'short'} {p.lots:.2f} at {p.entry:.2f}, stop {sl:.2f}, target {tp:.2f}")
                continue
            be = plan.get("be_r") or 0
            risk = self.book.managed[key]
            if be and last and (p.side * (p.sl - p.entry) < 0):
                best = last[-1].h if p.side == 1 else last[-1].l
                if p.side * (best - p.entry) >= be * risk:
                    self.b.modify(p.id, p.entry, p.tp)
                    self._say(now, f"{p.sleeve}: stop to break-even at {p.entry:.2f}")
        live = {str(p.id) for p in pos}
        self.book.managed = {k: v for k, v in self.book.managed.items() if k in live}

    # ---------------------------------------------------------------- status for the app
    def status(self) -> dict:
        st = self.risk.st
        eq = self.b.equity()
        return {
            "now": self.last_step.isoformat() if self.last_step else None,
            "last_bar": self.last_bar.isoformat() if self.last_bar else None,
            "equity": eq, "peak": st.peak, "day_start": st.day_start,
            "day_pct": (eq / st.day_start - 1) * 100 if st.day_start else 0.0,
            "dd_pct": (1 - eq / st.peak) * 100 if st.peak else 0.0,
            "size_mult": self.risk.size_mult(eq), "halted": st.halted,
            "spread": self.b.spread(), "paused": self.control.paused,
            "limits": asdict(self.risk.lim),
            "sleeves": [{"name": s.name, "weight": s.weight,
                         "session": s.state.session.isoformat() if s.state.session else None,
                         "done": s.state.done, "placed": s.state.placed, "closed": s.state.closed}
                        for s in self.sleeves],
            "orders": [asdict(o) for o in self.b.orders()],
            "positions": [dict(asdict(p), opened=p.opened.isoformat()) for p in self.b.positions()],
            "events": self.events[-60:],
            "trades": self.trades[-50:],
        }

    # ---------------------------------------------------------------- report
    def report(self, now) -> str:
        eq = self.b.equity()
        st = self.risk.st
        pos = self.b.positions()
        lines = [f"Aegis {now:%Y-%m-%d %H:%M} NY. Equity {eq:,.2f}, today "
                 f"{(eq / st.day_start - 1) * 100 if st.day_start else 0:+.2f}%, from peak "
                 f"{(eq / st.peak - 1) * 100 if st.peak else 0:+.2f}%."
                 + (f" HALTED ({st.halted})." if st.halted else "")]
        for p in pos:
            lines.append(f"open: {p.sleeve} {'long' if p.side > 0 else 'short'} {p.lots:.2f} at {p.entry:.2f}, stop {p.sl:.2f}")
        lines += self.events[-20:]
        return "\n".join(lines)
