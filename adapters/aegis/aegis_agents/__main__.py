# Vendored from vadzimchudzin/aegis python/aegis_lab/agents/__main__.py @ 38a5c09. Edit it there and run tools/sync-aegis.sh.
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
  "report_at": "17:05"
}
Each part is optional. The process never places, closes or changes a trade itself.
"""
from __future__ import annotations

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
        p.write_text(json.dumps({"at": dt.datetime.now(dt.timezone.utc).isoformat(), "reason": reason}))
        log("restart requested: " + reason)

    op = Operator(status, control, allowed, memory, chat, log=log)
    rep = None
    rc = cfg.get("repair") or {}
    if rc.get("enabled", True):
        mem_dir = pathlib.Path(cfg.get("memory_dir") or status.parent)
        rep = Repair(status, pathlib.Path(cfg["log"]) if cfg.get("log") else None, mem_dir, restart, notify, chat,
                     pathlib.Path(rc["source_root"]) if rc.get("source_root") else None)
        op.repair = rep

    def write_agents(state):
        d = {"written": dt.datetime.now(dt.timezone.utc).isoformat(), "memory": bool(memory),
             "telegram": bool(tg), "model": bool(chat), "repair": bool(rep), "log": lines[-30:], **state}
        if memory:
            st = memory.stats()
            d["memory_stats"] = {"trades": st["trades"], "pnl": st["pnl"], "by_strategy": st["by_strategy"]}
        tmp = agent_status.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False))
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
    last_report = None
    faults = []
    while True:
        s = read_status(status)
        new = memory.observe(s) if memory and s else []
        for t in new:
            notify(f"{'✅' if t['pnl'] > 0 else '❌'} {t['sleeve']} {'лонг' if t['side'] > 0 else 'шорт'} "
                   f"{t['entry']:.2f}→{(t.get('exit') or 0):.2f} ({t['why']}) {t['pnl']:+.2f}")
        if rep:
            faults = [f.__dict__ for f in rep.tick()]
        at = cfg.get("report_at", "17:05")
        ny = s.get("now") or ""
        if ny[11:16] == at and ny[:10] != last_report:
            last_report = ny[:10]
            notify("Итог дня\n" + status_text(s))
        write_agents({"faults": faults, "proposal": str(rep.proposal) if rep and rep.proposal else None})
        if a.once:
            return 0
        time.sleep(20)


if __name__ == "__main__":
    raise SystemExit(main())
