# Vendored from vadzimchudzin/aegis python/aegis_lab/agents/operator.py @ 3c3953f. Edit it there and run tools/sync-aegis.sh.
"""Telegram operator: talk to the trader from your phone.

Only the Telegram user ids on the whitelist are answered; everyone else gets nothing. Commands
change the trader only through its control file, exactly like the app's buttons. Closing every
trade and lifting a drawdown halt need a second "да" within two minutes.

    /status   account, today, drawdown, open trades       /pause    no new entries
    /report   status + the last events                     /resume   entries back on
    /trades   last trades from memory                      /flatten  close everything (asks again)
    /memory   statistics from trade memory                 /reset    lift a drawdown halt (asks again)

Plain text or a voice note also works when a language model (and, for voice, a speech-to-text
endpoint) is configured: the model picks one of the commands above or just answers. It cannot do
anything the buttons cannot do, and dangerous commands still ask for "да".
"""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import time
import urllib.parse
import urllib.request
from typing import Callable, Iterable, List, Optional

from .memory import Memory

SAFE = {"status", "report", "trades", "memory", "pause", "resume", "help", "research", "lab", "reject", "mood"}
DANGEROUS = {"flatten": "закрыть ВСЕ позиции и снять все ордера", "reset": "снять остановку по просадке",
             "apply": "применить исправление кода от агента-ремонтника и перезапустить автотрейдер",
             "promote": "заменить живую стратегию {arg} проверенным кандидатом и перезапустить автотрейдер",
             "rollback": "вернуть прежнюю версию стратегии {arg} и перезапустить автотрейдер"}
NEEDS_ARG = {"promote", "rollback", "reject"}
YES = {"да", "yes", "y", "подтверждаю", "/yes", "/да", "ok", "ок"}
CONFIRM_FOR = dt.timedelta(minutes=2)


def write_control(path: pathlib.Path, **change) -> dict:
    """Merge a change into the control file and bump seq, keeping what the app wrote."""
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    for k in ("flatten", "reset_halt", "stop"):
        d.pop(k, None)  # one-shots from earlier commands must not fire again
    d.update(change)
    d["seq"] = max(int(d.get("seq") or 0), int(time.time() * 1000)) + 1
    d["by"] = "telegram"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(d), encoding="utf-8")
    tmp.replace(path)
    return d


def read_status(path: pathlib.Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def money(x) -> str:
    return f"${x:,.2f}".replace(",", " ")


def status_text(s: dict, stale_after: float = 180.0) -> str:
    if not s:
        return "Нет данных от автотрейдера: он не запущен или файл статуса недоступен."
    lines = []
    written = s.get("written")
    if written:
        age = (dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(written)).total_seconds()
        if age > stale_after:
            lines.append(f"⚠️ Статус не обновлялся {int(age // 60)} мин — автотрейдер, похоже, не работает.")
    acc = f"{'ДЕМО' if s.get('demo') else 'РЕАЛЬНЫЙ'} #{s.get('account', '—')}"
    state = "пауза входов" if s.get("paused") else "торгует"
    if s.get("halted") == "day":
        state = "стоп до завтра (дневной убыток)"
    elif s.get("halted") == "dd":
        state = "СТОП по просадке — нужна команда /reset"
    if s.get("stopped"):
        state = "остановлен"
    lines.append(f"Aegis · {acc} · {state}")
    if s.get("equity") is not None:
        lines.append(f"Средства {money(s['equity'])} · сегодня {s.get('day_pct', 0):+.2f}% · "
                     f"от пика −{s.get('dd_pct', 0):.2f}% · размер ×{s.get('size_mult', 1)}")
    if s.get("spread") is not None:
        lines.append(f"Спред ${s['spread']:.2f} · свеча {str(s.get('last_bar') or '—')[5:16].replace('T', ' ')} NY")
    for p in s.get("positions") or []:
        lines.append(f"• {p['sleeve']} {'ЛОНГ' if p['side'] > 0 else 'ШОРТ'} {p['lots']:.2f} от {p['entry']:.2f}, "
                     f"стоп {p['sl']:.2f}" + (f", цель {p['tp']:.2f}" if p.get("tp") else ""))
    for o in s.get("orders") or []:
        lines.append(f"• {o['sleeve']} {'BUY' if o['side'] > 0 else 'SELL'} STOP {o['lots']:.2f} @ {o['level']:.2f}")
    if not (s.get("positions") or s.get("orders")):
        lines.append("Открытых позиций и ордеров нет.")
    for p in s.get("problems") or []:
        lines.append(f"⚠️ {p}")
    return "\n".join(lines)


def memory_text(m: Optional[Memory]) -> str:
    if not m:
        return "Память сделок не настроена: укажите папку в приложении."
    st = m.stats()
    if not st["trades"]:
        return "В памяти пока нет сделок."
    out = [f"В памяти {st['trades']} сделок, итог {st['pnl']:+.2f}, в плюс {st['wins'] / st['trades'] * 100:.0f}%."]
    for k, x in sorted(st["by_strategy"].items(), key=lambda kv: -kv[1]["pnl"]):
        out.append(f"• {k}: {x['trades']} сд, {x['wins'] / x['trades'] * 100:.0f}% в плюс, {x['pnl']:+.2f}")
    return "\n".join(out)


HELP = ("Команды: /status /report /trades /memory /pause /resume /flatten /reset\n"
        "Исследования: /research [стратегия] /lab /promote <стратегия> /reject <стратегия> /rollback <стратегия>\n"
        "Настроение толпы: /mood\n"
        "Можно писать или говорить обычными словами, если подключена модель.")


class Operator:
    def __init__(self, status_path, control_path, allowed: Iterable[int], memory: Optional[Memory] = None,
                 chat: Optional[Callable[[List[dict]], str]] = None, now=lambda: dt.datetime.now(dt.timezone.utc),
                 log=print):
        self.status_path, self.control_path = pathlib.Path(status_path), pathlib.Path(control_path)
        self.allowed = {int(x) for x in allowed}
        self.memory, self.chat, self.now, self.log = memory, chat, now, log
        self.pending: dict = {}  # user -> (command, expires)
        self.repair = None  # set by the runner
        self.lab = None
        self.mood = None  # () -> text

    def handle(self, user: int, text: str) -> Optional[str]:
        if int(user) not in self.allowed:
            self.log(f"telegram: ignored message from user {user}")
            return None
        text = (text or "").strip()
        low = text.lower().strip(" .!")
        p = self.pending.pop(user, None)
        if p and low in YES:
            if self.now() <= p[1]:
                return self.run(p[0], confirmed=True, arg=p[2] if len(p) > 2 else "")
            return "Подтверждение опоздало. Повторите команду."
        if text.startswith("/"):
            parts = text[1:].split()
            cmd = parts[0].split("@")[0].lower() if parts else ""
            cmd = {"start": "help", "reset_halt": "reset", "close": "flatten"}.get(cmd, cmd)
            return self.run(cmd, user=user, arg=" ".join(parts[1:]))
        if p:
            return "Отменено."
        return self.free_text(user, text)

    def run(self, cmd: str, user: Optional[int] = None, confirmed: bool = False, arg: str = "") -> str:
        s = read_status(self.status_path)
        arg = (arg or "").strip()
        if cmd in NEEDS_ARG and not arg:
            return f"Укажите стратегию: /{cmd} <имя>. /lab — список."
        if cmd in DANGEROUS and not confirmed:
            self.pending[user] = (cmd, self.now() + CONFIRM_FOR, arg)
            return f"Точно {DANGEROUS[cmd].format(arg=arg)}? Ответьте «да» в течение 2 минут."
        if cmd == "help":
            return HELP
        if cmd == "status":
            return status_text(s)
        if cmd == "report":
            ev = "\n".join((s.get("events") or [])[-15:])
            return status_text(s) + ("\n\nЖурнал:\n" + ev if ev else "")
        if cmd == "trades":
            return self.memory.recent_text(10) if self.memory else memory_text(None)
        if cmd == "memory":
            return memory_text(self.memory)
        if cmd == "pause":
            write_control(self.control_path, paused=True)
            self.log("telegram: pause")
            return "Новые входы на паузе. Открытые сделки ведутся и закрываются по плану."
        if cmd == "resume":
            write_control(self.control_path, paused=False)
            self.log("telegram: resume")
            return "Входы возобновлены."
        if cmd == "flatten":
            write_control(self.control_path, flatten=True)
            self.log("telegram: flatten")
            return "Команда отправлена: всё закроется в течение минуты."
        if cmd == "reset":
            if s.get("halted") != "dd":
                return "Остановки по просадке нет."
            write_control(self.control_path, reset_halt=True)
            self.log("telegram: reset halt")
            return "Остановка снята, пик средств начнётся с текущего значения."
        if cmd == "apply":
            return self.repair.apply() if self.repair else "Агент-ремонтник не запущен."
        if cmd in ("research", "lab", "reject", "promote", "rollback"):
            if not self.lab:
                return "Исследователь не настроен: укажите файл истории в разделе «Агенты»."
            if cmd == "research":
                return self.lab.start(arg.split() or None, why="по команде")
            if cmd == "lab":
                return self.lab.text()
            self.log(f"telegram: {cmd} {arg}")
            return getattr(self.lab, cmd)(arg)
        if cmd == "mood":
            return self.mood() if self.mood else "Сталкеры не запущены."
        return "Не знаю такой команды.\n" + HELP

    def free_text(self, user: int, text: str) -> str:
        if not self.chat:
            return HELP
        s = read_status(self.status_path)
        sys_prompt = (
            "Ты оператор автотрейдера золота Aegis. Ты не торгуешь и не прогнозируешь цену. "
            "Ты отвечаешь по-русски коротко, по данным ниже, и можешь выбрать одну команду из списка: "
            "status, report, trades, memory, pause, resume, flatten, reset, research, lab, mood, или null. "
            "flatten и reset выбирай только если человек прямо просит закрыть всё или снять стоп. "
            'Ответ строго JSON: {"command": "...|null", "reply": "текст"}.\n\n'
            f"Статус:\n{status_text(s)}\n\nПамять:\n{memory_text(self.memory)}")
        try:
            raw = self.chat([{"role": "system", "content": sys_prompt}, {"role": "user", "content": text}]) or ""
        except Exception as e:
            self.log(f"telegram: model failed: {e!r}")
            return "Модель не ответила. Используйте команды:\n" + HELP
        try:
            d = json.loads(raw[raw.find("{"): raw.rfind("}") + 1])
            if not isinstance(d, dict):
                raise ValueError("not an object")
        except ValueError:  # a model that ignored the JSON format still answered: show it, run nothing
            return raw.strip()[:3500] or HELP
        cmd = d.get("command")
        reply = str(d.get("reply") or "").strip()
        if cmd in DANGEROUS or cmd in SAFE:
            if cmd in NEEDS_ARG:
                return reply or HELP
            out = self.run(cmd, user=user)
            if cmd in ("status", "report", "trades", "memory", "help", "lab", "mood"):
                return (reply + "\n\n" if reply else "") + out
            return out if cmd in DANGEROUS else (reply or out) if cmd not in ("pause", "resume") else out
        return reply or HELP


class Telegram:
    """Long-polling Bot API client, standard library only."""

    def __init__(self, token: str, timeout: int = 50):
        self.base = f"https://api.telegram.org/bot{token}/"
        self.file_base = f"https://api.telegram.org/file/bot{token}/"
        self.offset = 0
        self.timeout = timeout

    def _call(self, method: str, **params):
        data = urllib.parse.urlencode(params).encode()
        with urllib.request.urlopen(self.base + method, data, timeout=self.timeout + 15) as r:
            d = json.loads(r.read())
        if not d.get("ok"):
            raise RuntimeError(d.get("description", "telegram error"))
        return d["result"]

    def updates(self) -> List[dict]:
        res = self._call("getUpdates", offset=self.offset, timeout=self.timeout, allowed_updates='["message"]')
        if res:
            self.offset = res[-1]["update_id"] + 1
        return res

    def send(self, chat_id: int, text: str):
        for i in range(0, len(text), 3900):
            self._call("sendMessage", chat_id=chat_id, text=text[i:i + 3900])

    def download(self, file_id: str) -> bytes:
        f = self._call("getFile", file_id=file_id)
        with urllib.request.urlopen(self.file_base + f["file_path"], timeout=60) as r:
            return r.read()
