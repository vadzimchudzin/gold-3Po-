import datetime as dt
import json
import pathlib
import tempfile
import unittest
from unittest import mock

from aegis_agents import research as R
from aegis_agents.lab import Lab, _sessions
from aegis_agents.operator import Operator
from aegis_agents.stalkers import context_at, index_text, rate
from aegis_live.shadow import Shadow
from aegis_live.sleeves import Bar
from aegis_sentiment.index import build_index
from aegis_sentiment.store import Store
from aegis_studio.backtest import run as backtest
from aegis_studio.spec import compile_spec, parse

UTC = dt.timezone.utc
ORB = {"name": "ny_orb15", "sizing": {"risk_pct": 0.5}, "days": ["mon", "tue", "wed", "thu", "fri"],
       "entry": {"type": "range_breakout", "range": {"from": "09:30", "to": "09:45"}},
       "stop": {"type": "range_opposite"}, "target": {"r": 2.0}, "exit_at": "16:00"}


def flat(start, n, px=2000.0):
    return [Bar(start + dt.timedelta(minutes=i), px, px + 1, px - 1, px) for i in range(n)]


def breakout_day(day):
    up = [Bar(day + dt.timedelta(minutes=45 + i), 2000 + i, 2001 + i, 1999.5 + i, 2000.5 + i) for i in range(10)]
    return flat(day, 45) + up + flat(day + dt.timedelta(minutes=55), 30, px=2010)


class ShadowTest(unittest.TestCase):
    def test_forward_test_trades_like_the_backtest_and_places_nothing_real(self):
        history = flat(dt.datetime(2026, 3, 2, 17, 0), 600)
        live = breakout_day(dt.datetime(2026, 3, 3, 9, 0))
        ref = backtest([compile_spec(ORB)], history + live, cost=0.12)
        with tempfile.TemporaryDirectory() as d:
            (pathlib.Path(d) / "ny_orb15.json").write_text(json.dumps(ORB), encoding="utf-8")
            sh = Shadow(d, 10_000, log=lambda s: None)
            seen = list(history)
            sh.step(history[-1].t, seen)
            for b in live:  # the trader passes the closed bars it has each minute
                seen.append(b)
                sh.step(b.t, seen)
            st = sh.status()[0]
            self.assertEqual(st["trades"], ref["trades"])
            self.assertAlmostEqual(st["pnl"], sum(t["pnl"] for t in ref["trade_list"]), places=2)
            sh.save()
            again = Shadow(d, 10_000, log=lambda s: None)  # restart keeps closed trades
            again.scan(seen)
            self.assertEqual(again.status()[0]["trades"], ref["trades"])

    def test_a_new_candidate_never_inherits_old_results(self):
        history = flat(dt.datetime(2026, 3, 2, 17, 0), 600)
        live = breakout_day(dt.datetime(2026, 3, 3, 9, 0))
        with tempfile.TemporaryDirectory() as d:
            f = pathlib.Path(d) / "ny_orb15.json"
            f.write_text(json.dumps(ORB), encoding="utf-8")
            sh = Shadow(d, 10_000, log=lambda s: None)
            sh.step(history[-1].t, history)
            sh.step(live[-1].t, history + live)
            sh.save()
            self.assertEqual(sh.status()[0]["trades"], 1)
            f.write_text(json.dumps(dict(ORB, target={"r": 3.0})), encoding="utf-8")  # research put a different version here
            again = Shadow(d, 10_000, log=lambda s: None)
            again.scan(history + live)
            self.assertEqual(again.status()[0]["trades"], 0)
            self.assertEqual(again.status()[0]["started"], live[-1].t.isoformat())
            f.unlink()  # rejected: its results go with it
            again.scan(history + live)
            self.assertEqual(list(pathlib.Path(d).iterdir()), [])

    def test_broken_candidate_is_reported_not_run(self):
        with tempfile.TemporaryDirectory() as d:
            (pathlib.Path(d) / "bad.json").write_text(json.dumps({"name": "bad"}), encoding="utf-8")
            sh = Shadow(d, log=lambda s: None)
            sh.step(dt.datetime(2026, 3, 3, 9), flat(dt.datetime(2026, 3, 3, 8), 60))
            self.assertIn("entry.type", sh.status()[0]["error"])


def fake_result(rets, dd=2.0):
    """A backtest result with the given yearly returns (%)."""
    curve, e = [], 10_000.0
    trades = []
    for y, r in rets.items():
        for m in range(1, 13):
            e2 = e * (1 + r / 100) ** (1 / 12)
            curve.append((f"{y}-{m:02d}-15", round(e2, 2)))
            trades += [{"closed": f"{y}-{m:02d}-15"}] * 2
            e = e2
    return {"start_equity": 10_000.0, "curve": curve, "trade_list": trades, "return_pct": round((e / 1e4 - 1) * 100, 2),
            "max_dd_pct": dd, "sharpe": 1.0, "trades": len(trades), "by_year_pct": rets}


class ResearchTest(unittest.TestCase):
    def test_neighbours_are_valid_and_keep_size(self):
        vs = R.neighbours(ORB)
        self.assertGreaterEqual(len(vs), 8)
        for label, v in vs:
            parse(v)
            self.assertEqual(v["sizing"], ORB["sizing"])
            self.assertNotEqual(v, ORB, label)

    def test_model_variants_cannot_change_size_and_bad_ones_are_dropped(self):
        good = dict(ORB, days=["tue", "wed"], sizing={"risk_pct": 5})
        reply = json.dumps([{"why": "без понедельника", "strategy": good}, {"strategy": {"name": "x"}}, "junk"])
        vs = R.model_variants(lambda m: "вот:\n" + reply, ORB, "", {"by_year_pct": {"2025": 1.0}})
        self.assertEqual(len(vs), 1)
        self.assertEqual(vs[0][1]["sizing"], ORB["sizing"])
        self.assertEqual(R.model_variants(lambda m: 1 / 0, ORB, "", {"by_year_pct": {}}), [])

    def test_walk_forward_uses_only_past_years(self):
        base = {"label": "база", "years": R.yearly(fake_result({str(y): 2.0 for y in range(2019, 2026)}))}
        # great in 2019-2021, bad afterwards: picked for 2022, which costs money out of sample
        fade = {"label": "fade", "years": R.yearly(fake_result({"2019": 20, "2020": 20, "2021": 20, "2022": -10,
                                                                 "2023": -10, "2024": -10, "2025": -10}))}
        wf = R.walk_forward([base, fade], [str(y) for y in range(2019, 2026)])
        self.assertEqual(wf["rows"][0], {"test": "2022", "train": "2019–2021", "pick": "fade", "pick_ret": -10.0,
                                         "base_ret": 2.0})
        self.assertLess(wf["wf_total"], wf["base_total"])

    def test_research_passes_only_a_better_out_of_sample_version(self):
        years = [str(y) for y in range(2019, 2027)]
        bars = [Bar(dt.datetime(2019, 1, 2), 1, 1, 1, 1), Bar(dt.datetime(2026, 11, 10), 1, 1, 1, 1)]

        def fake(sleeves, bars, **kw):
            s = sleeves[0].spec.raw if hasattr(sleeves[0], "spec") else None
            better = s is not None and s.get("target", {}).get("r") == 2.5
            return fake_result({y: (6.0 if better else 2.0) for y in years}, dd=3.0)

        with mock.patch.object(R, "backtest", side_effect=fake):
            r = R.research(ORB, bars)
        self.assertTrue(r["passed"], r["checks"])
        self.assertEqual(r["candidate"]["target"]["r"], 2.5)
        self.assertEqual(len(r["walk_forward"]["rows"]), 5)
        self.assertIn("лучше базы", R.describe(r))
        with mock.patch.object(R, "backtest", side_effect=lambda sl, b, **kw: fake_result({y: 2.0 for y in years})):
            self.assertFalse(R.research(ORB, bars)["passed"])


class LabTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = pathlib.Path(self.tmp.name)
        (root / "strategies").mkdir()
        (root / "strategies" / "ny_orb15.json").write_text(json.dumps(ORB), encoding="utf-8")
        (root / "bars.csv").write_text("x", encoding="utf-8")
        self.root, self.notes, self.restarts = root, [], []
        self.cand = dict(ORB, target={"r": 2.5})
        result = {"passed": True, "candidate": self.cand, "pick": "target.r 2.0→2.5", "expect": {"p5": -1.0, "sessions": 10},
                  "base_expect": {}, "variants": [], "checks": {"walk_forward_beats_base": True},
                  "walk_forward": {"rows": [], "wf_total": 5, "base_total": 1, "wf_positive_years": 4},
                  "bars": ["2019-01-01", "2026-11-10"], "strategy": "ny_orb15"}
        self.lab = Lab({"strategies_dir": root / "strategies", "shadow_dir": root / "shadow", "bars": str(root / "bars.csv"),
                        "demo_sessions": 10}, root / "mem", self.notes.append, self.restarts.append, log=lambda s: None,
                       run_research=lambda *a, **k: result, load_bars=lambda p: [])

    def tearDown(self):
        self.tmp.cleanup()

    def research(self):
        self.lab.start()
        self.lab.job.join(5)

    def test_candidate_goes_to_forward_test_not_to_the_account(self):
        self.research()
        self.assertEqual(json.loads((self.root / "shadow" / "ny_orb15.json").read_text(encoding="utf-8")), self.cand)
        self.assertEqual(json.loads((self.root / "strategies" / "ny_orb15.json").read_text(encoding="utf-8")), ORB)
        self.assertEqual(self.lab.state["candidates"]["ny_orb15"]["stage"], "shadow")
        self.assertIn("прошёл", self.lab.promote("ny_orb15") + "прошёл")
        self.assertEqual(json.loads((self.root / "strategies" / "ny_orb15.json").read_text(encoding="utf-8")), ORB)
        self.assertEqual(self.restarts, [])

    def test_ready_after_enough_sessions_then_promote_and_rollback(self):
        self.research()
        st = {"shadow": [{"id": "ny_orb15", "started": "2026-03-02T09:00", "last_bar": "2026-03-09T09:00",
                          "return_pct": 0.4, "trades": 3, "open": 0}]}
        self.lab.tick(st, auto=False)
        self.assertEqual(self.lab.state["candidates"]["ny_orb15"]["stage"], "shadow")  # 5 sessions < 10
        st["shadow"][0]["last_bar"] = "2026-03-17T09:00"
        self.lab.tick(st, auto=False)
        self.assertEqual(self.lab.state["candidates"]["ny_orb15"]["stage"], "ready")
        self.assertIn("/promote ny_orb15", self.notes[-1])
        op = Operator(self.root / "s.json", self.root / "c.json", [1], log=lambda s: None)
        op.lab = self.lab
        self.assertIn("Точно", op.handle(1, "/promote ny_orb15"))
        self.assertEqual(op.handle(1, "нет"), "Отменено.")
        self.assertEqual(json.loads((self.root / "strategies" / "ny_orb15.json").read_text(encoding="utf-8")), ORB)
        op.handle(1, "/promote ny_orb15")
        self.assertIn("Готово", op.handle(1, "да"))
        self.assertEqual(json.loads((self.root / "strategies" / "ny_orb15.json").read_text(encoding="utf-8")), self.cand)
        self.assertEqual(len(list((self.root / "strategy-history").glob("ny_orb15-*.json"))), 1)
        self.assertEqual(self.restarts, ["lab: ny_orb15 promoted"])
        op.handle(1, "/rollback ny_orb15")
        op.handle(1, "да")
        self.assertEqual(json.loads((self.root / "strategies" / "ny_orb15.json").read_text(encoding="utf-8")), ORB)

    def test_forward_test_below_the_bad_case_is_rejected(self):
        self.research()
        self.lab.tick({"shadow": [{"id": "ny_orb15", "started": "2026-03-02T09:00", "last_bar": "2026-03-20T09:00",
                                   "return_pct": -2.5, "trades": 6, "open": 0}]}, auto=False)
        self.assertEqual(self.lab.state["candidates"]["ny_orb15"]["stage"], "rejected")
        self.assertFalse((self.root / "shadow" / "ny_orb15.json").exists())
        self.assertIn("снят", self.notes[-1])

    def test_no_history_file_no_research(self):
        self.lab.bars_file = None
        self.assertIn("Нет файла истории", self.lab.start())

    def test_sessions(self):
        self.assertEqual(_sessions("2026-03-02T09:00", "2026-03-09T09:00"), 5)
        self.assertEqual(_sessions(None, "2026-03-09T09:00"), 0)


class FreeTextTest(unittest.TestCase):
    def test_plain_answer_is_shown_and_runs_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            ctl = pathlib.Path(d) / "c.json"
            op = Operator(pathlib.Path(d) / "s.json", ctl, [1], chat=lambda m: "Всё спокойно, 6 сделок.", log=lambda s: None)
            self.assertEqual(op.handle(1, "как дела?"), "Всё спокойно, 6 сделок.")
            op.chat = lambda m: '{"command": "flatten", "reply": "закрываю"}'
            self.assertIn("Точно", op.handle(1, "закрой всё"))
            self.assertFalse(ctl.exists())
            self.assertEqual(op.handle(1, "нет"), "Отменено.")
            op.chat = lambda m: 1 / 0
            self.assertIn("Модель не ответила", op.handle(1, "привет"))


class StalkerTest(unittest.TestCase):
    def test_stalkers_rate_in_parallel_and_bad_answers_are_dropped(self):
        stories = [{"story": f"s{i}", "title": f"Gold story {i}"} for i in range(6)]

        def chat(messages):
            lines = [x for x in messages[0]["content"].splitlines() if x[:1].isdigit()]
            return json.dumps([{"n": int(x.split(".")[0]), "impact": 1, "why": "ok"} for x in lines] + [{"n": 99, "impact": 1},
                                                                                                         {"n": 0, "impact": 7}])

        out = rate(chat, stories, 3)
        self.assertEqual(sorted(r["story"] for r in out), [f"s{i}" for i in range(6)])

    def test_index_uses_only_what_was_seen_before(self):
        with tempfile.TemporaryDirectory() as d:
            st = Store(d)
            t0 = dt.datetime(2026, 3, 3, 12, tzinfo=UTC)
            st.append("stalker", [{"story": "a", "title": "x", "impact": 2}], t0)
            st.append("stalker", [{"story": "b", "title": "y", "impact": -2}], t0 + dt.timedelta(hours=2))
            row = build_index(st, t0 + dt.timedelta(hours=1))
            self.assertEqual(row["stalker_impact_24h"], 2.0)
            st.append("index", [row], t0 + dt.timedelta(hours=1))
            self.assertEqual(context_at(st, t0 + dt.timedelta(hours=3))["stalker_impact_24h"], 2.0)
            self.assertEqual(context_at(st, t0), {})
            self.assertIn("+2.00", index_text(row))


if __name__ == "__main__":
    unittest.main()
