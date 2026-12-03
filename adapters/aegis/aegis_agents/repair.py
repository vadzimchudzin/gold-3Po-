# Vendored from vadzimchudzin/aegis python/aegis_lab/agents/repair.py @ 3c3953f. Edit it there and run tools/sync-aegis.sh.
"""Repair agent: sleeps while the trader is healthy; wakes on a fault, reads the logs, diagnoses.

Faults it notices from the status file and the trader log:
  - the status file stopped updating (process dead or hung)
  - repeated "step failed" (terminal disconnected, broker errors)
  - the terminal clock is off, a problem string the trader reported
  - a Python traceback in the log

What it may do on its own: ask the app to restart the trader (a restart never touches positions;
open trades keep their stops and the trader picks them up). Nothing else.
What it never does: close or open trades, change risk limits, strategy files or the account.
Code changes: with a model configured it writes a diagnosis and, when it can, a patch proposal to
<folder>/repair/<time>/. A proposal is applied only to a source checkout, only after the test suite
passes on a copy, and only after a person answers "да" in Telegram.
"""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from typing import Callable, List, Optional

TRACE = re.compile(r"Traceback \(most recent call last\):[\s\S]+?\n\w*(Error|Exception)[^\n]*")
COOLDOWN = dt.timedelta(minutes=30)


@dataclass
class Fault:
    kind: str  # stale | step | problem | crash
    text: str


@dataclass
class Repair:
    status_path: pathlib.Path
    log_path: Optional[pathlib.Path]
    folder: pathlib.Path
    restart: Callable[[str], None]  # asks the app to restart the trader
    notify: Callable[[str], None]
    chat: Optional[Callable[[List[dict]], str]] = None
    source_root: Optional[pathlib.Path] = None  # a git checkout of aegis, when running from source
    stale_after: float = 180.0
    now: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.timezone.utc)
    last_action: dict = field(default_factory=dict)
    proposal: Optional[pathlib.Path] = None

    def faults(self) -> List[Fault]:
        out = []
        try:
            s = json.loads(self.status_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            s = None
        if s is None:
            out.append(Fault("stale", "файла статуса нет или он не читается"))
        elif s.get("stopped"):
            return []  # a person stopped it; nothing to repair
        else:
            age = (self.now() - dt.datetime.fromisoformat(s["written"])).total_seconds() if s.get("written") else 1e9
            if age > self.stale_after:
                out.append(Fault("stale", f"статус не обновлялся {int(age)} с"))
            for p in s.get("problems") or []:
                m = re.search(r"step failed (\d+)x", p)
                if m and int(m.group(1)) >= 3:
                    out.append(Fault("step", p))
                elif not m:
                    out.append(Fault("problem", p))
        tail = self.log_tail()
        t = TRACE.findall(tail) and TRACE.search(tail)
        if t:
            out.append(Fault("crash", t.group(0)[-1500:]))
        return out

    def log_tail(self, n: int = 20000) -> str:
        if not self.log_path or not self.log_path.exists():
            return ""
        b = self.log_path.read_bytes()[-n:]
        return b.decode("utf-8", "replace")

    def _due(self, key: str) -> bool:
        last = self.last_action.get(key)
        if last and self.now() - last < COOLDOWN:
            return False
        self.last_action[key] = self.now()
        return True

    def tick(self) -> List[Fault]:
        fs = self.faults()
        for f in fs:
            if f.kind in ("stale", "crash", "step") and self._due("restart"):
                self.restart(f"repair: {f.kind}: {f.text[:200]}")
                self.notify(f"🔧 Ремонт: {f.text[:300]}\nПерезапускаю автотрейдер. Позиции не трогаю, стопы на месте.")
            if f.kind in ("crash", "problem") and self.chat and self._due(f"diagnose:{f.text[:80]}"):
                self.diagnose(f)
        return fs

    # ------------------------------------------------------------------ diagnosis
    def diagnose(self, f: Fault) -> Optional[pathlib.Path]:
        stamp = self.now().strftime("%Y%m%d-%H%M%S")
        d = self.folder / "repair" / stamp
        d.mkdir(parents=True, exist_ok=True)
        (d / "log_tail.txt").write_text(self.log_tail(), encoding="utf-8")
        files = self._files_in(f.text)
        code = "".join(f"\n--- {p}\n{(self.source_root / p).read_text(encoding='utf-8')[:12000]}" for p in files) \
            if self.source_root else ""
        prompt = (
            "Ты инженер автотрейдера Aegis (Python, MetaTrader5). Тебе дан сбой и журнал. "
            "Объясни по-русски причину в 3–6 предложениях. Если причина в коде и исправление "
            "маленькое, дай его как unified diff относительно корня репозитория в блоке ```diff. "
            "Запрещено менять: лимиты риска, размеры позиций, стратегии, логику входов и выходов. "
            "Если сбой внешний (сеть, терминал, брокер) — diff не давай, скажи что сделать человеку.\n\n"
            f"Сбой ({f.kind}):\n{f.text}\n\nЖурнал (конец):\n{self.log_tail(6000)}\n{code}")
        try:
            answer = self.chat([{"role": "user", "content": prompt}])
        except Exception as e:
            self.notify(f"🔧 Ремонт: модель недоступна ({e!r}). Сбой: {f.text[:300]}")
            return None
        (d / "diagnosis.md").write_text(answer, encoding="utf-8")
        m = re.search(r"```diff\n([\s\S]+?)```", answer)
        text = answer.split("```")[0].strip()[:1500]
        if m and self.source_root:
            patch = d / "fix.patch"
            patch.write_text(m.group(1), encoding="utf-8")
            ok, out = self.test_patch(patch)
            (d / "tests.txt").write_text(out, encoding="utf-8")
            if ok:
                self.proposal = patch
                self.notify(f"🔧 Диагноз: {text}\n\nЕсть исправление, тесты на копии прошли. "
                            f"Применить и перезапустить? Отправьте /apply, потом «да».")
            else:
                self.notify(f"🔧 Диагноз: {text}\n\nИсправление не прошло тесты, не применяю. Файлы: {d}")
        else:
            self.notify(f"🔧 Диагноз: {text}")
        return d

    def _files_in(self, text: str) -> List[str]:
        if not self.source_root:
            return []
        out = []
        for m in re.finditer(r'File "([^"]+)"', text):
            p = pathlib.Path(m.group(1))
            for root in (self.source_root,):
                try:
                    rel = p.resolve().relative_to(root.resolve())
                except ValueError:
                    rel = next((pathlib.Path(*p.parts[i:]) for i in range(len(p.parts))
                                if (root / pathlib.Path(*p.parts[i:])).is_file()), None)
                if rel and str(rel) not in out and "site-packages" not in str(p):
                    out.append(str(rel))
        return out[-3:]

    def test_patch(self, patch: pathlib.Path):
        """Apply to a throwaway copy and run the test suite there."""
        with tempfile.TemporaryDirectory() as t:
            copy = pathlib.Path(t) / "src"
            shutil.copytree(self.source_root, copy, ignore=shutil.ignore_patterns(".git", "*.parquet", "data", "node_modules", "target"))
            r = subprocess.run(["git", "apply", "--ignore-whitespace", str(patch)], cwd=copy, capture_output=True, text=True, encoding="utf-8", errors="replace")
            if r.returncode:
                return False, "patch does not apply:\n" + r.stderr
            r = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-t", "."],
                               cwd=copy / "python", capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
            return r.returncode == 0, (r.stdout + r.stderr)[-8000:]

    def apply(self) -> str:
        if not self.proposal or not self.source_root:
            return "Нет исправления, ожидающего подтверждения."
        r = subprocess.run(["git", "apply", "--ignore-whitespace", str(self.proposal)], cwd=self.source_root, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode:
            return "Не применилось: " + r.stderr[:500]
        # A VPS often has no git identity; without one the commit fails and the fix sits uncommitted.
        c = subprocess.run(["git", "-c", "user.name=Aegis repair agent", "-c", "user.email=repair@aegis.local",
                            "commit", "-qam", f"repair agent: {self.proposal.parent.name}"], cwd=self.source_root,
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.proposal = None
        self.restart("repair: patch applied")
        if c.returncode:
            return "Исправление применено, но не закоммичено (" + (c.stderr or c.stdout).strip()[:200] + "). Автотрейдер перезапускается."
        return "Исправление применено и закоммичено, автотрейдер перезапускается."
