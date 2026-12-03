"""Failure handling of the live trader: refused closes, lost stops, stale data, person commands,
and the MT5 adapter's retries and passed-stop fallback (against a fake terminal)."""

import datetime as dt
import json
import pathlib
import tempfile
import types
import unittest

from aegis_live.__main__ import read_control, write_status
from aegis_live.broker import MT5Broker, PaperBroker
from aegis_live.engine import RiskLimits, RiskManager, RiskState, Trader
from aegis_live.sleeves import Bar, RangeBreakout, Timed

from test_live import flat_bars, run


class StubbornBroker(PaperBroker):
    """Refuses the first `n` closes, like a terminal that lost the connection for a moment."""

    def __init__(self, n, **kw):
        super().__init__(10_000, cost_rt=0, slip=0, spread=0.3, **kw)
        self.refuse = n

    def close(self, pos_id):
        if self.refuse:
            self.refuse -= 1
            return False
        return super().close(pos_id)


def asia():
    return Timed("asia", 1.0, enter=1805, leave=200)


class HardeningTest(unittest.TestCase):
    def make(self, br, sleeves, lim=None):
        return Trader(br, sleeves, RiskManager(lim or RiskLimits(), RiskState()), None, log=lambda s: None)

    def test_refused_close_is_retried_until_flat(self):
        br = StubbornBroker(3)
        tr = self.make(br, [asia()])
        start = dt.datetime(2026, 3, 2, 18, 0)
        run(tr, br, flat_bars(start, 8 * 60 + 10))  # through the 02:00 exit
        self.assertEqual(br.positions(), [])
        self.assertEqual(tr.book.must_close, [])
        self.assertEqual(len(br.closed), 1)

    def test_position_without_stop_gets_one(self):
        br = PaperBroker(10_000, cost_rt=0, slip=0, spread=0.3)
        tr = self.make(br, [])
        br.set_price(2000.0)
        pid = br.market("london_30m", 1, 0.1, 0)
        self.assertEqual(br.positions()[0].sl, 0)
        run(tr, br, flat_bars(dt.datetime(2026, 3, 3, 9, 0), 1))
        p = br.positions()[0]
        self.assertEqual(p.id, pid)
        self.assertAlmostEqual(p.sl, p.entry * 0.98, places=2)

    def test_stale_bars_block_new_entries(self):
        br = PaperBroker(10_000, cost_rt=0, slip=0, spread=0.3)
        tr = self.make(br, [asia()])
        old = flat_bars(dt.datetime(2026, 3, 2, 17, 0), 30)  # nothing after 17:29
        br.set_price(2000.0)
        for b in old:
            br.feed(b)
        for m in range(6, 12):
            tr.step(dt.datetime(2026, 3, 2, 18, m), br.bars(3000))
        self.assertEqual(br.positions(), [])
        self.assertTrue(any("no fresh bars" in e for e in tr.events))

    def test_pause_blocks_entries_but_exits_still_happen(self):
        br = PaperBroker(10_000, cost_rt=0, slip=0, spread=0.3)
        tr = self.make(br, [asia()])
        start = dt.datetime(2026, 3, 2, 18, 0)
        run(tr, br, flat_bars(start, 10))
        self.assertEqual(len(br.positions()), 1)
        tr.control.paused = True
        run(tr, br, flat_bars(start + dt.timedelta(minutes=10), 8 * 60))
        self.assertEqual(br.positions(), [])  # closed at 02:00 while paused
        run(tr, br, flat_bars(dt.datetime(2026, 3, 3, 18, 0), 15))
        self.assertEqual(br.positions(), [])  # next entry skipped
        self.assertTrue(any("paused" in e for e in tr.events))

    def test_control_file_one_shot_commands(self):
        br = PaperBroker(10_000, cost_rt=0, slip=0, spread=0.3)
        tr = self.make(br, [asia()])
        tr.risk.st.halted = "dd"
        path = pathlib.Path(tempfile.mkdtemp()) / "control.json"
        path.write_text(json.dumps({"paused": False, "reset_halt": True, "seq": 1}), encoding="utf-8")
        read_control(path, tr)
        run(tr, br, flat_bars(dt.datetime(2026, 3, 2, 18, 0), 10))
        self.assertEqual(tr.risk.st.halted, "")
        self.assertEqual(len(br.positions()), 1)
        tr.risk.st.halted = "dd"
        read_control(path, tr)  # same seq: not applied again
        self.assertFalse(tr.control.reset_halt)
        path.write_text(json.dumps({"flatten": True, "seq": 2}), encoding="utf-8")
        read_control(path, tr)
        run(tr, br, flat_bars(dt.datetime(2026, 3, 2, 18, 10), 1))
        self.assertEqual(br.positions(), [])

    def test_status_file_is_valid_json(self):
        br = PaperBroker(10_000, cost_rt=0, slip=0, spread=0.3)
        tr = self.make(br, [asia()])
        run(tr, br, flat_bars(dt.datetime(2026, 3, 2, 18, 0), 10))
        path = pathlib.Path(tempfile.mkdtemp()) / "status.json"
        write_status(path, tr, {"account": 1})
        d = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(d["account"], 1)
        self.assertEqual(len(d["positions"]), 1)
        self.assertEqual([s["name"] for s in d["sleeves"]], ["asia"])

    def test_vanished_pending_orders_are_forgotten(self):
        br = PaperBroker(10_000, cost_rt=0, slip=0, spread=0.3)
        orb = RangeBreakout("ny_orb15", 0.5, r0=930, r1=945, w1=1200, x=1600, target_r=2.0)
        tr = self.make(br, [orb])
        day = dt.datetime(2026, 3, 3, 9, 0)
        run(tr, br, flat_bars(day, 45, rng=1.0) + flat_bars(day + dt.timedelta(minutes=45), 1, rng=0.1))
        self.assertIn("ny_orb15", tr.book.pending)
        for o in br.orders():  # removed by hand in the terminal
            br.cancel(o.id)
        run(tr, br, flat_bars(day + dt.timedelta(minutes=46), 1, rng=0.1))
        self.assertNotIn("ny_orb15", tr.book.pending)


class FakeMT5:
    ORDER_TYPE_BUY, ORDER_TYPE_SELL, ORDER_TYPE_BUY_STOP, ORDER_TYPE_SELL_STOP = 0, 1, 4, 5
    TRADE_ACTION_DEAL, TRADE_ACTION_PENDING, TRADE_ACTION_SLTP, TRADE_ACTION_REMOVE = 1, 5, 6, 8
    ORDER_FILLING_FOK, ORDER_FILLING_IOC, ORDER_FILLING_RETURN = 0, 1, 2
    ORDER_TIME_GTC, POSITION_TYPE_BUY, TIMEFRAME_M1 = 0, 0, 1
    TRADE_RETCODE_DONE, ACCOUNT_MARGIN_MODE_RETAIL_HEDGING = 10009, 2

    def __init__(self, codes):
        self.codes, self.sent = list(codes), []

    def account_info(self):
        return types.SimpleNamespace(margin_mode=2, equity=10_000.0)

    def symbol_select(self, s, on):
        return True

    def symbol_info(self, s):
        return types.SimpleNamespace(filling_mode=2, digits=2, volume_step=0.01)

    def symbol_info_tick(self, s):
        return types.SimpleNamespace(bid=2010.0, ask=2010.3, time=0)

    def order_send(self, req):
        self.sent.append(dict(req))
        code = self.codes.pop(0) if self.codes else 10009
        return types.SimpleNamespace(retcode=code, comment=str(code), order=len(self.sent), deal=0)


class MT5AdapterTest(unittest.TestCase):
    def broker(self, codes):
        m = FakeMT5(codes)
        b = MT5Broker(m)
        b.sleep = lambda s: None
        return m, b

    def test_transient_errors_are_retried(self):
        m, b = self.broker([10004, 10031, 10009])  # requote, no connection, done
        self.assertIsNotNone(b.market("asia", 1, 0.1, 1990.0))
        self.assertEqual(len(m.sent), 3)
        self.assertEqual(m.sent[-1]["price"], 2010.3)

    def test_permanent_error_is_not_retried(self):
        m, b = self.broker([10019])  # no money
        self.assertIsNone(b.market("asia", 1, 0.1, 1990.0))
        self.assertEqual(len(m.sent), 1)

    def test_passed_buy_stop_becomes_market_entry(self):
        m, b = self.broker([10015, 10009])
        oid = b.buy_stop("ny_orb15", 2005.0, 0.1, 1995.0, 2025.0)
        self.assertIsNotNone(oid)
        self.assertEqual(m.sent[-1]["action"], FakeMT5.TRADE_ACTION_DEAL)
        self.assertEqual((m.sent[-1]["sl"], m.sent[-1]["tp"]), (1995.0, 2025.0))

    def test_passed_stop_beyond_its_own_stop_loss_is_skipped(self):
        m, b = self.broker([10015])
        self.assertIsNone(b.sell_stop("ny_orb15", 2015.0, 0.1, 2008.0, 2000.0))  # price above the SL
        self.assertEqual(len(m.sent), 1)


if __name__ == "__main__":
    unittest.main()
