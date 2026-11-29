"""trader-icc: rules on synthetic charts where the right answer is known."""

import json
import os
import tempfile
import unittest

from _load import load

icc = load("trader-icc", "icc")

BASE = 1772461800          # 2026-03-02 14:30 UTC = 9:30 a.m. New York (EST), a Monday

# A clean bullish ICC on 1h bars (pivot 2 for levels, 1 for entries):
# swing high 102 (bar 2), swing low 98 (bar 5), close 102.8 breaks 102 (bar 8, the indication),
# the leg makes a new high 105 (bar 10), pulls back to 101.0 (the correction),
# breaks its lower high 103 at 103.4 (bar 17, the continuation), hits 105 (bar 18).
BULL = [
    (100.0, 100.5, 99.5, 100.0), (100.0, 101.0, 99.8, 100.8), (100.8, 102.0, 100.5, 101.5),
    (101.5, 101.6, 100.5, 100.8), (100.8, 101.0, 99.0, 99.5), (99.5, 99.6, 98.0, 98.5),
    (98.5, 100.0, 98.4, 99.8), (99.8, 101.0, 99.5, 100.9), (100.9, 103.0, 100.8, 102.8),
    (102.8, 104.0, 102.5, 103.8), (103.8, 105.0, 103.5, 104.5), (104.5, 104.8, 103.5, 103.8),
    (103.8, 104.0, 102.4, 102.6), (102.6, 102.8, 101.8, 102.0), (102.0, 103.0, 101.6, 102.2),
    (102.2, 102.5, 101.2, 101.4), (101.4, 102.0, 101.0, 101.9), (101.9, 103.6, 101.8, 103.4),
    (103.4, 105.2, 103.3, 105.0),
]


def stamps(n):
    out = []
    for i in range(n):
        day, k = divmod(i, 7)
        out.append(BASE + day * 86400 + k * 3600)
    return out


def bars(ohlc, minutes=60):
    return [{"t": t, "m": minutes, "o": o, "h": h, "l": l, "c": c} for t, (o, h, l, c) in zip(stamps(len(ohlc)), ohlc)]


def flip(ohlc, around=200.0):
    return [(around - o, around - l, around - h, around - c) for o, h, l, c in ohlc]


CFG = {"htf": "1h", "ltf": "1h", "pivot": 2, "ltf_pivot": 1, "min_r": 0.5, "max_days": 5,
       "buffer": 0.0, "sessions": None, "timeout": 60, "flat_by": None}


class TestRules(unittest.TestCase):
    def run_side(self, ohlc, sides=("long", "short"), **over):
        b = bars(ohlc)
        return icc.backtest(b, b, dict(CFG, **over), sides)

    def test_bullish_icc_one_trade(self):
        trades, _ = self.run_side(BULL)
        self.assertEqual(len(trades), 1)
        t = trades[0]
        self.assertEqual(t["side"], "long")
        self.assertEqual((t["level"], t["origin"], t["high"]), (102.0, 98.0, 105.0))
        self.assertEqual((t["entry"], t["stop"], t["target"]), (103.4, 101.0, 105.0))
        self.assertEqual(t["how"], "target")
        self.assertAlmostEqual(t["result_r"], 1.6 / 2.4)

    def test_mirror_is_a_short(self):
        trades, _ = self.run_side(flip(BULL))
        self.assertEqual(len(trades), 1)
        t = trades[0]
        self.assertEqual(t["side"], "short")
        self.assertAlmostEqual(t["entry"], 96.6)
        self.assertAlmostEqual(t["stop"], 99.0)
        self.assertAlmostEqual(t["target"], 95.0)
        self.assertAlmostEqual(t["result_r"], 1.6 / 2.4)

    def test_min_r_filters(self):
        trades, _ = self.run_side(BULL, min_r=1.0)
        self.assertEqual(trades, [])

    def test_correction_through_origin_voids(self):
        broken = list(BULL)
        broken[16] = (101.4, 102.0, 97.5, 101.9)     # the pullback breaks the 98 origin
        trades, states = self.run_side(broken, sides=("long",))
        self.assertEqual(trades, [])
        self.assertEqual(states["long"]["phase"], "idle")

    def test_stop_first_when_bar_touches_both(self):
        both = list(BULL)
        both[18] = (103.4, 105.2, 100.9, 105.0)
        trades, _ = self.run_side(both, sides=("long",))
        self.assertEqual(trades[0]["how"], "stop")
        self.assertEqual(trades[0]["result_r"], -1.0)

    def test_state_mid_setup(self):
        _, states = self.run_side(BULL[:15], sides=("long",))
        st = states["long"]
        self.assertEqual(st["phase"], "correction")
        self.assertEqual((st["level"], st["high"]), (102.0, 105.0))


class TestHelpers(unittest.TestCase):
    def test_sessions(self):
        self.assertTrue(icc.in_session(BASE, ["ny"]))                 # 9:30 NY Monday
        self.assertFalse(icc.in_session(BASE - 3600, ["ny"]))         # 8:30
        self.assertTrue(icc.in_session(BASE - 3600, ["london"]))
        self.assertFalse(icc.in_session(BASE + 5 * 86400, ["ny"]))    # Saturday

    def test_summary(self):
        tr = [{"result_r": 2.0, "r": 2.0, "how": "target", "side": "long"},
              {"result_r": -1.0, "r": 2.0, "how": "stop", "side": "long"},
              {"result_r": -1.0, "r": 2.0, "how": "stop", "side": "short"}]
        s = icc.summary(tr)
        self.assertAlmostEqual(s["profit_factor"], 1.0)
        self.assertAlmostEqual(s["breakeven_win_rate"], 1 / 3)
        self.assertAlmostEqual(s["max_drawdown_r"], -2.0)
        self.assertIn("too few", icc.verdict(s))

    def test_cli_offline(self):
        ts = stamps(len(BULL))
        doc = {"chart": {"result": [{"timestamp": ts, "indicators": {"quote": [{
            "open": [b[0] for b in BULL], "high": [b[1] for b in BULL],
            "low": [b[2] for b in BULL], "close": [b[3] for b in BULL]}]}}]}}
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "h.json")
            with open(p, "w") as fh:
                json.dump(doc, fh)
            out = os.path.join(d, "icc.json")
            rc = icc.main(["backtest", "DEMO", "--ltf", "1h", "--htf-file", p, "--pivot", "2",
                           "--ltf-pivot", "1", "--min-r", "0.5", "--session", "all",
                           "--now", "2026-03-06T00:00:00", "--write", out, "--json"])
            self.assertEqual(rc, 0)
            with open(out) as fh:
                saved = json.load(fh)
            self.assertEqual(saved["summary"]["trades"], 1)


if __name__ == "__main__":
    unittest.main()
