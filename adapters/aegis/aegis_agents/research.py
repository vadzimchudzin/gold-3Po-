# Vendored from vadzimchudzin/aegis python/aegis_lab/agents/research.py @ 42b8a64. Edit it there and run tools/sync-aegis.sh.
"""Research agent: looks for a better version of a strategy and proves it out of sample.

Steps for one strategy file:
  1. Variants: the base, each tunable setting moved one step up and down (one at a time, so the
     search stays small and hard to overfit), plus up to three variants a language model proposes
     from the trade memory. Every variant must pass the same schema check as a hand-made file.
  2. Each variant is backtested once over the whole history on the live engine. The engine is
     causal, so its result in a given year does not depend on later years.
  3. Walk-forward: for every test year Y with three full years before it, pick the variant with
     the best return-to-drawdown over Y-3..Y-1 and record what it made in Y. The base strategy's
     results in the same years are the benchmark.
  4. Pass only if choosing this way beat the base out of sample, made money in at least 3 of 4
     test years, and the final pick (best on the last three years) does not draw down much more.
  5. A passing candidate goes to the forward test on live bars (the "demo" stage). Only after
     that, and only after a person answers "да" in Telegram, does it replace the live file.

Language models never choose the winner: numbers do.
"""
from __future__ import annotations

import copy
import datetime as dt
import json
import pathlib
from typing import Callable, Dict, List, Optional

from aegis_studio.backtest import run as backtest
from aegis_studio.spec import SpecError, compile_spec, parse

TRAIN_YEARS = 3
MIN_TRADES_PER_YEAR = 8
MARGIN_PCT = 1.0  # walk-forward must beat the base by this many % points in total
DD_WORSE = 1.25


# ---------------------------------------------------------------------------------- variants
def _get(d, path):
    for k in path:
        if not isinstance(d, dict) or k not in d:
            return None
        d = d[k]
    return d


def _set(d, path, v):
    for k in path[:-1]:
        d = d.setdefault(k, {})
    d[path[-1]] = v


def _shift(hhmm: str, minutes: int) -> str:
    h, m = map(int, hhmm.split(":"))
    t = (h * 60 + m + minutes) % 1440
    return f"{t // 60:02d}:{t % 60:02d}"


def neighbours(spec: dict) -> List[tuple]:
    """(label, variant) for each tunable setting moved one step, one at a time."""
    et = spec["entry"]["type"]
    steps = []  # (path, kind, step, lo)
    steps.append((("target", "r"), "mul", 0.25, 0.5))
    steps.append((("breakeven_r",), "add", 0.5, 0.0))
    steps.append((("exit_at",), "time", 60, None))
    if et == "range_breakout":
        steps += [(("entry", "buffer_pct"), "add", 0.02, 0.0), (("entry", "range", "to"), "time", 30, None),
                  (("stop", "cap_pct"), "mul", 0.25, 0.1)]
    elif et == "volatility_breakout":
        steps += [(("entry", "k"), "add", 0.1, 0.1), (("entry", "at"), "time", 30, None)]
    else:
        steps += [(("entry", "at"), "time", 30, None)]
    out = []
    for path, kind, step, lo in steps:
        cur = _get(spec, path)
        if cur is None:
            if path == ("breakeven_r",):
                cur = 0.0
            elif path == ("entry", "buffer_pct"):
                cur = 0.0
            else:
                continue
        if path == ("target", "r") and cur == 0:
            continue
        for sign in (-1, 1):
            if kind == "time":
                v = _shift(cur, sign * step)
            elif kind == "mul":
                v = round(cur * (1 + sign * step), 3)
            else:
                v = round(cur + sign * step, 3)
            if kind != "time" and lo is not None and v < lo:
                continue
            if v == cur:
                continue
            var = copy.deepcopy(spec)
            _set(var, path, v)
            try:
                parse(var)
            except SpecError:
                continue
            out.append((f"{'.'.join(path)} {cur}→{v}", var))
    return out


def model_variants(chat, spec: dict, memory_md: str, base: dict) -> List[tuple]:
    """Up to three variants a model proposes; anything that does not parse is dropped."""
    if not chat:
        return []
    ys = ", ".join(f"{y}: {v:+.1f}%" for y, v in base["by_year_pct"].items())
    prompt = (
        "Ты исследователь торговых стратегий на золоте (XAUUSD, минутки, время Нью-Йорка). "
        "Ниже стратегия в JSON, её результат по годам и статистика живых сделок. Предложи до трёх "
        "изменений, которые могут улучшить её вне выборки: дни недели, время, фильтр диапазона "
        "(entry.min_range_usd / max_range_usd), направление, цель, безубыток. Размер риска не меняй. "
        'Ответ строго JSON: [{"why": "...", "strategy": {...полный JSON стратегии...}}].\n\n'
        f"Стратегия:\n{json.dumps(spec, ensure_ascii=False)}\n\nПо годам: {ys}\n\nПамять сделок:\n{memory_md[:4000]}")
    try:
        raw = chat([{"role": "user", "content": prompt}])
        items = json.loads(raw[raw.find("["): raw.rfind("]") + 1])
    except Exception:
        return []
    out = []
    for it in items[:3]:
        v = it.get("strategy") if isinstance(it, dict) else None
        if not isinstance(v, dict):
            continue
        v["name"] = spec["name"]
        v.setdefault("sizing", spec.get("sizing"))
        v["sizing"] = spec.get("sizing")  # the model may not touch size
        try:
            parse(v)
        except SpecError:
            continue
        if v != spec:
            out.append((f"модель: {str(it.get('why', ''))[:120]}", v))
    return out


# ------------------------------------------------------------------------------ evaluation
def yearly(res: dict) -> Dict[str, dict]:
    """Return % and max drawdown % per calendar year from the daily curve."""
    out: Dict[str, dict] = {}
    curve = res["curve"]
    prev = res["start_equity"]
    for y in sorted({d[:4] for d, _ in curve}):
        pts = [e for d, e in curve if d[:4] == y]
        peak, dd = prev, 0.0
        for e in pts:
            peak = max(peak, e)
            dd = max(dd, 1 - e / peak)
        trades = sum(1 for t in res["trade_list"] if t["closed"][:4] == y)
        out[y] = {"ret": (pts[-1] / prev - 1) * 100 if prev else 0.0, "dd": dd * 100, "trades": trades}
        prev = pts[-1]
    return out


def score(years: Dict[str, dict], span: List[str]) -> Optional[float]:
    if any(y not in years for y in span):
        return None
    if sum(years[y]["trades"] for y in span) < MIN_TRADES_PER_YEAR * len(span):
        return None
    ret = sum(years[y]["ret"] for y in span)
    dd = max(max(years[y]["dd"] for y in span), 1.0)
    return ret / dd


def walk_forward(variants: List[dict], full_years: List[str]) -> dict:
    """variants: [{label, years}] with variants[0] the base. Returns per-test-year picks."""
    rows = []
    for i, y in enumerate(full_years):
        if i < TRAIN_YEARS:
            continue
        train = full_years[i - TRAIN_YEARS:i]
        best, best_s = 0, score(variants[0]["years"], train)
        for j, v in enumerate(variants):
            s = score(v["years"], train)
            if s is not None and (best_s is None or s > best_s + 1e-9):
                best, best_s = j, s
        rows.append({"test": y, "train": f"{train[0]}–{train[-1]}", "pick": variants[best]["label"],
                     "pick_ret": round(variants[best]["years"].get(y, {}).get("ret", 0.0), 2),
                     "base_ret": round(variants[0]["years"].get(y, {}).get("ret", 0.0), 2)})
    return {"rows": rows, "wf_total": round(sum(r["pick_ret"] for r in rows), 2),
            "base_total": round(sum(r["base_ret"] for r in rows), 2),
            "wf_positive_years": sum(r["pick_ret"] > 0 for r in rows)}


def window_returns(res: dict, sessions: int, last_days: int = 3 * 365) -> dict:
    """Spread of returns over `sessions` trading days, for judging the forward test."""
    curve = res["curve"][-last_days:]
    rets = sorted((curve[i + sessions][1] / curve[i][1] - 1) * 100 for i in range(len(curve) - sessions) if curve[i][1])
    if not rets:
        return {}
    q = lambda p: round(rets[min(len(rets) - 1, int(p * len(rets)))], 3)
    trades = len([t for t in res["trade_list"] if t["closed"] >= curve[0][0]])
    return {"sessions": sessions, "p5": q(0.05), "median": q(0.5), "p95": q(0.95),
            "trades_per_window": round(trades / max(len(curve), 1) * sessions, 2)}


def research(spec: dict, bars, chat=None, memory_md: str = "", equity: float = 10_000.0, cost: float = 0.12,
             demo_sessions: int = 10, progress: Callable[[str], None] = lambda s: None,
             should_stop: Callable[[], bool] = lambda: False) -> dict:
    parse(spec)
    progress(f"{spec['name']}: базовый прогон")
    base_res = backtest([compile_spec(spec)], bars, equity=equity, cost=cost)
    cands = [("база", spec)] + neighbours(spec) + model_variants(chat, spec, memory_md, base_res)
    results = [{"label": "база", "spec": spec, "res": base_res}]
    for i, (label, v) in enumerate(cands[1:], 1):
        if should_stop():
            raise InterruptedError("research stopped")
        progress(f"{spec['name']}: вариант {i}/{len(cands) - 1}: {label}")
        results.append({"label": label, "spec": v, "res": backtest([compile_spec(v)], bars, equity=equity, cost=cost)})
    for r in results:
        r["years"] = yearly(r["res"])
    last_bar = bars[-1].t
    all_years = sorted(results[0]["years"])
    # a year counts as a test year when it has at least ~3 months; train years must be full
    full = [y for y in all_years if y != str(bars[0].t.year) or bars[0].t <= dt.datetime(int(y), 1, 15)]
    wf = walk_forward(results, full)
    last3 = [y for y in full if y != str(last_bar.year)][-TRAIN_YEARS:] if last_bar.month < 12 else full[-TRAIN_YEARS:]
    pick, pick_s = 0, score(results[0]["years"], last3)
    for j, r in enumerate(results):
        s = score(r["years"], last3)
        if s is not None and (pick_s is None or s > pick_s + 1e-9):
            pick, pick_s = j, s
    chosen = results[pick]
    tests = len(wf["rows"])
    checks = {
        "walk_forward_beats_base": wf["wf_total"] >= wf["base_total"] + MARGIN_PCT,
        "profitable_test_years": tests > 0 and wf["wf_positive_years"] >= max(1, round(tests * 0.75)),
        "new_version": pick != 0,
        "drawdown_not_worse": chosen["res"]["max_dd_pct"] <= results[0]["res"]["max_dd_pct"] * DD_WORSE + 0.5,
    }
    table = [{"label": r["label"], "return_pct": r["res"]["return_pct"], "max_dd_pct": r["res"]["max_dd_pct"],
              "sharpe": r["res"]["sharpe"], "trades": r["res"]["trades"],
              "by_year": {y: round(v["ret"], 2) for y, v in r["years"].items()}} for r in results]
    return {
        "strategy": spec["name"], "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "bars": [bars[0].t.isoformat(), last_bar.isoformat()], "variants": table, "walk_forward": wf,
        "pick": chosen["label"], "candidate": chosen["spec"] if pick else None, "checks": checks,
        "passed": all(checks.values()),
        "expect": window_returns(chosen["res"], demo_sessions),
        "base_expect": window_returns(results[0]["res"], demo_sessions),
    }


def describe(r: dict) -> str:
    wf = r["walk_forward"]
    lines = [f"Исследование {r['strategy']}: {len(r['variants'])} вариантов, данные {r['bars'][0][:10]} – {r['bars'][1][:10]}.",
             f"Walk-forward (3 года подбор → 1 год проверка): выбор {wf['wf_total']:+.1f}% против базы {wf['base_total']:+.1f}%, "
             f"в плюс {wf['wf_positive_years']} из {len(wf['rows'])} лет."]
    for row in wf["rows"]:
        lines.append(f"  {row['test']}: подбор на {row['train']} → «{row['pick']}» {row['pick_ret']:+.1f}% (база {row['base_ret']:+.1f}%)")
    ok = {"walk_forward_beats_base": "лучше базы вне выборки", "profitable_test_years": "прибыль в большинстве лет",
          "new_version": "есть изменение", "drawdown_not_worse": "просадка не хуже"}
    lines.append("Проверки: " + ", ".join(f"{'✓' if v else '✗'} {ok[k]}" for k, v in r["checks"].items()))
    if r["passed"]:
        e = r["expect"]
        lines.append(f"Кандидат: «{r['pick']}». Дальше проверка на живых данных {e.get('sessions', '?')} сессий без денег. "
                     f"Ожидание за это время: медиана {e.get('median', 0):+.2f}%, плохой случай {e.get('p5', 0):+.2f}%.")
    else:
        lines.append("Кандидата нет: текущая версия остаётся.")
    return "\n".join(lines)
