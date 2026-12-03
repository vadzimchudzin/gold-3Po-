# Vendored from vadzimchudzin/aegis python/aegis_lab/live/shadow.py @ 3c3953f. Edit it there and run tools/sync-aegis.sh.
"""Forward test of candidate strategies on the live minute bars, with no orders on the account.

The research agent puts a candidate file into the shadow folder. The trader runs each file in it
on its own PaperBroker, fed with the same closed 1-minute bars the real sleeves see, in the same
order as the backtest (step on the bars so far, then fill the new bar). This is the "demo" stage
a candidate must pass before it may replace a live strategy: real time, real data, no money.

Closed trades and cash are kept in <folder>/<id>.result.json, so a restart loses only a trade
that was open at that moment.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import pathlib
from typing import Dict, List, Optional

from .broker import PaperBroker
from .engine import RiskLimits, RiskManager, RiskState, Trader
from .sleeves import Bar

RESCAN = dt.timedelta(minutes=10)


class _One:
    def __init__(self, cid: str, sleeve, equity: float, folder: pathlib.Path, history: List[Bar], spec: str = ""):
        self.cid, self.file, self.spec = cid, folder / f"{cid}.result.json", spec
        old = _read(self.file)
        if old.get("spec") != spec:  # results of an earlier, different candidate under this name
            old = {}
        start = float(old.get("start_equity") or equity)
        self.br = PaperBroker(float(old.get("cash") or start))
        self.br.closed = old.get("closed_raw") or []
        for b in history[-3000:]:  # warm the bar history only; nothing trades on the past
            self.br._bars.append(b)
        self.tr = Trader(self.br, [sleeve], RiskManager(RiskLimits(), RiskState()), None, log=lambda s: None)
        self.started = old.get("started") or (history[-1].t.isoformat() if history else None)
        self.start_equity = start
        self.last: Optional[dt.datetime] = history[-1].t if history else None
        self.name = sleeve.name
        self.error = ""

    def feed(self, bars: List[Bar]):
        for b in bars:
            if self.last is not None and b.t <= self.last:
                continue
            try:
                self.br.set_price(b.o)
                self.tr.step(b.t, self.br.bars(3000))
                self.br.feed(b)
            except Exception as e:  # a broken candidate must never touch the real sleeves
                self.error = repr(e)[:300]
            self.last = b.t
        if self.started is None and self.last is not None:
            self.started = self.last.isoformat()

    def result(self) -> dict:
        closed = [dict(c, opened=_iso(c["opened"]), closed=_iso(c["closed"])) for c in self.br.closed]
        eq = self.br.equity()
        return {"id": self.cid, "name": self.name, "started": self.started,
                "last_bar": self.last.isoformat() if self.last else None,
                "start_equity": self.start_equity, "equity": round(eq, 2),
                "return_pct": round((eq / self.start_equity - 1) * 100, 3) if self.start_equity else 0.0,
                "trades": len(closed), "pnl": round(sum(c["pnl"] for c in closed), 2),
                "open": len(self.br.positions()), "error": self.error,
                "trade_list": [{k: c[k] for k in ("sleeve", "side", "entry", "exit", "opened", "closed", "why", "pnl")}
                               for c in closed[-50:]]}

    def save(self):
        r = self.result()
        r["cash"] = self.br.cash  # open positions are not kept over a restart
        r["spec"] = self.spec
        r["closed_raw"] = [dict(c, opened=_iso(c["opened"]), closed=_iso(c["closed"])) for c in self.br.closed]
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(r, default=str), encoding="utf-8")
        tmp.replace(self.file)


def _iso(x):
    return x.isoformat() if hasattr(x, "isoformat") else x


def _read(p: pathlib.Path) -> dict:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


class Shadow:
    def __init__(self, folder, equity: float = 10_000.0, log=print):
        self.dir = pathlib.Path(folder)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.equity, self.log = equity, log
        self.runs: Dict[str, _One] = {}
        self.bad: Dict[str, str] = {}
        self._scanned: Optional[dt.datetime] = None
        self._mtimes: Dict[str, float] = {}

    def scan(self, history: List[Bar]):
        from aegis_studio.spec import SpecError, compile_spec

        files = {p.stem: p for p in self.dir.glob("*.json") if not p.name.endswith(".result.json")}
        for cid in list(self.runs):
            if cid not in files:
                self.runs.pop(cid)
                self.log(f"shadow: {cid} removed")
        for p in self.dir.glob("*.result.json"):  # a removed candidate's results must not reach the next one
            if p.name[: -len(".result.json")] not in files:
                p.unlink(missing_ok=True)
        self.bad = {k: v for k, v in self.bad.items() if k in files}
        for cid, p in files.items():
            m = p.stat().st_mtime
            if cid in self.runs and self._mtimes.get(cid) == m:
                continue
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                sleeve = compile_spec(raw)
            except (SpecError, ValueError, OSError) as e:
                self.bad[cid] = str(e)
                continue
            digest = hashlib.sha1(json.dumps(raw, sort_keys=True).encode()).hexdigest()[:16]
            self.runs[cid] = _One(cid, sleeve, self.equity, self.dir, history, digest)
            self._mtimes[cid] = m
            self.bad.pop(cid, None)
            self.log(f"shadow: forward test of {cid} ({sleeve.name}) started")

    def step(self, now: dt.datetime, bars: List[Bar]):
        if self._scanned is None or now - self._scanned >= RESCAN:
            self._scanned = now
            self.scan(bars)
        for r in self.runs.values():
            r.feed(bars)
            if now.minute % 5 == 0:
                r.save()

    def status(self) -> List[dict]:
        out = [{k: v for k, v in r.result().items() if k != "trade_list"} for r in self.runs.values()]
        out += [{"id": k, "error": v} for k, v in self.bad.items()]
        return out

    def save(self):
        for r in self.runs.values():
            r.save()
