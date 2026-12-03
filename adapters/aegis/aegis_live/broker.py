# Vendored from vadzimchudzin/aegis python/aegis_lab/live/broker.py @ 3c3953f. Edit it there and run tools/sync-aegis.sh.
"""Brokers the trader can drive: PaperBroker (simulated fills on 1-minute bars, same rules as the
backtest) and MT5Broker (a MetaTrader 5 terminal, for the RoboForex demo or live account).

Every order carries the sleeve name in its comment and the sleeve's magic number, so the trader
finds its own orders again after a restart and never touches anything else on the account.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Dict, List, Optional

from .sleeves import Bar

OZ_PER_LOT = 100.0
MAGIC_BASE = 26120200
SLEEVE_IDS = {"asia": 1, "london_range": 2, "london_30m": 3, "ny_orb15": 4, "williams": 5}


def sleeve_id(name: str) -> int:
    """Stable id 10..99 for a strategy-file name (the five original sleeves keep 1..5)."""
    import zlib

    return SLEEVE_IDS.get(name) or 10 + zlib.crc32(name.encode()) % 90


def register(names) -> None:
    """Give every strategy a magic number before trading; two names on one number is an error,
    because the trader would then mistake one strategy's orders for the other's."""
    seen = {}
    for n in names:
        i = sleeve_id(n)
        if i in seen and seen[i] != n:
            raise ValueError(f"strategies {seen[i]!r} and {n!r} share magic {MAGIC_BASE + i}; rename one")
        seen[i] = n
    for n, i in ((v, k) for k, v in seen.items()):
        SLEEVE_IDS.setdefault(n, i)


def magic(sleeve: str) -> int:
    return MAGIC_BASE + sleeve_id(sleeve)


@dataclass
class Order:
    id: int
    sleeve: str
    side: int
    level: float
    lots: float
    sl: float
    tp: float


@dataclass
class Position:
    id: int
    sleeve: str
    side: int
    entry: float
    lots: float
    sl: float
    tp: float
    opened: dt.datetime


class Broker:
    def equity(self) -> float: ...
    def spread(self) -> float: ...
    def price(self) -> float: ...
    def orders(self) -> List[Order]: ...
    def positions(self) -> List[Position]: ...
    def buy_stop(self, sleeve, level, lots, sl, tp) -> Optional[int]: ...
    def sell_stop(self, sleeve, level, lots, sl, tp) -> Optional[int]: ...
    def market(self, sleeve, side, lots, sl) -> Optional[int]: ...
    def cancel(self, order_id) -> bool: ...
    def modify(self, pos_id, sl, tp) -> bool: ...
    def close(self, pos_id) -> bool: ...
    def bars(self, n: int) -> List[Bar]: ...
    def lot_step(self) -> float:
        return 0.01


class PaperBroker(Broker):
    """Fills like catalog_bt: a stop order fills at its level, or at the open if price gapped
    through it; a stop loss is checked from the fill bar on, a target from the next bar on; a bar
    touching both counts as the stop. Cost is a fixed $/oz round trip plus slippage on stops."""

    def __init__(self, equity: float = 10_000.0, cost_rt: float = 0.12, slip: float = 0.03,
                 spread: float = 0.3):
        self.cash = equity
        self.cost_rt, self.slip, self._spread = cost_rt, slip, spread
        self._orders: Dict[int, Order] = {}
        self._pos: Dict[int, Position] = {}
        self._fill_bar: Dict[int, dt.datetime] = {}
        self._sl0: Dict[int, float] = {}
        self._next = 1
        self._bars: List[Bar] = []
        self._px = 0.0
        self.now: Optional[dt.datetime] = None
        self.closed: List[dict] = []

    # -- market data
    def feed(self, bar: Bar) -> None:
        """Run one 1-minute bar through the pending orders and positions, then store it."""
        self.now = bar.t
        self._px = bar.o
        for oid in sorted(self._orders):
            o = self._orders.get(oid)
            if o is None:
                continue
            hit = bar.h >= o.level if o.side == 1 else bar.l <= o.level
            if hit:
                fill = max(o.level, bar.o) if o.side == 1 else min(o.level, bar.o)
                fill += o.side * self.slip
                del self._orders[oid]
                pid = self._new_id()
                self._pos[pid] = Position(pid, o.sleeve, o.side, fill, o.lots, o.sl, o.tp, bar.t)
                self._fill_bar[pid] = bar.t
                self._sl0[pid] = o.sl
        for pid in list(self._pos):
            p = self._pos[pid]
            first = self._fill_bar.get(pid) == bar.t
            if p.sl:
                gap = (not first) and (bar.o <= p.sl if p.side == 1 else bar.o >= p.sl)
                touch = bar.l <= p.sl if p.side == 1 else bar.h >= p.sl
                if gap or touch:
                    self._exit(pid, (bar.o if gap else p.sl) - p.side * self.slip, "stop")
                    continue
            if p.tp and not first and (bar.h >= p.tp if p.side == 1 else bar.l <= p.tp):
                self._exit(pid, p.tp, "target")
        self._bars.append(bar)
        self._px = bar.c

    def set_price(self, px: float) -> None:
        self._px = px

    def _new_id(self) -> int:
        self._next += 1
        return self._next

    def _exit(self, pid: int, px: float, why: str) -> None:
        p = self._pos.pop(pid)
        pnl = (p.side * (px - p.entry) - self.cost_rt) * p.lots * OZ_PER_LOT
        self.cash += pnl
        self.closed.append({"id": pid, "sleeve": p.sleeve, "side": p.side, "entry": p.entry, "exit": px,
                            "opened": p.opened, "closed": self.now, "why": why, "pnl": pnl,
                            "lots": p.lots, "sl0": self._sl0.pop(pid, p.sl)})

    def closed_trade(self, pos_id) -> Optional[dict]:
        for c in reversed(self.closed):
            if c.get("id") == pos_id:
                return {"exit": c["exit"], "closed": c["closed"], "pnl": c["pnl"], "why": c["why"]}
        return None

    # -- Broker
    def equity(self):
        return self.cash + sum((p.side * (self._px - p.entry)) * p.lots * OZ_PER_LOT
                               for p in self._pos.values())

    def spread(self):
        return self._spread

    def price(self):
        return self._px

    def orders(self):
        return list(self._orders.values())

    def positions(self):
        return list(self._pos.values())

    def _stop(self, sleeve, side, level, lots, sl, tp):
        oid = self._new_id()
        self._orders[oid] = Order(oid, sleeve, side, level, lots, sl, tp)
        return oid

    def buy_stop(self, sleeve, level, lots, sl, tp):
        return self._stop(sleeve, 1, level, lots, sl, tp)

    def sell_stop(self, sleeve, level, lots, sl, tp):
        return self._stop(sleeve, -1, level, lots, sl, tp)

    def market(self, sleeve, side, lots, sl):
        pid = self._new_id()
        self._pos[pid] = Position(pid, sleeve, side, self._px, lots, sl, 0.0, self.now)
        self._fill_bar[pid] = None
        return pid

    def cancel(self, order_id):
        return self._orders.pop(order_id, None) is not None

    def modify(self, pos_id, sl, tp):
        p = self._pos.get(pos_id)
        if p is None:
            return False
        p.sl, p.tp = sl, tp
        return True

    def close(self, pos_id):
        if pos_id not in self._pos:
            return False
        self._exit(pos_id, self._px, "time")
        return True

    def bars(self, n):
        return self._bars[-n:]


class MT5Broker(Broker):
    """MetaTrader 5 terminal. Needs a hedging account: the sleeves overlap in time and may hold
    opposite positions. Server time is New York + `server_offset` hours (RoboForex: 7)."""

    def __init__(self, mt5, symbol: str = "XAUUSD", server_offset: int = 7, deviation: int = 30):
        self.mt5, self.symbol, self.off, self.dev = mt5, symbol, server_offset, deviation
        acc = mt5.account_info()
        if acc is None:
            raise RuntimeError(f"MT5 not logged in: {mt5.last_error()}")
        if int(getattr(acc, "margin_mode", 2)) != getattr(mt5, "ACCOUNT_MARGIN_MODE_RETAIL_HEDGING", 2):
            raise RuntimeError("The account must be a hedging account (sleeves overlap in time)")
        if not mt5.symbol_select(symbol, True):
            raise RuntimeError(f"{symbol} is not available on this account")
        self.info = mt5.symbol_info(symbol)
        self.last_retcode = None
        import time as _t

        self.sleep = _t.sleep

    def check_clock(self, utc_now=None) -> Optional[str]:
        """Server time must be New York + offset (RoboForex: +7 all year). Returns a problem or None.
        Only meaningful while ticks are flowing (not on weekends)."""
        from zoneinfo import ZoneInfo

        t = self.mt5.symbol_info_tick(self.symbol)
        if t is None or not t.time:
            return None
        utc_now = utc_now or dt.datetime.now(dt.timezone.utc)
        tick_utc_naive = dt.datetime.utcfromtimestamp(int(t.time))  # MT5 stamps server wall time as epoch
        if (utc_now.replace(tzinfo=None) - tick_utc_naive).total_seconds() < -86400:
            return None
        ny = utc_now.astimezone(ZoneInfo("America/New_York")).replace(tzinfo=None)
        age = abs((tick_utc_naive - dt.timedelta(hours=self.off)) - ny).total_seconds()
        if age > 600 and abs(age - 3600 * round(age / 3600)) < 600:
            return (f"server clock is not New York +{self.off} h (off by {round(age / 3600)} h); "
                    f"set --server-offset")
        return None

    def _fill(self):
        allowed = int(self.info.filling_mode)
        if allowed & 2:
            return self.mt5.ORDER_FILLING_IOC
        if allowed & 1:
            return self.mt5.ORDER_FILLING_FOK
        return self.mt5.ORDER_FILLING_RETURN

    def _mine(self, x) -> Optional[str]:
        m = int(x.magic)
        for k, v in SLEEVE_IDS.items():
            if m == MAGIC_BASE + v:
                return k
        return None

    OK = (10008, 10009, 10010)  # placed, done, done partially
    TRANSIENT = (10004, 10012, 10020, 10021, 10024, 10031)  # requote, timeout, price changed,
    # off quotes, too many requests, no connection: worth another try with a fresh price
    INVALID_PRICE = (10015, 10016)  # invalid price / stops: a stop level the market already passed

    def _send(self, req, tries: int = 3) -> Optional[int]:
        sleep = self.sleep
        self.last_retcode = None
        for i in range(tries):
            if req.get("action") == self.mt5.TRADE_ACTION_DEAL and "price" in req:
                t = self.mt5.symbol_info_tick(self.symbol)
                buy = req["type"] == self.mt5.ORDER_TYPE_BUY
                req["price"] = t.ask if buy else t.bid
            r = self.mt5.order_send(req)
            code = None if r is None else int(r.retcode)
            self.last_retcode = code
            if code in self.OK:
                return int(r.order or r.deal or 1)
            print(f"order try {i + 1} failed: {req} -> {None if r is None else (r.retcode, r.comment)}", flush=True)
            if code is not None and code not in self.TRANSIENT:
                return None
            sleep(0.5 * (i + 1))
        return None

    def _rnd(self, px: float) -> float:
        return round(px, int(self.info.digits))

    def equity(self):
        return float(self.mt5.account_info().equity)

    def spread(self):
        t = self.mt5.symbol_info_tick(self.symbol)
        return float(t.ask - t.bid)

    def price(self):
        return float(self.mt5.symbol_info_tick(self.symbol).bid)

    def lot_step(self):
        return float(self.info.volume_step)

    def orders(self):
        out = []
        for o in self.mt5.orders_get(symbol=self.symbol) or ():
            s = self._mine(o)
            if s:
                side = 1 if o.type == self.mt5.ORDER_TYPE_BUY_STOP else -1
                out.append(Order(int(o.ticket), s, side, float(o.price_open), float(o.volume_current),
                                 float(o.sl), float(o.tp)))
        return out

    def positions(self):
        out = []
        for p in self.mt5.positions_get(symbol=self.symbol) or ():
            s = self._mine(p)
            if s:
                side = 1 if p.type == self.mt5.POSITION_TYPE_BUY else -1
                t = dt.datetime.utcfromtimestamp(int(p.time)) - dt.timedelta(hours=self.off)
                out.append(Position(int(p.ticket), s, side, float(p.price_open), float(p.volume),
                                    float(p.sl), float(p.tp), t))
        return out

    def _pending(self, sleeve, typ, level, lots, sl, tp):
        """A stop order whose level the market already passed is refused by the server. The
        backtest fills such a stop at the bar's open, so do the same: enter at market, keep the
        stop and target, and only if the stop is still on the right side of the price."""
        oid = self._send_pending(sleeve, typ, level, lots, sl, tp)
        if oid is not None or self.last_retcode not in self.INVALID_PRICE:
            return oid
        t = self.mt5.symbol_info_tick(self.symbol)
        side = 1 if typ == self.mt5.ORDER_TYPE_BUY_STOP else -1
        px = t.ask if side == 1 else t.bid
        if side * (px - level) < 0 or side * (px - sl) <= 0:
            return None
        print(f"{sleeve}: stop {level} already passed, entering at market {px}", flush=True)
        return self._send({"action": self.mt5.TRADE_ACTION_DEAL, "symbol": self.symbol, "volume": lots,
                           "type": self.mt5.ORDER_TYPE_BUY if side == 1 else self.mt5.ORDER_TYPE_SELL,
                           "price": px, "sl": self._rnd(sl), "tp": self._rnd(tp) if tp else 0.0,
                           "deviation": self.dev, "magic": magic(sleeve), "comment": f"aegis {sleeve}",
                           "type_time": self.mt5.ORDER_TIME_GTC, "type_filling": self._fill()})

    def _send_pending(self, sleeve, typ, level, lots, sl, tp):
        return self._send({"action": self.mt5.TRADE_ACTION_PENDING, "symbol": self.symbol,
                           "volume": lots, "type": typ, "price": self._rnd(level),
                           "sl": self._rnd(sl), "tp": self._rnd(tp) if tp else 0.0,
                           "magic": magic(sleeve), "comment": f"aegis {sleeve}",
                           "type_time": self.mt5.ORDER_TIME_GTC,
                           "type_filling": self.mt5.ORDER_FILLING_RETURN})

    def buy_stop(self, sleeve, level, lots, sl, tp):
        return self._pending(sleeve, self.mt5.ORDER_TYPE_BUY_STOP, level, lots, sl, tp)

    def sell_stop(self, sleeve, level, lots, sl, tp):
        return self._pending(sleeve, self.mt5.ORDER_TYPE_SELL_STOP, level, lots, sl, tp)

    def market(self, sleeve, side, lots, sl):
        t = self.mt5.symbol_info_tick(self.symbol)
        return self._send({"action": self.mt5.TRADE_ACTION_DEAL, "symbol": self.symbol, "volume": lots,
                           "type": self.mt5.ORDER_TYPE_BUY if side == 1 else self.mt5.ORDER_TYPE_SELL,
                           "price": t.ask if side == 1 else t.bid, "sl": self._rnd(sl) if sl else 0.0,
                           "deviation": self.dev, "magic": magic(sleeve), "comment": f"aegis {sleeve}",
                           "type_time": self.mt5.ORDER_TIME_GTC, "type_filling": self._fill()})

    def cancel(self, order_id):
        return self._send({"action": self.mt5.TRADE_ACTION_REMOVE, "order": int(order_id)}) is not None

    def modify(self, pos_id, sl, tp):
        return self._send({"action": self.mt5.TRADE_ACTION_SLTP, "symbol": self.symbol,
                           "position": int(pos_id), "sl": self._rnd(sl), "tp": self._rnd(tp) if tp else 0.0}) is not None

    def closed_trade(self, pos_id) -> Optional[dict]:
        """How a position ended, from the deal history: exit price, time, net P/L with costs."""
        try:
            deals = self.mt5.history_deals_get(position=int(pos_id)) or ()
        except Exception:
            return None
        out = [d for d in deals if int(d.entry) in (1, 3)]  # DEAL_ENTRY_OUT, OUT_BY
        if not out:
            return None
        vol = sum(float(d.volume) for d in out) or 1.0
        pnl = sum(float(d.profit) + float(getattr(d, "commission", 0)) + float(getattr(d, "swap", 0))
                  + float(getattr(d, "fee", 0)) for d in deals)
        last = max(out, key=lambda d: int(d.time))
        reason = {3: "stop", 4: "target"}.get(int(getattr(last, "reason", -1)), "exit")
        return {"exit": sum(float(d.price) * float(d.volume) for d in out) / vol,
                "closed": dt.datetime.utcfromtimestamp(int(last.time)) - dt.timedelta(hours=self.off),
                "pnl": pnl, "why": reason}

    def close(self, pos_id):
        for p in self.mt5.positions_get(ticket=int(pos_id)) or ():
            t = self.mt5.symbol_info_tick(self.symbol)
            buy = p.type == self.mt5.POSITION_TYPE_BUY
            return self._send({"action": self.mt5.TRADE_ACTION_DEAL, "symbol": self.symbol,
                               "volume": float(p.volume), "position": int(p.ticket),
                               "type": self.mt5.ORDER_TYPE_SELL if buy else self.mt5.ORDER_TYPE_BUY,
                               "price": t.bid if buy else t.ask, "deviation": self.dev,
                               "magic": int(p.magic), "comment": "aegis exit",
                               "type_time": self.mt5.ORDER_TIME_GTC, "type_filling": self._fill()}) is not None
        return False

    def bars(self, n):
        rates = self.mt5.copy_rates_from_pos(self.symbol, self.mt5.TIMEFRAME_M1, 1, n)  # closed bars
        off = dt.timedelta(hours=self.off)
        return [Bar(dt.datetime.utcfromtimestamp(int(r["time"])) - off, float(r["open"]),
                    float(r["high"]), float(r["low"]), float(r["close"])) for r in (rates if rates is not None else [])]
