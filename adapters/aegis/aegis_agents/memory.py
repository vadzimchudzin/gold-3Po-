# Vendored from vadzimchudzin/aegis python/aegis_lab/agents/memory.py @ aaf7ddb. Edit it there and run tools/sync-aegis.sh.
"""Trade memory: every finished trade and every day, kept in a folder the user picks.

    <folder>/trades.jsonl     one finished trade per line (id, strategy, side, entry, exit, P/L, why)
    <folder>/days.jsonl       one line per trading day: equity, day %, drawdown, trades, events
    <folder>/summary.json     statistics by strategy, weekday, hour and exit reason
    <folder>/summary.md       the same in words, for people and for the research agent

It reads only the trader's status file, so it can never change anything on the account.
"""
from __future__ import annotations

import datetime as dt
import json
import pathlib
from collections import defaultdict
from typing import Dict, List, Optional

WEEKDAYS = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]


class Memory:
    def __init__(self, folder):
        self.dir = pathlib.Path(folder)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.trades_file = self.dir / "trades.jsonl"
        self.days_file = self.dir / "days.jsonl"
        self._ids = {t["id"] for t in self.trades()}
        days = self._read(self.days_file)
        self._last_day = days[-1]["day"] if days else None
        self._day: Optional[dict] = None

    @staticmethod
    def _read(p: pathlib.Path) -> List[dict]:
        if not p.exists():
            return []
        out = []
        for line in p.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue  # a half-written line after a crash
        return out

    def trades(self) -> List[dict]:
        return self._read(self.trades_file)

    def days(self) -> List[dict]:
        return self._read(self.days_file)

    def observe(self, status: dict, context=None) -> List[dict]:
        """Take one status snapshot; return the trades that are new to memory. `context()` may add
        what was known when the trade closed (the stalkers' crowd index), stored with the trade."""
        new = []
        for t in status.get("trades") or []:
            key = t.get("id")
            if key is None or key in self._ids or t.get("pnl") is None:
                continue
            self._ids.add(key)
            if context:
                try:
                    mood = context()
                    if mood:
                        t = dict(t, mood=mood)
                except Exception:
                    pass
            new.append(t)
        if new:
            with self.trades_file.open("a", encoding="utf-8") as f:
                for t in new:
                    f.write(json.dumps(t, ensure_ascii=False, default=str) + "\n")
        self._observe_day(status)
        if new:
            self.write_summary()
        return new

    def _observe_day(self, s: dict):
        now = s.get("now")
        if not now or s.get("equity") is None:
            return
        # a trading day ends at 17:00 New York, like the session
        t = dt.datetime.fromisoformat(now)
        day = (t + dt.timedelta(hours=7)).date().isoformat()
        if self._day and self._day["day"] != day:
            self._close_day()
        if not self._day:
            self._day = {"day": day, "start_equity": s["equity"], "min_equity": s["equity"], "events": []}
        d = self._day
        d["equity"] = s["equity"]
        d["min_equity"] = min(d["min_equity"], s["equity"])
        d["dd_pct"] = round(s.get("dd_pct") or 0, 3)
        d["halted"] = s.get("halted") or ""
        seen = set(d["events"])
        d["events"] += [e for e in s.get("events") or [] if e[:10] == t.date().isoformat() and e not in seen]
        d["events"] = d["events"][-80:]

    def _close_day(self):
        d = self._day
        self._day = None
        if not d or d["day"] == self._last_day:
            return
        day_trades = [t for t in self.trades() if _session(t.get("closed")) == d["day"]]
        d["day_pct"] = round((d["equity"] / d["start_equity"] - 1) * 100, 3) if d["start_equity"] else 0
        d["trades"] = len(day_trades)
        d["pnl"] = round(sum(t["pnl"] for t in day_trades), 2)
        with self.days_file.open("a", encoding="utf-8") as f:
            f.write(json.dumps(d, ensure_ascii=False) + "\n")
        self._last_day = d["day"]

    def flush(self):
        """Write the day in progress (on shutdown)."""
        self._close_day()

    # ------------------------------------------------------------------ statistics
    def stats(self, last_n: Optional[int] = None) -> dict:
        ts = self.trades()
        if last_n:
            ts = ts[-last_n:]

        def group(key) -> Dict[str, dict]:
            g = defaultdict(lambda: {"trades": 0, "wins": 0, "pnl": 0.0, "r": 0.0, "r_n": 0})
            for t in ts:
                k = key(t)
                if k is None:
                    continue
                x = g[k]
                x["trades"] += 1
                x["wins"] += int(t["pnl"] > 0)
                x["pnl"] = round(x["pnl"] + t["pnl"], 2)
                r = r_multiple(t)
                if r is not None:
                    x["r"] = round(x["r"] + r, 3)
                    x["r_n"] += 1
            return dict(g)

        opened = lambda t: dt.datetime.fromisoformat(t["opened"]) if t.get("opened") else None
        return {
            "trades": len(ts), "pnl": round(sum(t["pnl"] for t in ts), 2),
            "wins": sum(t["pnl"] > 0 for t in ts),
            "by_strategy": group(lambda t: t["sleeve"]),
            "by_weekday": group(lambda t: WEEKDAYS[opened(t).weekday()] if opened(t) else None),
            "by_hour": group(lambda t: f"{opened(t).hour:02d}" if opened(t) else None),
            "by_exit": group(lambda t: t.get("why") or "unknown"),
            "by_side": group(lambda t: "long" if t["side"] > 0 else "short"),
        }

    def write_summary(self):
        st = self.stats()
        (self.dir / "summary.json").write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
        (self.dir / "summary.md").write_text(describe(st, self.stats(60)), encoding="utf-8")

    def recent_text(self, n: int = 10) -> str:
        lines = []
        for t in self.trades()[-n:]:
            lines.append(f"{t['closed'][:16]} {t['sleeve']} {'лонг' if t['side'] > 0 else 'шорт'} "
                         f"{t['lots']:.2f} {t['entry']:.2f}→{(t.get('exit') or 0):.2f} {t['why']} {t['pnl']:+.2f}")
        return "\n".join(lines) or "Сделок в памяти пока нет."


def _session(ts: Optional[str]) -> Optional[str]:
    if not ts:
        return None
    return (dt.datetime.fromisoformat(ts) + dt.timedelta(hours=7)).date().isoformat()


def r_multiple(t: dict) -> Optional[float]:
    sl0 = t.get("sl0") or t.get("sl")
    if not sl0 or t.get("exit") is None or abs(t["entry"] - sl0) < 1e-9:
        return None
    return t["side"] * (t["exit"] - t["entry"]) / abs(t["entry"] - sl0)


def describe(all_: dict, recent: dict) -> str:
    def rows(g: Dict[str, dict]) -> List[str]:
        out = []
        for k, x in sorted(g.items(), key=lambda kv: -kv[1]["trades"]):
            wr = x["wins"] / x["trades"] * 100 if x["trades"] else 0
            r = f", {x['r'] / x['r_n']:+.2f}R в среднем" if x["r_n"] else ""
            out.append(f"- {k}: {x['trades']} сделок, {wr:.0f}% в плюс, {x['pnl']:+.2f}{r}")
        return out

    s = ["# Память сделок Aegis", "",
         f"Всего {all_['trades']} сделок, итог {all_['pnl']:+.2f}.", "", "## По стратегиям", *rows(all_["by_strategy"]),
         "", "## Последние 60 сделок по стратегиям", *rows(recent["by_strategy"]),
         "", "## По дням недели (день входа)", *rows(all_["by_weekday"]),
         "", "## По часу входа, Нью-Йорк", *rows(all_["by_hour"]),
         "", "## По причине выхода", *rows(all_["by_exit"])]
    return "\n".join(s) + "\n"
