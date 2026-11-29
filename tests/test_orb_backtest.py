"""trader-timemachine orb_backtest: the pack's opening-range rule on hand-built days."""

import json
import os
import tempfile
import unittest

from _load import load

orb = load("trader-timemachine", "orb_backtest")

DAY = 1772461800      # 2026-03-02 14:30 UTC = 9:30 a.m. New York (EST)


def day_bars(breakout=True):
    """78 five-minute bars. Range 99-101 (mid 100). Bar 6 closes 101.50 above it,
    bar 10 reaches 104.70, then the day sits at 104.50-104.70 and closes 104.60."""
    out = []
    for i in range(78):
        if i < 3:
            b = (100.0, 101.0, 99.0, 100.5)
        elif i < 6 or not breakout:
            b = (100.5, 100.9, 100.2, 100.5)
        elif i == 6:
            b = (100.5, 101.6, 100.4, 101.5)
        elif i < 10:
            b = (101.5, 102.5, 101.2, 102.4)
        elif i == 10:
            b = (102.4, 104.7, 102.3, 104.6)
        else:
            b = (104.6, 104.7, 104.5, 104.6)
        out.append(b)
    return out


def chart(bars, start=DAY, step=300):
    ts = [start + i * step for i in range(len(bars))]
    return json.dumps({"chart": {"result": [{"timestamp": ts, "indicators": {"quote": [{
        "open": [b[0] for b in bars], "high": [b[1] for b in bars],
        "low": [b[2] for b in bars], "close": [b[3] for b in bars]}]}}]}})


class TestORB(unittest.TestCase):
    def day(self, **kw):
        days = orb.sessions(chart(day_bars(**kw)), 5)
        self.assertEqual(len(days), 1)
        return list(days.values())[0]

    def test_default_rule_hits_2r(self):
        t = orb.one_day(self.day(), 15, "or-mid", 2.0, 0.01)
        self.assertEqual((t["entry"], t["stop"], t["target"], t["how"]), (101.5, 100.0, 104.5, "target"))
        self.assertAlmostEqual(t["r"], (104.5 - 101.5 - 0.02) / 1.5)
        self.assertEqual(t["entry_end"], 9 * 60 + 30 + 35)          # the 10:00 bar closes at 10:05

    def test_or_low_2r_runs_to_the_flat_by_bar(self):
        t = orb.one_day(self.day(), 15, "or-low", 2.0, 0.01)
        self.assertEqual((t["stop"], t["target"], t["how"], t["exit"]), (99.0, 106.5, "flat", 104.6))
        self.assertAlmostEqual(t["r"], (104.6 - 101.5 - 0.02) / 2.5)

    def test_no_breakout_no_trade(self):
        self.assertIsNone(orb.one_day(self.day(breakout=False), 15, "or-mid", 2.0, 0.0))

    def test_half_days_are_skipped(self):
        self.assertEqual(orb.sessions(chart(day_bars()[:42]), 5), {})

    def test_cli_offline(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.json")
            with open(p, "w") as fh:
                fh.write(chart(day_bars()))
            out = os.path.join(d, "orb.json")
            rc = orb.main(["DEMO", "--file", "DEMO=" + p, "--now", "2026-03-03T00:00:00", "--write", out, "--json"])
            self.assertEqual(rc, 0)
            with open(out) as fh:
                doc = json.load(fh)
            self.assertEqual(doc["results"]["or-mid 2R"]["summary"]["trades"], 1)
            self.assertEqual(doc["results"]["or-mid 1R"]["trades"][0]["how"], "target")
            self.assertIn("Too few", orb.verdict(doc["results"]["or-mid 2R"]["summary"]))


if __name__ == "__main__":
    unittest.main()
