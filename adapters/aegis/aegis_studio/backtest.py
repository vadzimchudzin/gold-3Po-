# Vendored from vadzimchudzin/aegis python/aegis_lab/studio/backtest.py @ ff17c63. Edit it there and run tools/sync-aegis.sh.
"""Backtest strategy files on 1-minute history with the live Trader and RiskManager.

    python -m aegis_studio.backtest --strategies strategies/ --bars m1.parquet \
        --from 2021-01-01 --to 2026-11-30 --equity 10000 --cost 0.12 --slip 0.03 --json out.json

Nothing here is a second engine: bars go through the same Trader that trades the account, with
a PaperBroker in place of MT5. The result has totals, a per-strategy split, yearly returns,
the daily equity curve and every trade, so the app can draw it.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import pathlib
import sys
from typing import Callable, List, Optional

from aegis_live.broker import PaperBroker
from aegis_live.engine import RiskLimits, RiskManager, RiskState, Trader
from aegis_live.sleeves import Bar, Sleeve
from .spec import SpecError, compile_spec, load_dir


def _csv_bars(p: pathlib.Path, server_offset: int) -> List[Bar]:
    """CSV without pandas, so the packaged app stays small. MT5 export (<DATE> <TIME> <OPEN>...,
    server time) is shifted back `server_offset` hours; a plain time,o,h,l,c file is NY time."""
    import csv

    with p.open(encoding="utf-8-sig", errors="replace", newline="") as f:
        sample = f.read(4096)
        f.seek(0)
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        rows = csv.reader(f, dialect)
        head = [h.strip().strip("<>").lower() for h in next(rows)]
        ix = {h: i for i, h in enumerate(head)}
        mt5 = "date" in ix and "time" in ix
        shift = dt.timedelta(hours=server_offset if mt5 else 0)
        pick = lambda *ks: next(ix[k] for k in ks if k in ix)
        io, ih, il, ic = pick("open", "o"), pick("high", "h"), pick("low", "l"), pick("close", "c")
        it = None if mt5 else pick("time", "t", "datetime", "date")
        out = []
        for r in rows:
            if not r:
                continue
            ts = f"{r[ix['date']]} {r[ix['time']]}" if mt5 else r[it]
            t = dt.datetime.fromisoformat(ts.strip().replace(".", "-", 2).replace("T", " ")[:19]) - shift
            out.append(Bar(t, float(r[io]), float(r[ih]), float(r[il]), float(r[ic])))
    out.sort(key=lambda b: b.t)
    return out


def load_bars(path, start=None, end=None, server_offset: int = 7) -> List[Bar]:
    """1-minute bars on New York time from the research parquet (needs pandas) or a CSV:
    an MT5 \"Bars\" export (<DATE> <TIME> <OPEN> <HIGH> <LOW> <CLOSE>, server time) or time,o,h,l,c."""
    p = pathlib.Path(path)
    if p.suffix.lower() != ".parquet":
        bars = _csv_bars(p, server_offset)
        lo = dt.datetime.fromisoformat(start) if start else None
        hi = dt.datetime.fromisoformat(end) + dt.timedelta(days=1) if end else None
        return [b for b in bars if (lo is None or b.t >= lo) and (hi is None or b.t < hi)]
    import pandas as pd

    df = pd.read_parquet(p)
    if start:
        df = df.loc[start:]
    if end:
        df = df.loc[:end]
    return [Bar(t.to_pydatetime(), float(o), float(h), float(l), float(c)) for t, o, h, l, c in
            zip(df.index, df.o.to_numpy(), df.h.to_numpy(), df.l.to_numpy(), df.c.to_numpy())]


def run(sleeves: List[Sleeve], bars: List[Bar], equity=10_000.0, cost=0.12, slip=0.03, spread=0.3,
        limits: Optional[RiskLimits] = None, progress: Optional[Callable[[float], None]] = None) -> dict:
    br = PaperBroker(equity, cost_rt=cost, slip=slip, spread=spread)
    log: List[str] = []
    tr = Trader(br, sleeves, RiskManager(limits or RiskLimits(), RiskState()), None, log=log.append)
    curve, day, peak, mdd = [], None, equity, 0.0
    n = len(bars)
    for i, b in enumerate(bars):
        br.set_price(b.o)
        tr.step(b.t, br.bars(3000))
        br.feed(b)
        d = b.t.date()
        if d != day:
            day = d
            e = br.equity()
            curve.append((d.isoformat(), round(e, 2)))
            peak = max(peak, e)
            mdd = max(mdd, 1 - e / peak)
        if progress and i % 50_000 == 0:
            progress(i / n)
    return summarize(br, curve, equity, mdd, bars, log)


def summarize(br, curve, equity, mdd, bars, log) -> dict:
    end = br.equity()
    trades = [{"sleeve": c["sleeve"], "side": c["side"], "entry": round(c["entry"], 2),
               "exit": round(c["exit"], 2), "lots": round(c["lots"], 2), "why": c["why"],
               "opened": c["opened"].isoformat(), "closed": c["closed"].isoformat(),
               "pnl": round(c["pnl"], 2)} for c in br.closed]
    yrs = max((bars[-1].t - bars[0].t).days / 365.25, 1e-9) if bars else 1.0
    rets = [b[1] / a[1] - 1 for a, b in zip(curve, curve[1:]) if a[1]]
    sharpe = 0.0
    if len(rets) > 2:
        m = sum(rets) / len(rets)
        sd = (sum((r - m) ** 2 for r in rets) / (len(rets) - 1)) ** 0.5
        sharpe = m / sd * 365 ** 0.5 if sd else 0.0
    by = {}
    for t in trades:
        s = by.setdefault(t["sleeve"], {"trades": 0, "wins": 0, "pnl": 0.0})
        s["trades"] += 1
        s["wins"] += int(t["pnl"] > 0)
        s["pnl"] = round(s["pnl"] + t["pnl"], 2)
    years, last = {}, equity
    for d, e in curve:
        y = d[:4]
        years.setdefault(y, [last, e])
        years[y][1] = e
        last = e
    wins = [t["pnl"] for t in trades if t["pnl"] > 0]
    loss = [-t["pnl"] for t in trades if t["pnl"] < 0]
    return {
        "start_equity": equity, "end_equity": round(end, 2),
        "return_pct": round((end / equity - 1) * 100, 2),
        # a yearly rate from less than a quarter of data is noise (and overflows on a few days)
        "cagr_pct": (round(((end / equity) ** (1 / yrs) - 1) * 100, 2) if end > 0 else -100.0) if yrs >= 0.25
        else round((end / equity - 1) * 100, 2),
        "max_dd_pct": round(mdd * 100, 2), "sharpe": round(sharpe, 2),
        "trades": len(trades), "win_rate_pct": round(len(wins) / len(trades) * 100, 1) if trades else 0.0,
        "profit_factor": round(sum(wins) / sum(loss), 2) if loss else None,
        "by_strategy": by,
        "by_year_pct": {y: round((b / a - 1) * 100, 2) for y, (a, b) in years.items()},
        "risk_events": [e for e in log if "RISK" in e][:50],
        "curve": curve, "trade_list": trades,
    }


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):  # Windows consoles default to cp1252; logs carry Cyrillic and emoji
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--strategies", help="folder of *.json strategy files")
    ap.add_argument("--file", action="append", default=[], help="one strategy file (repeatable)")
    ap.add_argument("--check", action="store_true", help="only check the strategy files and exit")
    ap.add_argument("--bars", help="1-minute parquet, NY time index, columns o h l c")
    ap.add_argument("--server-offset", type=int, default=7, help="MT5 CSV: server time minus New York")
    ap.add_argument("--from", dest="start")
    ap.add_argument("--to", dest="end")
    ap.add_argument("--equity", type=float, default=10_000)
    ap.add_argument("--cost", type=float, default=0.12, help="$/oz round trip")
    ap.add_argument("--slip", type=float, default=0.03, help="$/oz on stop fills")
    ap.add_argument("--spread", type=float, default=0.3, help="$/oz, for the max-spread gate")
    ap.add_argument("--scale", type=float, default=1.0)
    ap.add_argument("--max-dd", type=float, default=25.0)
    ap.add_argument("--daily-loss", type=float, default=3.0)
    ap.add_argument("--json", help="write the full result here (stdout if omitted)")
    ap.add_argument("--progress", action="store_true", help="print 'progress 0.42' lines to stderr")
    a = ap.parse_args(argv)
    try:
        sleeves = load_dir(a.strategies, a.scale) if a.strategies else []
        for f in a.file:
            sleeves.append(compile_spec(json.loads(pathlib.Path(f).read_text(encoding="utf-8")), a.scale))
    except (SpecError, json.JSONDecodeError, OSError) as e:
        print(json.dumps({"error": str(e)}))
        return 2
    if a.check:
        print(json.dumps({"ok": True, "strategies": [s.name for s in sleeves]}))
        return 0
    if not sleeves:
        print(json.dumps({"error": "no enabled strategies"}))
        return 2
    if not a.bars:
        print(json.dumps({"error": "--bars is needed"}))
        return 2
    try:
        bars = load_bars(a.bars, a.start, a.end, a.server_offset)
    except Exception as e:  # unreadable file: tell the app why instead of a traceback
        print(json.dumps({"error": f"cannot read {a.bars}: {e}"}))
        return 2
    if not bars:
        print(json.dumps({"error": "no bars in that date range"}))
        return 2
    prog = (lambda f: print(f"progress {f:.3f}", file=sys.stderr, flush=True)) if a.progress else None
    res = run(sleeves, bars, a.equity, a.cost, a.slip, a.spread,
              RiskLimits(max_dd_pct=a.max_dd, daily_loss_pct=a.daily_loss), prog)
    res["from"], res["to"] = bars[0].t.isoformat(), bars[-1].t.isoformat()
    out = json.dumps(res)
    if a.json:
        pathlib.Path(a.json).write_text(out, encoding="utf-8")
        print(json.dumps({k: v for k, v in res.items() if k not in ("curve", "trade_list")}, indent=1))
    else:
        print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
