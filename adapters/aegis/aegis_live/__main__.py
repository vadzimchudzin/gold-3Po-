# Vendored from vadzimchudzin/aegis python/aegis_lab/live/__main__.py @ ff17c63. Edit it there and run tools/sync-aegis.sh.
"""Run the autonomous trader.

Demo / live (Windows with the MetaTrader 5 terminal installed and logged in, or pass the login):
    python -m aegis_live --broker mt5 --login 123 --password ... --server RoboForex-Demo

Replay on history with simulated fills (CSV or parquet of New York 1-minute bars t,o,h,l,c):
    python -m aegis_live --broker paper --replay bars.parquet --start 2026-01-01

Environment: AEGIS_REPORT_WEBHOOK, if set, receives the daily report as JSON {"text": ...}.
"""

from __future__ import annotations

import sys
import argparse
import datetime as dt
import json
import os
import pathlib
import time
import urllib.request

from .broker import MT5Broker, PaperBroker
from .engine import Control, RiskLimits, RiskManager, RiskState, Trader
from .sleeves import Bar, portfolio


def _sleeves(a):
    if not getattr(a, "strategies", None):
        return portfolio(a.scale)
    from aegis_studio.spec import load_dir
    from .broker import register

    sl = load_dir(a.strategies, a.scale)
    if not sl:
        raise SystemExit(f"no enabled strategies in {a.strategies}")
    register([s.name for s in sl])
    return sl

NY = None


def ny_now() -> dt.datetime:
    from zoneinfo import ZoneInfo

    return dt.datetime.now(ZoneInfo("America/New_York")).replace(tzinfo=None, second=0, microsecond=0)


def post_report(text: str) -> None:
    url = os.environ.get("AEGIS_REPORT_WEBHOOK")
    print(text, flush=True)
    if not url:
        return
    try:
        req = urllib.request.Request(url, json.dumps({"text": text}).encode(),
                                     {"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=10).read()
    except Exception as e:  # a report must never stop trading
        print(f"report webhook failed: {e}", flush=True)


def read_control(path: pathlib.Path, trader: Trader) -> None:
    """The app writes {"paused": bool, "flatten": bool, "reset_halt": bool, "stop": bool, "seq": n}.
    One-shot commands are applied once per new seq. `stop` ends the process after the current
    minute; open trades stay on the account with their stops and are picked up on the next start."""
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    c = trader.control
    c.paused = bool(d.get("paused", False))
    seq = d.get("seq")
    if seq is not None and seq != getattr(trader, "_seq", None):
        trader._seq = seq
        c.flatten = c.flatten or bool(d.get("flatten"))
        c.reset_halt = c.reset_halt or bool(d.get("reset_halt"))
        if d.get("stop"):
            trader.stop_requested = True


def write_status(path: pathlib.Path, trader: Trader, extra: dict) -> None:
    try:
        d = trader.status()
    except Exception as e:  # the terminal went away mid-read
        d = {"error": repr(e)}
    d.update(extra, written=dt.datetime.now(dt.timezone.utc).isoformat())
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, default=str), encoding="utf-8")
    tmp.replace(path)


def load_bars(path: str):
    import pandas as pd

    p = pathlib.Path(path)
    df = pd.read_parquet(p) if p.suffix == ".parquet" else pd.read_csv(p, index_col=0, parse_dates=True)
    df = df.rename(columns={"open": "o", "high": "h", "low": "l", "close": "c"})
    return [Bar(t.to_pydatetime(), o, h, l, c) for t, o, h, l, c in
            zip(df.index, df.o.to_numpy(), df.h.to_numpy(), df.l.to_numpy(), df.c.to_numpy())]


def replay(trader: Trader, broker: PaperBroker, bars, report_every_day=False):
    for b in bars:
        broker.set_price(b.o)
        trader.step(b.t, broker.bars(3000))
        broker.feed(b)
        if report_every_day and b.t.hour == 17 and b.t.minute == 5:
            print(trader.report(b.t))
    return broker


def main() -> None:
    for stream in (sys.stdout, sys.stderr):  # Windows consoles default to cp1252; logs carry Cyrillic and emoji
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--broker", choices=["mt5", "paper"], default="paper")
    ap.add_argument("--replay")
    ap.add_argument("--start")
    ap.add_argument("--equity", type=float, default=10_000)
    ap.add_argument("--scale", type=float, default=1.0, help="multiplies every sleeve's size")
    ap.add_argument("--state", default=str(pathlib.Path.home() / "aegis-live-state.json"))
    ap.add_argument("--login", type=int)
    ap.add_argument("--password", default=os.environ.get("AEGIS_MT5_PASSWORD"))
    ap.add_argument("--server")
    ap.add_argument("--symbol", default="XAUUSD")
    ap.add_argument("--server-offset", type=int, default=7, help="broker server time minus New York")
    ap.add_argument("--daily-loss", type=float, default=3.0)
    ap.add_argument("--max-dd", type=float, default=25.0)
    ap.add_argument("--max-spread", type=float, default=1.5)
    ap.add_argument("--max-lots", type=float, default=5.0)
    ap.add_argument("--status", help="write a status JSON here every minute (for the app)")
    ap.add_argument("--control", help="read pause / flatten / reset commands from this JSON")
    ap.add_argument("--strategies", help="folder of strategy files (default: the five built-in sleeves)")
    ap.add_argument("--shadow", help="folder of candidate strategies to forward-test on live bars, no orders")
    ap.add_argument("--allow-real", action="store_true", help="trade on a real (non-demo) account")
    a = ap.parse_args()
    lim = RiskLimits(daily_loss_pct=a.daily_loss, max_dd_pct=a.max_dd, max_spread=a.max_spread,
                     max_lots=a.max_lots)

    if a.broker == "paper":
        if not a.replay:
            raise SystemExit("paper broker needs --replay")
        bars = load_bars(a.replay)
        if a.start:
            bars = [b for b in bars if b.t >= dt.datetime.fromisoformat(a.start)]
        br = PaperBroker(a.equity)
        tr = Trader(br, _sleeves(a), RiskManager(lim, RiskState()), None, log=lambda s: None)
        replay(tr, br, bars, report_every_day=False)
        by = {}
        for c in br.closed:
            by.setdefault(c["sleeve"], []).append(c["pnl"])
        for k, v in sorted(by.items()):
            print(f"{k:14s} trades {len(v):4d}  pnl {sum(v):+10.2f}  win {sum(x > 0 for x in v) / len(v):.0%}")
        print(f"equity {a.equity:,.0f} -> {br.equity():,.2f}")
        return

    try:  # Windows has no time-zone database; without it every session time would be wrong
        ny_now()
    except Exception as e:
        raise SystemExit(f"New York time zone unavailable ({e!r}): pip install tzdata")
    import MetaTrader5 as mt5

    kw = {k: v for k, v in (("login", a.login), ("password", a.password), ("server", a.server)) if v}
    if not mt5.initialize(**kw):
        raise SystemExit(f"MT5 initialize failed: {mt5.last_error()}")
    acc = mt5.account_info()
    demo = int(getattr(acc, "trade_mode", 0)) == getattr(mt5, "ACCOUNT_TRADE_MODE_DEMO", 0)
    if not demo and not a.allow_real:
        raise SystemExit(f"account #{acc.login} on {acc.server} is not a demo account; "
                         f"pass --allow-real to trade it")
    br = MT5Broker(mt5, a.symbol, a.server_offset)
    tr = Trader(br, _sleeves(a), RiskManager(lim, RiskState()), pathlib.Path(a.state))
    status = pathlib.Path(a.status) if a.status else None
    control = pathlib.Path(a.control) if a.control else None
    extra = {"account": int(acc.login), "server": acc.server, "demo": demo, "scale": a.scale,
             "currency": acc.currency, "pid": os.getpid(), "problems": []}
    shadow = None
    if a.shadow:
        from .shadow import Shadow

        shadow = Shadow(a.shadow, br.equity(), log=lambda s: print(s, flush=True))
    clock = br.check_clock()
    if clock:
        extra["problems"].append(clock)
        print("WARNING:", clock, flush=True)
    post_report(f"Aegis trader started on {acc.server} #{acc.login} ({'demo' if demo else 'REAL'}), "
                f"equity {br.equity():,.2f}, scale {a.scale}.")
    last, fails = None, 0
    while True:
        now = ny_now()
        if control:
            read_control(control, tr)
        if now != last:
            last = now
            try:
                if not mt5.terminal_info() or not getattr(mt5.terminal_info(), "connected", True):
                    raise ConnectionError("terminal not connected to the broker")
                bars = br.bars(3000)
                tr.step(now, bars)
                fails = 0
                if shadow:
                    try:
                        shadow.step(now, bars)
                        extra["shadow"] = shadow.status()
                    except Exception as e:  # the forward test must never stop trading
                        print(f"{now} shadow failed: {e!r}", flush=True)
                extra["problems"] = [p for p in extra["problems"] if not p.startswith("step")]
                if now.hour == 17 and now.minute == 5:
                    post_report(tr.report(now))
            except Exception as e:
                fails += 1
                msg = f"step failed {fails}x: {e!r}"
                print(f"{now} {msg}", flush=True)
                extra["problems"] = [p for p in extra["problems"] if not p.startswith("step")] + [msg]
                if fails in (3, 30, 300):
                    post_report(f"Aegis: {msg}. Reconnecting to MT5.")
                mt5.shutdown()
                time.sleep(min(30, 2 * fails))
                mt5.initialize(**kw)
            if status:
                write_status(status, tr, extra)
        if getattr(tr, "stop_requested", False):
            tr.save()
            if shadow:
                shadow.save()
            extra["stopped"] = True
            if status:
                write_status(status, tr, extra)
            post_report("Aegis trader stopped by a person. Open trades keep their stops.")
            mt5.shutdown()
            return
        time.sleep(1.0)


if __name__ == "__main__":
    main()
