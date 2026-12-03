import datetime as dt
import json
import pathlib
import tempfile
import unittest

from aegis_agents.__main__ import main as agents_main
from aegis_agents.memory import Memory, r_multiple
from aegis_agents.operator import Operator, status_text, write_control
from aegis_agents.repair import Repair
from aegis_live.broker import PaperBroker
from aegis_live.engine import RiskLimits, RiskManager, RiskState, Trader
from aegis_live.sleeves import Bar, RangeBreakout



def flat_bars(start, n, px=2000.0, rng=1.0):
    return [Bar(start + dt.timedelta(minutes=i), px, px + rng, px - rng, px) for i in range(n)]


def run(trader, broker, bars):
    for b in bars:
        broker.set_price(b.o)
        trader.step(b.t, broker.bars(3000))
        broker.feed(b)

UTC = dt.timezone.utc


def traded_status():
    """A real trader run with one winning breakout, then its status."""
    br = PaperBroker(10_000, cost_rt=0, slip=0, spread=0.3)
    tr = Trader(br, [RangeBreakout("ny_orb15", 0.5, r0=930, r1=945, w1=1200, x=1600, target_r=2.0)],
                RiskManager(RiskLimits(), RiskState()), None, log=lambda s: None)
    day = dt.datetime(2026, 3, 3, 9, 0)
    up = [Bar(day + dt.timedelta(minutes=45 + i), 2000 + i, 2001 + i, 1999.5 + i, 2000.5 + i) for i in range(10)]
    run(tr, br, flat_bars(day, 45) + up + flat_bars(day + dt.timedelta(minutes=55), 3, px=2010))
    return tr.status()


class TradeRecord(unittest.TestCase):
    def test_trader_reports_finished_trade_with_broker_pnl(self):
        s = traded_status()
        self.assertEqual(len(s["trades"]), 1)
        t = s["trades"][0]
        self.assertEqual((t["sleeve"], t["side"], t["why"]), ("ny_orb15", 1, "target"))
        self.assertAlmostEqual(t["exit"], 2005)
        self.assertGreater(t["pnl"], 0)
        self.assertTrue(any("closed (target)" in e for e in s["events"]))
        json.dumps(s, default=str)


class MemoryTest(unittest.TestCase):
    def test_trades_are_kept_once_and_summarised(self):
        s = traded_status()
        s["written"] = dt.datetime.now(UTC).isoformat()
        with tempfile.TemporaryDirectory() as d:
            m = Memory(d)
            self.assertEqual(len(m.observe(s)), 1)
            self.assertEqual(m.observe(s), [])
            self.assertEqual(Memory(d).observe(s), [])  # also after a restart
            st = m.stats()
            self.assertEqual(st["by_strategy"]["ny_orb15"]["trades"], 1)
            self.assertIn("вт", st["by_weekday"])
            self.assertTrue((pathlib.Path(d) / "summary.md").read_text(encoding="utf-8").startswith("# Память"))
            self.assertAlmostEqual(r_multiple(m.trades()[0]), 2.0, places=1)

    def test_day_line_written_when_session_rolls(self):
        with tempfile.TemporaryDirectory() as d:
            m = Memory(d)
            m.observe({"now": "2026-03-03T10:00:00", "equity": 10000, "events": []})
            m.observe({"now": "2026-03-03T16:00:00", "equity": 10100, "events": []})
            m.observe({"now": "2026-03-03T17:01:00", "equity": 10100, "events": []})
            days = m.days()
            self.assertEqual(len(days), 1)
            self.assertEqual((days[0]["day"], days[0]["day_pct"]), ("2026-03-03", 1.0))


class OperatorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = pathlib.Path(self.tmp.name)
        self.status, self.control = d / "s.json", d / "c.json"
        s = traded_status()
        s.update(written=dt.datetime.now(UTC).isoformat(), demo=True, account=7, halted="dd")
        self.status.write_text(json.dumps(s, default=str), encoding="utf-8")
        self.control.write_text(json.dumps({"paused": False, "seq": 1, "wanted": True}), encoding="utf-8")
        self.clock = [dt.datetime.now(UTC)]
        self.op = Operator(self.status, self.control, [42], now=lambda: self.clock[0], log=lambda s: None)

    def tearDown(self):
        self.tmp.cleanup()

    def ctl(self):
        return json.loads(self.control.read_text(encoding="utf-8"))

    def test_strangers_get_nothing(self):
        self.assertIsNone(self.op.handle(99, "/flatten"))
        self.assertIsNone(self.op.handle(99, "да"))
        self.assertNotIn("flatten", self.ctl())

    def test_status_and_pause_keep_app_fields(self):
        self.assertIn("ДЕМО #7", self.op.handle(42, "/status"))
        self.op.handle(42, "/pause")
        c = self.ctl()
        self.assertEqual((c["paused"], c["wanted"]), (True, True))
        self.assertGreater(c["seq"], 1)
        self.op.handle(42, "/resume")
        self.assertFalse(self.ctl()["paused"])

    def test_flatten_needs_yes_in_time(self):
        self.assertIn("Точно", self.op.handle(42, "/flatten"))
        self.assertNotIn("flatten", self.ctl())
        self.op.handle(42, "да")
        self.assertTrue(self.ctl()["flatten"])
        self.op.handle(42, "/flatten")
        self.clock[0] += dt.timedelta(minutes=3)
        self.assertIn("опоздало", self.op.handle(42, "да"))
        self.op.handle(42, "/pause")
        self.assertNotIn("flatten", self.ctl())  # one-shot is not repeated by the next command

    def test_model_cannot_skip_confirmation(self):
        self.op.chat = lambda m: '{"command": "flatten", "reply": "закрываю"}'
        self.assertIn("Точно", self.op.handle(42, "закрой всё"))
        self.assertNotIn("flatten", self.ctl())
        self.assertEqual(self.op.handle(42, "нет"), "Отменено.")
        self.op.chat = lambda m: "not json"
        self.assertEqual(self.op.handle(42, "как дела"), "not json")  # shown as text, nothing runs
        self.assertNotIn("flatten", self.ctl())

    def test_status_text_flags_stale(self):
        old = (dt.datetime.now(UTC) - dt.timedelta(minutes=10)).isoformat()
        self.assertIn("не обновлялся", status_text({"written": old, "equity": 1}))


class RepairTest(unittest.TestCase):
    def make(self, status, log=""):
        d = pathlib.Path(self.tmp.name)
        (d / "s.json").write_text(json.dumps(status), encoding="utf-8")
        (d / "t.log").write_text(log, encoding="utf-8")
        self.restarts, self.notes = [], []
        return Repair(d / "s.json", d / "t.log", d, self.restarts.append, self.notes.append)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_healthy_trader_sleeps(self):
        r = self.make({"written": dt.datetime.now(UTC).isoformat(), "problems": ["step failed 1x: x"]})
        self.assertEqual(r.tick(), [])
        self.assertEqual(self.restarts, [])

    def test_stale_status_restarts_once_per_cooldown(self):
        old = (dt.datetime.now(UTC) - dt.timedelta(minutes=10)).isoformat()
        r = self.make({"written": old})
        r.tick()
        r.tick()
        self.assertEqual(len(self.restarts), 1)
        self.assertIn("Позиции не трогаю", self.notes[0])

    def test_person_stop_is_not_a_fault(self):
        self.assertEqual(self.make({"written": "2020-01-01T00:00:00+00:00", "stopped": True}).tick(), [])

    def test_traceback_is_diagnosed_without_touching_code(self):
        log = 'Traceback (most recent call last):\n  File "x.py", line 1, in f\nZeroDivisionError: division by zero\n'
        r = self.make({"written": dt.datetime.now(UTC).isoformat()}, log)
        asked = []
        r.chat = lambda m: (asked.append(m), "Деление на ноль при пустом спреде.")[1]
        kinds = [f.kind for f in r.tick()]
        self.assertIn("crash", kinds)
        self.assertEqual(len(asked), 1)
        self.assertIn("Запрещено менять", asked[0][0]["content"])
        self.assertTrue(any("Диагноз" in n for n in self.notes))
        self.assertIn("Нет исправления", r.apply())

    def test_apply_commits_even_without_a_git_identity(self):
        import os
        import subprocess
        src = pathlib.Path(self.tmp.name) / "src"
        src.mkdir()
        (src / "calc.py").write_text("def lots(r, s):\n    return r / s\n", encoding="utf-8")
        env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "HOME": self.tmp.name}
        git = lambda *a: subprocess.run(["git", *a], cwd=src, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
        git("init", "-q")
        git("add", "-A")
        git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
        patch = pathlib.Path(self.tmp.name) / "fix" / "fix.patch"
        patch.parent.mkdir()
        patch.write_text("--- a/calc.py\n+++ b/calc.py\n@@ -1,2 +1,2 @@\n def lots(r, s):\n-    return r / s\n+    return r / s if s else 0\n", encoding="utf-8")
        r = self.make({"written": dt.datetime.now(UTC).isoformat()})
        r.source_root, r.proposal = src, patch
        old = {k: os.environ.get(k) for k in env}
        os.environ.update({k: env[k] for k in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM", "HOME")})
        try:
            self.assertTrue(r.apply().startswith("Исправление применено и закоммичено"))
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.assertEqual(git("status", "--porcelain").stdout, "")
        self.assertIn("repair agent", git("log", "--oneline").stdout)
        self.assertEqual(self.restarts, ["repair: patch applied"])


class RunnerTest(unittest.TestCase):
    def test_one_pass_without_telegram_or_model(self):
        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            s = traded_status()
            s["written"] = dt.datetime.now(UTC).isoformat()
            (d / "s.json").write_text(json.dumps(s, default=str), encoding="utf-8")
            cfg = {"status": str(d / "s.json"), "control": str(d / "c.json"), "memory_dir": str(d / "mem")}
            (d / "a.json").write_text(json.dumps(cfg), encoding="utf-8")
            self.assertEqual(agents_main(["--config", str(d / "a.json"), "--once"]), 0)
            a = json.loads((d / "aegis-agents.json").read_text(encoding="utf-8"))
            self.assertEqual(a["memory_stats"]["trades"], 1)
            self.assertEqual(a["faults"], [])


if __name__ == "__main__":
    unittest.main()


class SwarmViewTest(unittest.TestCase):
    def test_view_keeps_sources_ratings_and_history(self):
        from aegis_agents.stalkers import SwarmView

        v = SwarmView(None, 30, 4)
        v.start()
        self.assertTrue(v.view()["busy"])
        rep = {"seen_at": "2026-12-03T10:00:00+00:00",
               "sources": {"cot": {"ok": True, "n": 3}, "news:kitco": {"ok": False, "n": 0, "error": "HTTPError 404"}},
               "rated": [{"story": "a", "title": "Fed cuts", "impact": 1.0, "why": "ниже ставки", "by": 2}],
               "index": {"at": "2026-12-03T10:00:00+00:00", "stalker_impact_24h": 0.5, "news_gold_tone_24h": 0.1}}
        v.done(rep, 3.21)
        d = v.view()
        self.assertFalse(d["busy"])
        self.assertEqual(d["seconds"], 3.2)
        self.assertFalse(d["sources"]["news:kitco"]["ok"])
        self.assertEqual(d["rated"][0]["by"], 2)
        self.assertEqual(d["history"][-1]["impact"], 0.5)
        self.assertIsNotNone(d["next_at"])

    def test_a_failed_run_marks_sources_failed(self):
        from aegis_agents.stalkers import SwarmView

        v = SwarmView(None, 30, 4)
        v.done({"seen_at": "x", "sources": {"cot": {"ok": True, "n": 1}}}, 1)
        v.done(None, 1, "RuntimeError: boom")
        self.assertFalse(v.view()["sources"]["cot"]["ok"])

    def test_view_reads_history_from_store(self):
        import tempfile
        from aegis_agents.stalkers import SwarmView
        from aegis_sentiment.store import Store, utc_now

        with tempfile.TemporaryDirectory() as d:
            st = Store(d)
            st.append("index", [{"at": "2026-12-01T00:00:00+00:00", "stalker_impact_24h": -0.3}], utc_now())
            st.append("stalker", [{"story": "s", "title": "Gold slips", "impact": -1, "why": "доллар", "by": 1}], utc_now())
            v = SwarmView(st, 30, 4)
            self.assertEqual(v.history[0]["impact"], -0.3)
            self.assertEqual(v.rated[0]["title"], "Gold slips")
            self.assertEqual(v.last_index["stalker_impact_24h"], -0.3)
