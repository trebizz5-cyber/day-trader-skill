#!/usr/bin/env python3
"""Backtest the pack's opening-range breakout across many symbols (trader-timemachine).

The rule is the one trader-entry and trader-exit use, long only:
  range    the first --or-minutes of the session (15 on 5m bars; 60 on 1h bars)
  entry    the first completed bar after the range that CLOSES above the range
           high, closing no later than 15:30 New York time; price = that close
  stop     or-mid (range midpoint) or or-low, rounded down to the cent
  target   1R or 2R from the entry; a stop under 0.05% of the price is skipped
  exit     stop first if a bar touches both, else target, else the close of
           the bar that ends at or after 15:55. One trade per symbol per day.
  costs    --slip cents a share on the way in and again on the way out

All four stop/target pairs are run in one pass, so a good result has to hold
up across them. Never places orders.

    python3 orb_backtest.py SPY QQQ AAPL MSFT NVDA TSLA AMZN META AMD GOOGL            # 5m, 60 days
    python3 orb_backtest.py SPY QQQ AAPL MSFT NVDA TSLA --interval 1h                  # 60-min range, ~2 years
    python3 orb_backtest.py SPY QQQ --write trader/orb.json
"""

import argparse
import datetime
import gzip
import json
import os
import random
import statistics
import sys
import time
import urllib.error
import urllib.request

UA = "Mozilla/5.0 (trader-timemachine orb backtest)"
RANGE = {"5m": "60d", "1h": "730d"}
MINUTES = {"5m": 5, "1h": 60}
OPEN, LAST_ENTRY, FLAT = 9 * 60 + 30, 15 * 60 + 30, 15 * 60 + 55
COMBOS = [("or-mid", 2.0), ("or-mid", 1.0), ("or-low", 2.0), ("or-low", 1.0)]


class ORBError(Exception):
    pass


def _nth_sunday(year, month, n):
    d = datetime.date(year, month, 1)
    d += datetime.timedelta(days=(6 - d.weekday()) % 7)
    return d + datetime.timedelta(weeks=n - 1)


def eastern(ts):
    utc = datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).replace(tzinfo=None)
    y = utc.year
    start = datetime.datetime.combine(_nth_sunday(y, 3, 2), datetime.time(7, 0))
    end = datetime.datetime.combine(_nth_sunday(y, 11, 1), datetime.time(6, 0))
    return utc + datetime.timedelta(hours=-4 if start <= utc < end else -5)


def fetch(sym, interval):
    last = None
    for host in ("query2", "query1"):
        url = "https://%s.finance.yahoo.com/v8/finance/chart/%s?range=%s&interval=%s" % (
            host, sym.upper(), RANGE[interval], interval)
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read().decode("utf-8")
        except (urllib.error.URLError, OSError) as e:
            last = e
            time.sleep(1)
    raise ORBError("could not reach Yahoo for %s (%s)" % (sym, last))


def read_file(path):
    opener = gzip.open if path.endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8") as fh:
        return fh.read()


def sessions(text, minutes, now_ts=None):
    """Yahoo chart JSON -> {date: [bars]} of regular-session bars, full days only."""
    try:
        res = json.loads(text)["chart"]["result"][0]
        ts, q = res["timestamp"], res["indicators"]["quote"][0]
    except (KeyError, IndexError, TypeError, ValueError):
        raise ORBError("not a Yahoo chart response")
    days = {}
    for i, t in enumerate(ts):
        o, h, l, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
        if None in (o, h, l, c):
            continue
        e = eastern(t)
        m = e.hour * 60 + e.minute
        if not OPEN <= m < 16 * 60:
            continue
        end = min(m + minutes, 16 * 60)
        if now_ts is not None and t + (end - m) * 60 > now_ts:
            continue
        days.setdefault(e.date(), []).append({"start": m, "end": end, "o": o, "h": h, "l": l, "c": c})
    full = {}
    for d, bars in days.items():
        bars.sort(key=lambda b: b["start"])
        if bars[0]["start"] == OPEN and bars[-1]["end"] == 16 * 60 and \
                len(bars) >= (390 // minutes) - 1:            # skip half days and gappy data
            full[d] = bars
    return full


def floor_cent(x):
    return int(x * 100 + 1e-9) / 100.0


def one_day(bars, or_minutes, stop_rule, r_mult, slip):
    rng = [b for b in bars if b["start"] < OPEN + or_minutes]
    if not rng or rng[-1]["end"] != OPEN + or_minutes:
        return None
    hi, lo = max(b["h"] for b in rng), min(b["l"] for b in rng)
    after = [b for b in bars if b["start"] >= OPEN + or_minutes]
    for i, b in enumerate(after):
        if b["end"] > LAST_ENTRY:
            return None
        if b["c"] > hi:
            entry = round(b["c"], 2)
            stop = floor_cent((hi + lo) / 2 if stop_rule == "or-mid" else lo)
            risk = entry - stop
            if risk <= 0 or risk < 0.0005 * entry:
                return None
            target = round(entry + r_mult * risk + 1e-9, 2)
            for x in after[i + 1:]:
                if x["l"] <= stop:
                    px, how = stop, "stop"
                elif x["h"] >= target:
                    px, how = target, "target"
                elif x["end"] >= FLAT:
                    px, how = x["c"], "flat"
                else:
                    continue
                return {"entry": entry, "stop": stop, "target": target, "exit": px, "how": how,
                        "r": (px - entry - 2 * slip) / risk, "entry_end": b["end"]}
            return None
    return None


def summarize(rs):
    n = len(rs)
    if not n:
        return {"trades": 0}
    wins = [x for x in rs if x > 0]
    loss = -sum(x for x in rs if x <= 0)
    random.seed(19)
    boot = sorted(statistics.mean(random.choices(rs, k=n)) for _ in range(4000))
    return {"trades": n, "win_rate": len(wins) / n, "avg_r": statistics.mean(rs), "total_r": sum(rs),
            "profit_factor": sum(wins) / loss if loss else None,
            "avg_r_95": [boot[100], boot[3899]], "p_avg_above_0": sum(b > 0 for b in boot) / len(boot)}


def verdict(s):
    n = s.get("trades", 0)
    if n < 30:
        return "Too few trades (%d) to judge." % n
    lo, hi = s["avg_r_95"]
    if lo > 0:
        return "Positive, and the range of likely averages stays above zero."
    if hi < 0:
        return "Negative, and the range of likely averages stays below zero: the rule lost."
    return "No clear edge: the likely average spans zero (%+.2fR to %+.2fR)." % (lo, hi)


def run(symbols, interval, or_minutes, slip, files=None, now_ts=None):
    per = {}
    for sym in symbols:
        text = read_file(files[sym]) if files and sym in files else fetch(sym, interval)
        per[sym] = sessions(text, MINUTES[interval], now_ts)
    results = {}
    for stop_rule, r_mult in COMBOS:
        key = "%s %gR" % (stop_rule, r_mult)
        trades = []
        for sym, days in per.items():
            for d in sorted(days):
                t = one_day(days[d], or_minutes, stop_rule, r_mult, slip)
                if t:
                    t.update(symbol=sym, date=d.isoformat())
                    trades.append(t)
        results[key] = {"summary": summarize([t["r"] for t in trades]), "trades": trades,
                        "by_symbol": {s: summarize([t["r"] for t in trades if t["symbol"] == s]) for s in per}}
    days = sum(len(v) for v in per.values())
    span = sorted({d for v in per.values() for d in v})
    return {"interval": interval, "or_minutes": or_minutes, "slip": slip, "symbols": list(per),
            "sessions": days, "from": span[0].isoformat() if span else None,
            "to": span[-1].isoformat() if span else None, "results": results}


def render(doc):
    L = ["Opening-range breakout backtest, long only: %d-minute range on %s bars, out by 15:55, %.2f slip a share each way" % (
        doc["or_minutes"], doc["interval"], doc["slip"])]
    L.append("%s to %s, %d full sessions across %d symbols: %s" % (
        doc["from"], doc["to"], doc["sessions"], len(doc["symbols"]), " ".join(doc["symbols"])))
    L.append("")
    L.append("  rule           trades  win    avg R   total R   PF    likely avg (95%)")
    for key, res in doc["results"].items():
        s = res["summary"]
        if not s["trades"]:
            L.append("  %-13s  0" % key)
            continue
        pf = "n/a" if s["profit_factor"] is None else "%.2f" % s["profit_factor"]
        L.append("  %-13s  %5d  %3.0f%%  %+6.3f  %+8.1f  %-5s %+.2f to %+.2f" % (
            key, s["trades"], 100 * s["win_rate"], s["avg_r"], s["total_r"], pf, s["avg_r_95"][0], s["avg_r_95"][1]))
    default = doc["results"]["or-mid 2R"]
    L.append("")
    L.append("By symbol (the pack's default, or-mid stop, 2R target):")
    for sym, s in default["by_symbol"].items():
        if s["trades"]:
            L.append("  %-6s %4d trades  win %3.0f%%  avg %+.2fR  total %+.1fR" % (
                sym, s["trades"], 100 * s["win_rate"], s["avg_r"], s["total_r"]))
        else:
            L.append("  %-6s    0 trades" % sym)
    L.append("")
    L.append("Verdict (default rule): " + verdict(default["summary"]))
    L.append("Rules check on free Yahoo bars, not advice. Real fills, fees and halts can be worse.")
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Backtest the opening-range breakout. Never places orders.")
    ap.add_argument("symbols", nargs="+")
    ap.add_argument("--interval", choices=["5m", "1h"], default="5m",
                    help="5m: the pack's exact rule, last 60 days. 1h: a 60-minute range, about two years")
    ap.add_argument("--or-minutes", type=int, help="range length (default 15 on 5m, 60 on 1h)")
    ap.add_argument("--slip", type=float, default=0.01, help="dollars a share lost on entry and again on exit")
    ap.add_argument("--file", action="append", default=[], metavar="SYM=PATH", help="saved Yahoo chart JSON for a symbol")
    ap.add_argument("--now", help="ISO time (UTC) to pin the clock")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--write", nargs="?", const="trader/orb.json")
    a = ap.parse_args(argv)
    or_min = a.or_minutes or (15 if a.interval == "5m" else 60)
    if or_min % MINUTES[a.interval]:
        print("orb_backtest: --or-minutes must be a multiple of the bar length", file=sys.stderr)
        return 1
    files = dict(f.split("=", 1) for f in a.file) if a.file else None
    now_ts = time.time() if not a.now else datetime.datetime.fromisoformat(a.now).replace(
        tzinfo=datetime.timezone.utc).timestamp()
    try:
        doc = run([s.upper() for s in a.symbols], a.interval, or_min, a.slip, files, now_ts)
    except ORBError as e:
        print("orb_backtest: %s" % e, file=sys.stderr)
        return 1
    if a.write:
        os.makedirs(os.path.dirname(a.write) or ".", exist_ok=True)
        with open(a.write, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=1)
            fh.write("\n")
    print(json.dumps(doc, indent=1) if a.json else render(doc))
    return 0


if __name__ == "__main__":
    sys.exit(main())
