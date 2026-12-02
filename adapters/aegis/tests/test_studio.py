import datetime as dt
import json
import pathlib
import random
import unittest

from aegis_live.broker import MAGIC_BASE, PaperBroker, magic, register
from aegis_live.engine import RiskLimits, RiskManager, RiskState, Trader
from aegis_live.sleeves import Bar, portfolio
from aegis_studio import backtest
from aegis_studio.spec import SpecError, compile_spec, load_dir, parse

ROOT = pathlib.Path(__file__).resolve().parents[1]
STRAT = ROOT / "strategies"


def walk(n_days=40, seed=5, start=dt.datetime(2026, 1, 4, 17, 0)):
    """Random-walk gold minutes over weekdays, enough to trigger every sleeve many times."""
    rng = random.Random(seed)
    px, out, t = 2600.0, [], start
    end = start + dt.timedelta(days=n_days)
    while t < end:
        wd = (t + dt.timedelta(hours=7)).weekday()
        if wd < 5:
            o = px
            c = o + rng.gauss(0, 0.6)
            h, l = max(o, c) + abs(rng.gauss(0, 0.3)), min(o, c) - abs(rng.gauss(0, 0.3))
            out.append(Bar(t, o, h, l, c))
            px = c
        t += dt.timedelta(minutes=1)
    return out


def trades(sleeves, bars):
    br = PaperBroker(50_000, cost_rt=0.12, slip=0.03, spread=0.3)
    tr = Trader(br, sleeves, RiskManager(RiskLimits(), RiskState()), None, log=lambda s: None)
    for b in bars:
        br.set_price(b.o)
        tr.step(b.t, br.bars(3000))
        br.feed(b)
    return [(c["sleeve"], c["side"], round(c["entry"], 4), round(c["exit"], 4), c["why"], round(c["pnl"], 4))
            for c in br.closed], br.equity()


class SameAsBuiltIn(unittest.TestCase):
    def test_strategy_files_trade_exactly_like_the_built_in_portfolio(self):
        bars = walk()
        a, ea = trades(portfolio(), bars)
        b, eb = trades(load_dir(STRAT), bars)
        self.assertGreater(len(a), 60)
        self.assertEqual({x[0] for x in a}, {"asia", "london_range", "london_30m", "ny_orb15", "williams"})
        self.assertEqual(sorted(a), sorted(b))
        self.assertAlmostEqual(ea, eb, places=6)


def base(**kw):
    d = {"name": "t", "sizing": {"risk_pct": 0.5}, "entry": {"type": "range_breakout",
         "range": {"from": "09:30", "to": "09:45"}}, "target": {"r": 2}, "exit_at": "16:00"}
    d.update(kw)
    return d


class Parse(unittest.TestCase):
    def test_errors_name_the_field(self):
        cases = [
            (base(name="a b"), "name"),
            (base(exit_at=None), "exit_at"),
            (base(entry={"type": "range_breakout", "range": {"from": "9.30", "to": "09:45"}}), "entry.range.from"),
            (base(entry={"type": "nope"}), "entry.type"),
            (base(stop={"type": "usd"}), "stop.value"),
            (base(sizing={}), "risk_pct"),
            (base(sizing={"risk_pct": 9}), "sizing.risk_pct"),
            (base(days=["mon", "xyz"]), "days"),
            (base(stop={"type": "none"}), "stop.type none"),
        ]
        for d, word in cases:
            with self.assertRaises(SpecError, msg=word) as e:
                parse(d)
            self.assertIn(word, str(e.exception))

    def test_duplicate_names_in_a_folder(self):
        import tempfile

        with tempfile.TemporaryDirectory() as t:
            for f in ("a.json", "b.json"):
                (pathlib.Path(t) / f).write_text(json.dumps(base()))
            with self.assertRaises(SpecError):
                load_dir(t)

    def test_disabled_file_is_skipped(self):
        import tempfile

        with tempfile.TemporaryDirectory() as t:
            (pathlib.Path(t) / "a.json").write_text(json.dumps(base(enabled=False)))
            self.assertEqual(load_dir(t), [])


class Variants(unittest.TestCase):
    def day(self):
        t0 = dt.datetime(2026, 3, 3, 9, 0)
        bars = [Bar(t0 + dt.timedelta(minutes=i), 2000, 2001, 1999, 2000) for i in range(45)]
        bars += [Bar(t0 + dt.timedelta(minutes=45 + i), 2000 + i, 2001 + i, 1999.5 + i, 2000.5 + i) for i in range(15)]
        return bars

    def test_short_only_never_buys(self):
        t, _ = trades([compile_spec(base(entry={"type": "range_breakout", "direction": "short",
                                                 "range": {"from": "09:30", "to": "09:45"}}))], self.day())
        self.assertEqual(t, [])

    def test_long_only_takes_the_upside(self):
        t, _ = trades([compile_spec(base(entry={"type": "range_breakout", "direction": "long",
                                                 "range": {"from": "09:30", "to": "09:45"}}))], self.day())
        self.assertEqual([(x[1], x[4]) for x in t], [(1, "target")])

    def test_weekday_filter(self):
        # 2026-03-03 is a Tuesday
        t, _ = trades([compile_spec(base(days=["mon", "wed"]))], self.day())
        self.assertEqual(t, [])

    def test_range_width_filter(self):
        t, _ = trades([compile_spec(base(entry={"type": "range_breakout", "max_range_usd": 1.0,
                                                 "range": {"from": "09:30", "to": "09:45"}}))], self.day())
        self.assertEqual(t, [])

    def test_fixed_dollar_stop_sets_the_risk(self):
        t, _ = trades([compile_spec(base(stop={"type": "usd", "value": 2.0}))], self.day())
        self.assertEqual(len(t), 1)
        side, entry, exit_ = t[0][1], t[0][2], t[0][3]
        self.assertEqual(side, 1)
        self.assertAlmostEqual(exit_ - entry, 4.0, delta=0.1)  # 2R on a $2 stop

    def test_market_entry_with_stop_and_target(self):
        d = {"name": "m", "sizing": {"risk_pct": 0.5}, "entry": {"type": "market", "at": "09:45", "side": "long"},
             "stop": {"type": "usd", "value": 2.0}, "target": {"r": 1.5}, "exit_at": "16:00"}
        t, _ = trades([compile_spec(d)], self.day())
        self.assertEqual([(x[1], x[4]) for x in t], [(1, "target")])
        self.assertAlmostEqual(t[0][3] - t[0][2], 3.0, places=1)


class Magic(unittest.TestCase):
    def test_built_in_numbers_stay_and_custom_ones_are_stable(self):
        self.assertEqual(magic("asia"), MAGIC_BASE + 1)
        m = magic("my_gold_orb")
        self.assertTrue(MAGIC_BASE + 10 <= m < MAGIC_BASE + 100)
        self.assertEqual(m, magic("my_gold_orb"))
        register(["asia", "my_gold_orb"])


class Cli(unittest.TestCase):
    def test_backtest_cli_on_a_parquet(self):
        import tempfile

        import pandas as pd

        bars = walk(12)
        df = pd.DataFrame({"o": [b.o for b in bars], "h": [b.h for b in bars], "l": [b.l for b in bars],
                           "c": [b.c for b in bars]}, index=pd.DatetimeIndex([b.t for b in bars]))
        with tempfile.TemporaryDirectory() as t:
            p = pathlib.Path(t) / "m1.parquet"
            df.to_parquet(p)
            out = pathlib.Path(t) / "r.json"
            self.assertEqual(backtest.main(["--strategies", str(STRAT), "--bars", str(p), "--json", str(out)]), 0)
            r = json.loads(out.read_text())
            self.assertGreater(r["trades"], 10)
            self.assertEqual(len(r["trade_list"]), r["trades"])
            self.assertTrue(r["curve"])
            self.assertIn("williams", r["by_strategy"])


if __name__ == "__main__":
    unittest.main()


class History(unittest.TestCase):
    def test_mt5_csv_export_is_shifted_to_new_york(self):
        import tempfile

        with tempfile.TemporaryDirectory() as t:
            p = pathlib.Path(t) / "XAUUSD_M1.csv"
            p.write_text("<DATE>\t<TIME>\t<OPEN>\t<HIGH>\t<LOW>\t<CLOSE>\t<TICKVOL>\n"
                         "2026.03.03\t16:30:00\t2000.0\t2001.0\t1999.0\t2000.5\t10\n")
            bars = backtest.load_bars(p)
            self.assertEqual(bars[0].t, dt.datetime(2026, 3, 3, 9, 30))
            self.assertEqual((bars[0].o, bars[0].c), (2000.0, 2000.5))


class Check(unittest.TestCase):
    def test_check_mode_reports_the_bad_field(self):
        import contextlib
        import io
        import tempfile

        with tempfile.TemporaryDirectory() as t:
            p = pathlib.Path(t) / "x.json"
            p.write_text(json.dumps(base(exit_at=None)))
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = backtest.main(["--check", "--file", str(p)])
            self.assertEqual(code, 2)
            self.assertIn("exit_at", json.loads(buf.getvalue())["error"])
            p.write_text(json.dumps(base()))
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(backtest.main(["--check", "--file", str(p)]), 0)
