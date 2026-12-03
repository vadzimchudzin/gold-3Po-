# Vendored from vadzimchudzin/aegis python/aegis_lab/agents/lab.py @ 3c3953f. Edit it there and run tools/sync-aegis.sh.
"""The lab: runs the research agent and walks a candidate through the gates to the account.

    research (walk-forward on history)  ->  forward test on live bars, no orders ("shadow")
        ->  ready: a person sends /promote <name> and answers "да"  ->  live strategy file
        replaced (the old one kept in strategy-history/), trader restarted.

Nothing reaches the account without all three: walk-forward pass, `demo_sessions` sessions of
forward test that did not fall below the backtest's bad case, and a person's "да".
/rollback <name> puts the previous file back the same way.

One research job at a time, in a background thread, so the operator stays responsive.
"""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import shutil
import threading
from typing import Callable, Dict, Optional

STATE = "lab.json"


def _now():
    return dt.datetime.now(dt.timezone.utc)


class Lab:
    def __init__(self, cfg: dict, folder, notify: Callable[[str], None], restart: Callable[[str], None],
                 chat=None, memory=None, log=print, now=_now, run_research=None, load_bars=None):
        self.strategies = pathlib.Path(cfg["strategies_dir"])
        self.shadow = pathlib.Path(cfg["shadow_dir"])
        self.history = pathlib.Path(cfg.get("history_dir") or self.strategies.with_name("strategy-history"))
        self.bars_file = cfg.get("bars")
        self.every = dt.timedelta(days=float(cfg.get("every_days", 7)))
        self.sessions = int(cfg.get("demo_sessions", 10))
        self.cost = float(cfg.get("cost", 0.12))
        self.dir = pathlib.Path(folder) / "research"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.shadow.mkdir(parents=True, exist_ok=True)
        self.notify, self.restart, self.chat, self.memory, self.log, self.now = notify, restart, chat, memory, log, now
        if run_research is None:
            from .research import research as run_research
        if load_bars is None:
            from aegis_studio.backtest import load_bars
        self._research, self._load_bars = run_research, load_bars
        self.state = self._load()
        self.job: Optional[threading.Thread] = None
        self.progress = ""
        self._stop = False

    # ------------------------------------------------------------------ state
    def _load(self) -> dict:
        try:
            return json.loads((self.dir / STATE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"last_run": None, "candidates": {}}

    def _save(self):
        tmp = self.dir / (STATE + ".tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.dir / STATE)

    def live_files(self) -> Dict[str, pathlib.Path]:
        out = {}
        for p in sorted(self.strategies.glob("*.json")):
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if d.get("enabled", True) and d.get("name"):
                out[d["name"]] = p
        return out

    # --------------------------------------------------------------- research
    def busy(self) -> bool:
        return bool(self.job and self.job.is_alive())

    def start(self, names=None, why="по расписанию") -> str:
        if self.busy():
            return f"Исследование уже идёт: {self.progress}"
        if not self.bars_file or not pathlib.Path(self.bars_file).exists():
            return "Нет файла истории минуток для исследования. Укажите его в разделе «Агенты»."
        files = self.live_files()
        if names:
            missing = [n for n in names if n not in files]
            if missing:
                return f"Нет таких стратегий: {', '.join(missing)}. Есть: {', '.join(files)}"
            files = {n: files[n] for n in names}
        busy = {n for n, c in self.state["candidates"].items() if c.get("stage") in ("shadow", "ready")}
        files = {n: p for n, p in files.items() if n not in busy}
        if not files:
            return "Все стратегии уже на проверке или ждут решения. /lab — посмотреть."
        self._stop = False
        self.job = threading.Thread(target=self._run, args=(files, why), daemon=True)
        self.job.start()
        return f"Начал исследование: {', '.join(files)}. Это долго, результат пришлю."

    def stop(self):
        self._stop = True

    def _run(self, files: Dict[str, pathlib.Path], why: str):
        try:
            self.progress = "загружаю историю"
            bars = self._load_bars(self.bars_file)
            mem = (self.memory.dir / "summary.md").read_text(encoding="utf-8") if self.memory and (self.memory.dir / "summary.md").exists() else ""
            for name, p in files.items():
                spec = json.loads(p.read_text(encoding="utf-8"))
                r = self._research(spec, bars, chat=self.chat, memory_md=mem, cost=self.cost, demo_sessions=self.sessions,
                                   progress=self._prog, should_stop=lambda: self._stop)
                stamp = self.now().strftime("%Y%m%d-%H%M")
                (self.dir / f"{name}-{stamp}.json").write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
                from .research import describe

                text = describe(r)
                if r["passed"]:
                    (self.shadow / f"{name}.json").write_text(json.dumps(r["candidate"], ensure_ascii=False, indent=2), encoding="utf-8")
                    self.state["candidates"][name] = {"stage": "shadow", "since": self.now().isoformat(),
                                                      "pick": r["pick"], "report": f"{name}-{stamp}.json",
                                                      "expect": r["expect"], "base_expect": r["base_expect"]}
                else:
                    self.state["candidates"][name] = {"stage": "rejected", "since": self.now().isoformat(),
                                                      "pick": r["pick"], "report": f"{name}-{stamp}.json",
                                                      "why": "не прошёл walk-forward"}
                self._save()
                self.notify(text)
            self.state["last_run"] = self.now().isoformat()
            self._save()
        except InterruptedError:
            self.notify("Исследование остановлено.")
        except Exception as e:
            self.log(f"research failed: {e!r}")
            self.notify(f"Исследование упало: {e!r}"[:500])
        finally:
            self.progress = ""

    def _prog(self, text):
        self.progress = text

    # ---------------------------------------------------------- forward test
    def tick(self, status: dict, auto: bool = True):
        """Every pass of the agents loop: judge forward tests; start research when it is due."""
        shadow = {r.get("id"): r for r in status.get("shadow") or [] if r.get("id")}
        changed = False
        for name, c in self.state["candidates"].items():
            if c.get("stage") != "shadow":
                continue
            r = shadow.get(name)
            if not r:
                continue
            c["forward"] = {k: r.get(k) for k in ("started", "last_bar", "return_pct", "trades", "pnl", "open", "error")}
            changed = True
            sessions = _sessions(r.get("started"), r.get("last_bar"))
            c["forward"]["sessions"] = sessions
            if r.get("error"):
                self._reject(name, c, f"ошибка на живых данных: {r['error']}")
            elif sessions >= self.sessions and not r.get("open"):
                floor = (c.get("expect") or {}).get("p5")
                ret = float(r.get("return_pct") or 0)
                if floor is not None and ret < floor:
                    self._reject(name, c, f"на живых данных {ret:+.2f}% за {sessions} сессий, хуже плохого случая бэктеста {floor:+.2f}%")
                else:
                    c["stage"] = "ready"
                    c["since"] = self.now().isoformat()
                    self.notify(f"Кандидат {name} («{c['pick']}») прошёл проверку на живых данных: {ret:+.2f}% "
                                f"за {sessions} сессий, {r.get('trades', 0)} сделок. Заменить живую стратегию: "
                                f"/promote {name} и «да». Оставить как есть: /reject {name}.")
        if changed:
            self._save()
        if auto and not self.busy() and self.bars_file:
            last = self.state.get("last_run")
            if not last or self.now() - dt.datetime.fromisoformat(last) >= self.every:
                if self.now().weekday() == 5:  # Saturday: the market is closed, the CPU is free
                    self.start(why="по расписанию")

    def _reject(self, name, c, why):
        c.update(stage="rejected", since=self.now().isoformat(), why=why)
        (self.shadow / f"{name}.json").unlink(missing_ok=True)
        self.notify(f"Кандидат {name} снят: {why}. Живая стратегия не меняется.")
        self._save()

    def reject(self, name) -> str:
        c = self.state["candidates"].get(name)
        if not c or c.get("stage") not in ("shadow", "ready"):
            return f"Кандидата {name} нет."
        c.update(stage="rejected", since=self.now().isoformat(), why="отклонён человеком")
        (self.shadow / f"{name}.json").unlink(missing_ok=True)
        self._save()
        return f"Кандидат {name} отклонён."

    # ------------------------------------------------------------- promote
    def promote(self, name) -> str:
        c = self.state["candidates"].get(name)
        if not c or c.get("stage") != "ready":
            return f"{name}: нечего применять. Применить можно только кандидата, прошедшего проверку на живых данных (/lab)."
        cand = self.shadow / f"{name}.json"
        live = self.live_files().get(name)
        if not cand.exists() or not live:
            return f"{name}: файл кандидата или живой стратегии пропал, ничего не меняю."
        from aegis_studio.spec import parse

        parse(json.loads(cand.read_text(encoding="utf-8")))
        self.history.mkdir(parents=True, exist_ok=True)
        stamp = self.now().strftime("%Y%m%d-%H%M%S")
        shutil.copy2(live, self.history / f"{name}-{stamp}.json")
        tmp = live.with_suffix(".tmp")
        tmp.write_text(cand.read_text(encoding="utf-8"), encoding="utf-8")
        tmp.replace(live)
        cand.unlink()
        c.update(stage="promoted", since=self.now().isoformat())
        self._save()
        self.restart(f"lab: {name} promoted")
        self.log(f"lab: {name} promoted, old file in {self.history}")
        return (f"Готово: {name} заменена. Старая версия сохранена, вернуть: /rollback {name}. "
                "Автотрейдер перезапускается, открытые сделки остаются со своими стопами.")

    def rollback(self, name) -> str:
        old = sorted(self.history.glob(f"{name}-*.json"))
        live = self.live_files().get(name)
        if not old or not live:
            return f"{name}: предыдущей версии нет."
        tmp = live.with_suffix(".tmp")
        tmp.write_text(old[-1].read_text(encoding="utf-8"), encoding="utf-8")
        tmp.replace(live)
        old[-1].rename(old[-1].with_suffix(".restored"))
        c = self.state["candidates"].get(name)
        if c:
            c.update(stage="rolled_back", since=self.now().isoformat())
            self._save()
        self.restart(f"lab: {name} rolled back")
        return f"Вернул прежнюю версию {name}. Автотрейдер перезапускается."

    # ---------------------------------------------------------------- text
    def text(self) -> str:
        names = {"shadow": "проверка на живых данных", "ready": "ждёт /promote", "rejected": "отклонён",
                 "promoted": "применён", "rolled_back": "откачен"}
        out = []
        if self.busy():
            out.append(f"Идёт исследование: {self.progress}")
        last = self.state.get("last_run")
        out.append(f"Последнее исследование: {last[:16].replace('T', ' ') + ' UTC' if last else 'ещё не было'}")
        for n, c in sorted(self.state["candidates"].items()):
            line = f"{n}: {names.get(c.get('stage'), c.get('stage'))}, «{c.get('pick')}»"
            f = c.get("forward")
            if f and c.get("stage") in ("shadow", "ready"):
                line += f", вперёд {float(f.get('return_pct') or 0):+.2f}% за {f.get('sessions', 0)}/{self.sessions} сессий, {f.get('trades', 0)} сд"
            if c.get("why") and c.get("stage") == "rejected":
                line += f" ({c['why']})"
            out.append(line)
        return "\n".join(out)

    def view(self) -> dict:
        return {"busy": self.busy(), "progress": self.progress, "last_run": self.state.get("last_run"),
                "candidates": self.state["candidates"], "demo_sessions": self.sessions}


def _sessions(start: Optional[str], last: Optional[str]) -> int:
    """Trading sessions (17:00 NY rollover, Mon-Fri ends) between two NY timestamps."""
    if not start or not last:
        return 0
    a, b = dt.datetime.fromisoformat(start[:19]), dt.datetime.fromisoformat(last[:19])
    n, d = 0, (a + dt.timedelta(hours=7)).date()
    end = (b + dt.timedelta(hours=7)).date()
    while d < end:
        d += dt.timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return n
