# Vendored from vadzimchudzin/aegis python/aegis_lab/agents/__main__.py @ ff17c63. Edit it there and run tools/sync-aegis.sh.
"""Aegis agents: trade memory, Telegram operator and repair agent in one small process.

    python -m aegis_agents --config agents.json

agents.json (the app writes it; secrets stay on this computer):
{
  "status": ".../aegis-status.json", "control": ".../aegis-control.json", "log": ".../aegis-trader.log",
  "restart": ".../aegis-restart.json",          # the app restarts the trader when this file changes
  "memory_dir": "D:/Aegis/memory",
  "telegram": {"token": "...", "allowed": [123456789]},
  "model":  {"base_url": "https://openrouter.ai/api/v1", "model": "...", "api_key": "..."},
  "speech": {"base_url": "http://127.0.0.1:8000/v1", "model": "whisper-1"},
  "repair": {"enabled": true, "source_root": null},
  "report_at": "17:05",
  "research": {"strategies_dir": ".../strategies", "shadow_dir": ".../shadow", "bars": "D:/xauusd_m1.csv",
               "every_days": 7, "demo_sessions": 10, "cost": 0.12},
  "stalkers": {"dir": ".../sentiment", "every_min": 30, "count": 4, "feeds": {"name": "https://...rss"},
               "myfxbook": {"email": "...", "password": "..."}},
  "swarm_request": ".../aegis-swarm-request.json"   # touched by the app: run the swarm now
}
Each part is optional. The process never places, closes or changes a trade itself.
"""
from __future__ import annotations

import sys
import argparse
import datetime as dt
import json
import pathlib
import threading
import time

from .llm import from_config, transcribe
from .memory import Memory
from .operator import Operator, Telegram, read_status, status_text
from .repair import Repair


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):  # Windows consoles default to cp1252; logs carry Cyrillic and emoji
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(prog="aegis agents")
    ap.add_argument("--config", required=True)
    ap.add_argument("--once", action="store_true", help="one pass, for tests")
    a = ap.parse_args(argv)
    cfg = json.loads(pathlib.Path(a.config).read_text(encoding="utf-8"))
    status, control = pathlib.Path(cfg["status"]), pathlib.Path(cfg["control"])
    agent_status = pathlib.Path(cfg.get("agents_status") or status.with_name("aegis-agents.json"))
    chat = from_config(cfg.get("model"))
    memory = Memory(cfg["memory_dir"]) if cfg.get("memory_dir") else None
    tg_cfg = cfg.get("telegram") or {}
    tg = Telegram(tg_cfg["token"]) if tg_cfg.get("token") else None
    allowed = [int(x) for x in tg_cfg.get("allowed") or []]
    lines = []

    def log(x):
        line = f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {x}"
        print(line, flush=True)
        lines.append(line)
        del lines[:-100]

    def notify(text):
        log("notify: " + text.splitlines()[0][:200])
        if tg:
            for uid in allowed:
                try:
                    tg.send(uid, text)
                except Exception as e:
                    log(f"telegram send failed: {e!r}")

    def restart(reason):
        p = pathlib.Path(cfg.get("restart") or status.with_name("aegis-restart.json"))
        p.write_text(json.dumps({"at": dt.datetime.now(dt.timezone.utc).isoformat(), "reason": reason}), encoding="utf-8")
        log("restart requested: " + reason)

    op = Operator(status, control, allowed, memory, chat, log=log)
    rep = None
    rc = cfg.get("repair") or {}
    if rc.get("enabled", True):
        mem_dir = pathlib.Path(cfg.get("memory_dir") or status.parent)
        rep = Repair(status, pathlib.Path(cfg["log"]) if cfg.get("log") else None, mem_dir, restart, notify, chat,
                     pathlib.Path(rc["source_root"]) if rc.get("source_root") else None)
        op.repair = rep

    lab = None
    if cfg.get("research"):
        from .lab import Lab

        lab = Lab(cfg["research"], pathlib.Path(cfg.get("memory_dir") or status.parent), notify, restart, chat, memory, log)
        op.lab = lab

    store, mood, sview = None, {}, None
    wake = threading.Event()
    sc = cfg.get("stalkers")
    if sc:
        from aegis_sentiment.store import Store
        from .stalkers import SwarmView, context_at, index_text, swarm

        store = Store(sc.get("dir") or pathlib.Path(cfg.get("memory_dir") or status.parent) / "sentiment")
        op.mood = lambda: index_text(mood)
        every = max(5.0, float(sc.get("every_min", 30)))
        try:
            sview = SwarmView(store, every, int(sc.get("count", 4)))
        except Exception as e:  # a damaged store must not stop the agents
            log(f"stalkers: history not read: {e!r}")
            sview = SwarmView(None, every, int(sc.get("count", 4)))
        mood.update(sview.last_index)

        def stalker_loop():
            while True:
                sview.start()
                t0 = time.monotonic()
                try:
                    r = swarm(store, sc.get("feeds"), chat if sc.get("use_model", True) else None,
                              int(sc.get("count", 4)), sc.get("myfxbook"))
                    mood.clear()
                    mood.update(r["index"])
                    sview.done(r, time.monotonic() - t0)
                    log(f"stalkers: {r['sources_ok']}/{r['sources_total']} sources, new stories {r['saved'].get('news', 0)}, "
                        f"rated {r['saved'].get('stalker', 0)}")
                except Exception as e:
                    sview.done(None, time.monotonic() - t0, f"{type(e).__name__}: {e}"[:200])
                    log(f"stalkers failed: {e!r}")
                if a.once:
                    return
                wake.wait(every * 60)
                wake.clear()

    def write_agents(state):
        d = {"written": dt.datetime.now(dt.timezone.utc).isoformat(), "memory": bool(memory),
             "telegram": bool(tg), "model": bool(chat), "repair": bool(rep), "log": lines[-30:],
             "lab": lab.view() if lab else None, "mood": dict(mood) if store else None,
             "swarm": sview.view() if sview else None, **state}
        if memory:
            st = memory.stats()
            d["memory_stats"] = {"trades": st["trades"], "pnl": st["pnl"], "by_strategy": st["by_strategy"]}
        tmp = agent_status.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        tmp.replace(agent_status)

    def telegram_loop():
        while True:
            try:
                for u in tg.updates():
                    m = u.get("message") or {}
                    uid = (m.get("from") or {}).get("id")
                    text = m.get("text")
                    if text is None and (m.get("voice") or m.get("audio")) and int(uid or 0) in op.allowed:
                        f = m.get("voice") or m.get("audio")
                        text = transcribe(cfg.get("speech"), tg.download(f["file_id"]))
                        if text is None:
                            tg.send(m["chat"]["id"], "Голос не распознан: не настроено распознавание речи.")
                            continue
                        tg.send(m["chat"]["id"], f"🎙 {text}")
                    reply = op.handle(uid, text or "")
                    if reply:
                        tg.send(m["chat"]["id"], reply)
            except Exception as e:
                log(f"telegram: {e!r}")
                time.sleep(10)

    if tg and not a.once:
        threading.Thread(target=telegram_loop, daemon=True).start()
        notify("Aegis: агенты запущены. /help — команды.")
    if store:
        if a.once:
            stalker_loop()
        else:
            threading.Thread(target=stalker_loop, daemon=True).start()
    last_report = None
    faults = []
    lab_req = pathlib.Path(cfg["lab_request"]) if cfg.get("lab_request") else None
    lab_seen = lab_req.stat().st_mtime if lab_req and lab_req.exists() else 0.0
    sw_req = pathlib.Path(cfg["swarm_request"]) if cfg.get("swarm_request") else None
    sw_seen = [sw_req.stat().st_mtime if sw_req and sw_req.exists() else 0.0]

    def swarm_requested():
        if sview and sw_req and sw_req.exists() and sw_req.stat().st_mtime > sw_seen[0]:
            sw_seen[0] = sw_req.stat().st_mtime
            if not sview.busy:
                log("stalkers: run now (from the app)")
                wake.set()
                return True
        return False
    while True:
        s = read_status(status)
        ctx = (lambda: context_at(store, dt.datetime.now(dt.timezone.utc))) if store else None
        new = memory.observe(s, ctx) if memory and s else []
        for t in new:
            notify(f"{'✅' if t['pnl'] > 0 else '❌'} {t['sleeve']} {'лонг' if t['side'] > 0 else 'шорт'} "
                   f"{t['entry']:.2f}→{(t.get('exit') or 0):.2f} ({t['why']}) {t['pnl']:+.2f}")
        if rep:
            faults = [f.__dict__ for f in rep.tick()]
        if lab and lab_req and lab_req.exists() and lab_req.stat().st_mtime > lab_seen:
            lab_seen = lab_req.stat().st_mtime
            try:
                names = json.loads(lab_req.read_text(encoding="utf-8")).get("names") or None
            except (OSError, ValueError):
                names = None
            log("lab: " + lab.start(names, why="из приложения"))
        if lab and s:
            try:
                lab.tick(s, auto=not a.once)
            except Exception as e:
                log(f"lab: {e!r}")
        at = cfg.get("report_at", "17:05")
        ny = s.get("now") or ""
        if ny[11:16] == at and ny[:10] != last_report:
            last_report = ny[:10]
            notify("Итог дня\n" + status_text(s))
        write_agents({"faults": faults, "proposal": str(rep.proposal) if rep and rep.proposal else None})
        if a.once:
            return 0
        was_busy = bool(sview and sview.busy)
        for _ in range(10):  # 20 s; a "run the swarm now" press and the swarm finishing show within 2 s
            if swarm_requested():
                time.sleep(0.5)
                break
            time.sleep(2)
            if sview and sview.busy != was_busy:
                break


if __name__ == "__main__":
    raise SystemExit(main())
