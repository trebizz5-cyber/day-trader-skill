#!/usr/bin/env python3
"""ICC (indication, correction, continuation) as fixed rules (trader-icc).

The strategy comes from a YouTube course that teaches it by eye. This file
pins every "you'll see it" step to a number so it can be tested:

  levels       swing highs and lows on the higher time frame (1h default),
               a pivot with --pivot bars lower on each side (3 default),
               known only once those right-side bars have closed
  indication   a higher-time-frame CLOSE beyond the latest swing high (long)
               or swing low (short). The swing on the other side is the origin.
  correction   the indication leg's own new swing high is confirmed, then
               price pulls back. Void if it breaks the origin.
  continuation a lower-time-frame (15m default) close back above its latest
               lower high, while price is back above the broken level, in
               session, with at least --min-r of room to the indication high.
  trade        stop under the correction low, target the indication high.
               Stop first if one bar touches both. Out at --max-days, or at
               --flat-by for day-trade mode.

Shorts are the mirror image. It never places or sizes an order.

    python3 icc.py backtest QQQ                      # 1h levels, 15m entries, last 60 days
    python3 icc.py backtest GC=F --ltf 1h            # 1h only, about two years
    python3 icc.py backtest QQQ --flat-by 15:55      # day-trade mode, like the rest of the pack
    python3 icc.py scan QQQ                          # where ICC stands right now
"""

import argparse
import datetime
import gzip
import json
import os
import sys
import time
import urllib.error
import urllib.request

UA = "Mozilla/5.0 (trader-icc)"
HOSTS = ("query2", "query1")
RANGE = {"15m": "60d", "1h": "730d"}
MINUTES = {"15m": 15, "1h": 60, "4h": 240}
SESSIONS = {"london": (3 * 60, 9 * 60 + 30), "ny": (9 * 60 + 30, 16 * 60)}


class ICCError(Exception):
    pass


# ---------------------------------------------------------------- time

def _nth_sunday(year, month, n):
    d = datetime.date(year, month, 1)
    d += datetime.timedelta(days=(6 - d.weekday()) % 7)
    return d + datetime.timedelta(weeks=n - 1)


def eastern_offset(utc):
    y = utc.year
    start = datetime.datetime.combine(_nth_sunday(y, 3, 2), datetime.time(7, 0))
    end = datetime.datetime.combine(_nth_sunday(y, 11, 1), datetime.time(6, 0))
    return -4 if start <= utc < end else -5


def eastern(ts):
    utc = datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).replace(tzinfo=None)
    return utc + datetime.timedelta(hours=eastern_offset(utc))


def et_str(ts):
    return eastern(ts).strftime("%Y-%m-%d %H:%M")


def parse_hhmm(text):
    h, m = text.strip().split(":")
    return int(h) * 60 + int(m)


# ---------------------------------------------------------------- data

def chart_url(sym, interval, host="query2"):
    return "https://%s.finance.yahoo.com/v8/finance/chart/%s?range=%s&interval=%s" % (
        host, sym.upper(), RANGE[interval], interval)


def fetch(sym, interval):
    last = None
    for host in HOSTS:
        req = urllib.request.Request(chart_url(sym, interval, host),
                                     headers={"User-Agent": UA, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read().decode("utf-8")
        except (urllib.error.URLError, OSError) as e:
            last = e
            time.sleep(1)
    raise ICCError("could not reach Yahoo for %s %s (%s)" % (sym, interval, last))


def read_file(path):
    opener = gzip.open if path.endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8") as fh:
        return fh.read()


def parse_bars(text, minutes, now_ts=None):
    """Yahoo chart JSON -> [{t,o,h,l,c}] with t = bar start (UTC epoch).
    Bars with a missing price, and a bar still open at now_ts, are dropped."""
    try:
        res = json.loads(text)["chart"]["result"][0]
        ts = res["timestamp"]
        q = res["indicators"]["quote"][0]
    except (KeyError, IndexError, TypeError, ValueError):
        raise ICCError("not a Yahoo chart response")
    bars = []
    for i, t in enumerate(ts):
        o, h, l, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
        if None in (o, h, l, c):
            continue
        if now_ts is not None and t + minutes * 60 > now_ts:
            continue
        bars.append({"t": int(t), "o": float(o), "h": float(h), "l": float(l), "c": float(c), "m": minutes})
    bars.sort(key=lambda b: b["t"])
    return bars


def resample_4h(bars):
    """1h bars -> 4h bars on New York clock blocks (0, 4, 8, 12, 16, 20)."""
    out, cur, key = [], None, None
    for b in bars:
        e = eastern(b["t"])
        k = (e.date(), e.hour // 4)
        if k != key:
            if cur:
                out.append(cur)
            cur, key = dict(b, m=240), k
        else:
            cur["h"] = max(cur["h"], b["h"])
            cur["l"] = min(cur["l"], b["l"])
            cur["c"] = b["c"]
    if cur:
        out.append(cur)
    return out


def mirror(bars):
    """Flip prices so a short is run as a long."""
    return [{"t": b["t"], "m": b["m"], "o": -b["o"], "h": -b["l"], "l": -b["h"], "c": -b["c"]} for b in bars]


# ---------------------------------------------------------------- swings

class Swings:
    """Pivot highs and lows, confirmed only after n bars close on the right."""

    def __init__(self, n):
        self.n, self.bars, self.highs, self.lows = n, [], [], []

    def add(self, bar):
        self.bars.append(bar)
        i = len(self.bars) - 1 - self.n
        if i < self.n:
            return
        B = self.bars
        left, right = B[i - self.n:i], B[i + 1:i + self.n + 1]
        if B[i]["h"] > max(x["h"] for x in left) and B[i]["h"] >= max(x["h"] for x in right):
            self.highs.append((B[i]["t"], B[i]["h"]))
        if B[i]["l"] < min(x["l"] for x in left) and B[i]["l"] <= min(x["l"] for x in right):
            self.lows.append((B[i]["t"], B[i]["l"]))


# ---------------------------------------------------------------- engine

def in_session(ts, sessions):
    if sessions is None:
        return True
    e = eastern(ts)
    mins = e.hour * 60 + e.minute
    if e.weekday() >= 5:
        return False
    return any(a <= mins < b for a, b in (SESSIONS[s] for s in sessions))


def run_long(htf, ltf, cfg, start_ts=None):
    """One side. Returns (trades, final state). Prices are as given (mirrored for shorts)."""
    events = [(b["t"] + b["m"] * 60, 0, b) for b in htf] + [(b["t"] + b["m"] * 60, 1, b) for b in ltf]
    events.sort(key=lambda e: (e[0], e[1]))
    hs, ls = Swings(cfg["pivot"]), Swings(cfg["ltf_pivot"])
    st = {"phase": "idle"}
    used = set()
    trades = []
    flat = cfg.get("flat_by")

    def reset():
        st.clear()
        st["phase"] = "idle"

    for close_ts, kind, bar in events:
        if kind == 0:                                     # higher time frame bar closed
            hs.add(bar)
            if st["phase"] == "idle" and hs.highs and hs.lows:
                lt, lvl = hs.highs[-1]
                if bar["c"] > lvl and lt not in used and bar["t"] > lt:
                    origin = [x for x in hs.lows if x[0] < bar["t"]]
                    if origin and origin[-1][1] < lvl:
                        used.add(lt)
                        st.update(phase="indication", level=lvl, level_t=lt, origin=origin[-1][1],
                                  brk=bar["t"], age=0)
            elif st["phase"] == "indication":
                st["age"] += 1
                if bar["l"] < st["origin"] or st["age"] > cfg["timeout"]:
                    reset()
                    continue
                new = [x for x in hs.highs if x[0] >= st["brk"]]
                if new:
                    pulled = [x["l"] for x in hs.bars if x["t"] > new[-1][0]]
                    st.update(phase="correction", high=new[-1][1], high_t=new[-1][0],
                              armed=close_ts, low=min(pulled) if pulled else None, age=0)
                    ls.bars = []
                    ls.highs, ls.lows = [], []
            elif st["phase"] == "correction":
                st["age"] += 1
                if st["age"] > cfg["timeout"]:
                    reset()
            continue

        # lower time frame bar closed
        ph = st["phase"]
        if ph == "correction" and bar["t"] >= st["armed"]:
            ls.add(bar)
            st["low"] = bar["l"] if st["low"] is None else min(st["low"], bar["l"])
            if st["low"] < st["origin"] or bar["h"] > st["high"]:
                reset()                                   # structure broken, or the leg ran on without us
                continue
            lh = [x for x in ls.highs if x[0] >= st["armed"]]
            if not lh:
                continue
            trig = lh[-1][1]
            if start_ts is not None and bar["t"] < start_ts:
                continue
            late = flat is not None and (lambda e: e.hour * 60 + e.minute >= flat)(eastern(bar["t"] + bar["m"] * 60))
            if bar["c"] > trig and bar["c"] > st["level"] and not late and in_session(bar["t"], cfg["sessions"]):
                entry, stop, target = bar["c"], st["low"] - cfg["buffer"], st["high"]
                risk = entry - stop
                if risk <= 0 or target <= entry:
                    continue
                r = (target - entry) / risk
                if r < cfg["min_r"]:
                    continue
                st.update(phase="trade", entry=entry, stop=stop, target=target, r=r,
                          entry_t=bar["t"] + bar["m"] * 60, day=eastern(bar["t"]).date())
        elif ph == "trade":
            out = None
            if bar["l"] <= st["stop"]:
                out = ("stop", st["stop"], -1.0)
            elif bar["h"] >= st["target"]:
                out = ("target", st["target"], st["r"])
            else:
                e = eastern(bar["t"] + bar["m"] * 60)
                days = (e.date() - st["day"]).days
                if flat is not None and (e.date() > st["day"] or e.hour * 60 + e.minute >= flat):
                    out = ("flat-by", bar["c"], None)
                elif days >= cfg["max_days"]:
                    out = ("max-days", bar["c"], None)
            if out:
                how, px, rr = out
                if rr is None:
                    rr = (px - st["entry"]) / (st["entry"] - st["stop"])
                rec = {k: st[k] for k in ("level", "origin", "high", "entry", "stop", "target", "r", "entry_t")}
                rec.update(exit=px, exit_t=bar["t"] + bar["m"] * 60, how=how, result_r=rr)
                trades.append(rec)
                reset()
    return trades, dict(st)


def unmirror(t):
    out = dict(t)
    for k in ("level", "origin", "high", "entry", "stop", "target", "exit", "low"):
        if out.get(k) is not None:
            out[k] = -out[k]
    return out


def backtest(htf, ltf, cfg, sides=("long", "short"), start_ts=None):
    trades, states = [], {}
    for side in sides:
        h, l = (htf, ltf) if side == "long" else (mirror(htf), mirror(ltf))
        tr, st = run_long(h, l, cfg, start_ts)
        for t in tr:
            t = t if side == "long" else unmirror(t)
            t["side"] = side
            trades.append(t)
        states[side] = st if side == "long" else unmirror(st)
    trades.sort(key=lambda t: t["entry_t"])
    return trades, states


def summary(trades):
    n = len(trades)
    if not n:
        return {"trades": 0}
    rs = [t["result_r"] for t in trades]
    wins = [r for r in rs if r > 0]
    losses = [r for r in rs if r <= 0]
    eq, peak, dd = 0.0, 0.0, 0.0
    for r in rs:
        eq += r
        peak = max(peak, eq)
        dd = min(dd, eq - peak)
    planned = sum(t["r"] for t in trades) / n
    return {
        "trades": n,
        "win_rate": len(wins) / n,
        "avg_r": sum(rs) / n,
        "total_r": sum(rs),
        "profit_factor": (sum(wins) / -sum(losses)) if losses and sum(losses) < 0 else None,
        "max_drawdown_r": dd,
        "avg_planned_r": planned,
        "breakeven_win_rate": 1 / (1 + planned),
        "by_exit": {h: sum(1 for t in trades if t["how"] == h) for h in ("target", "stop", "max-days", "flat-by")},
        "long": sum(1 for t in trades if t["side"] == "long"),
        "short": sum(1 for t in trades if t["side"] == "short"),
    }


def verdict(s):
    n = s.get("trades", 0)
    if n == 0:
        return "No setups fired. Loosen nothing to force trades; try another symbol or the 1h-only mode for more history."
    if n < 30:
        return ("Only %d trade%s: too few to tell skill from luck. Treat these numbers as a sketch, not evidence."
                % (n, "" if n == 1 else "s"))
    if s["avg_r"] > 0.15:
        return "Positive over %d trades (%.2fR each). Worth paper trading; it is still a backtest on free data." % (n, s["avg_r"])
    if s["avg_r"] > -0.05:
        return "About break-even over %d trades. No edge shown once costs and slippage are added." % n
    return "Negative over %d trades (%.2fR each). As written, these rules lost." % (n, s["avg_r"])


# ---------------------------------------------------------------- output

def render(sym, cfg, trades, s, states, window):
    L = ["ICC backtest: %s, levels %s, entries %s, %s" % (
        sym, cfg["htf"], cfg["ltf"], "day-trade mode (flat by %s)" % cfg["flat_by_text"]
        if cfg.get("flat_by") is not None else "hold up to %d days" % cfg["max_days"])]
    L.append("window %s to %s New York time, sessions: %s" % (
        window[0], window[1], "all hours" if cfg["sessions"] is None else ", ".join(cfg["sessions"])))
    L.append("")
    if not s.get("trades"):
        L.append("No trades.")
    else:
        L.append("trades %d (long %d, short %d)   win rate %.0f%%   avg %.2fR   total %.1fR" % (
            s["trades"], s["long"], s["short"], 100 * s["win_rate"], s["avg_r"], s["total_r"]))
        pf = "n/a" if s["profit_factor"] is None else "%.2f" % s["profit_factor"]
        L.append("profit factor %s (above 1.0 makes money)   worst run %.1fR" % (pf, s["max_drawdown_r"]))
        L.append("avg target %.2fR, so break-even needs %.0f%% wins   exits: %s" % (
            s["avg_planned_r"], 100 * s["breakeven_win_rate"],
            ", ".join("%s %d" % (k, v) for k, v in s["by_exit"].items() if v)))
        L.append("")
        L.append("  side   entry (NY)         entry      stop     target   result")
        for t in trades[-15:]:
            L.append("  %-5s  %s  %9.2f %9.2f %9.2f   %+.2fR %s" % (
                t["side"], et_str(t["entry_t"]), t["entry"], t["stop"], t["target"], t["result_r"], t["how"]))
        if len(trades) > 15:
            L.append("  (last 15 of %d; --json for all)" % len(trades))
    L.append("")
    L.append("Verdict: " + verdict(s))
    L.append("")
    L.append(render_state(states))
    L.append("Rules check, not advice. Backtests on free Yahoo bars ignore spread, slippage and fees.")
    return "\n".join(L)


def render_state(states):
    L = ["Right now:"]
    for side, st in states.items():
        ph = st.get("phase", "idle")
        word = "above" if side == "long" else "below"
        if ph == "idle":
            L.append("  %s: waiting for an indication (a 1h close %s the latest swing %s)" % (
                side, word, "high" if side == "long" else "low"))
        elif ph == "indication":
            L.append("  %s: INDICATION through %.2f, waiting for the leg's new swing; void past %.2f" % (
                side, st["level"], st["origin"]))
        elif ph == "correction":
            L.append("  %s: CORRECTION. Level %.2f, target %.2f, void past %.2f. Entry when the lower time frame "
                     "breaks its last %s %s the level" % (side, st["level"], st["high"], st["origin"],
                                                       "lower high" if side == "long" else "higher low", word))
        elif ph == "trade":
            L.append("  %s: IN A TRADE (as the rules see it) from %.2f, stop %.2f, target %.2f" % (
                side, st["entry"], st["stop"], st["target"]))
    return "\n".join(L)


# ---------------------------------------------------------------- cli

def load(a):
    now_ts = time.time() if not a.now else datetime.datetime.fromisoformat(a.now).replace(
        tzinfo=datetime.timezone.utc).timestamp()
    hourly = parse_bars(read_file(a.htf_file) if a.htf_file else fetch(a.symbol, "1h"), 60, now_ts)
    htf = resample_4h(hourly) if a.htf == "4h" else hourly
    if a.ltf == "1h":
        ltf = hourly
    elif a.ltf_file:
        ltf = parse_bars(read_file(a.ltf_file), 15)
    else:
        ltf = parse_bars(fetch(a.symbol, "15m"), 15, now_ts)
    if not htf or not ltf:
        raise ICCError("no bars for %s" % a.symbol)
    return htf, ltf


def config(a):
    sessions = None if a.session == "all" else [s.strip() for s in a.session.split(",")]
    for s in sessions or []:
        if s not in SESSIONS:
            raise ICCError("unknown session %r (use ny, london or all)" % s)
    return {"htf": a.htf, "ltf": a.ltf, "pivot": a.pivot, "ltf_pivot": a.ltf_pivot, "min_r": a.min_r,
            "max_days": a.max_days, "buffer": a.buffer, "sessions": sessions, "timeout": a.timeout,
            "flat_by": parse_hhmm(a.flat_by) if a.flat_by else None, "flat_by_text": a.flat_by}


def cmd(a):
    cfg = config(a)
    htf, ltf = load(a)
    sides = ("long", "short") if a.side == "both" else (a.side,)
    trades, states = backtest(htf, ltf, cfg, sides, start_ts=ltf[0]["t"])
    s = summary(trades)
    window = (et_str(ltf[0]["t"]), et_str(ltf[-1]["t"]))
    doc = {"symbol": a.symbol.upper(), "config": cfg, "window": window, "summary": s,
           "verdict": verdict(s), "trades": trades, "state": states}
    if a.write:
        os.makedirs(os.path.dirname(a.write) or ".", exist_ok=True)
        with open(a.write, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=2, default=str)
            fh.write("\n")
    if a.json:
        print(json.dumps(doc, indent=2, default=str))
    elif a.cmd == "scan":
        print("%s ICC, levels %s, entries %s\n%s" % (a.symbol.upper(), cfg["htf"], cfg["ltf"], render_state(states)))
    else:
        print(render(a.symbol.upper(), cfg, trades, s, states, window))


def main(argv=None):
    ap = argparse.ArgumentParser(description="ICC rules: backtest and live state (trader-icc). Never places orders.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("backtest", "scan"):
        p = sub.add_parser(name)
        p.add_argument("symbol", help="Yahoo symbol: QQQ, SPY, GLD, GC=F, NQ=F, BTC-USD ...")
        p.add_argument("--htf", choices=["1h", "4h"], default="1h", help="time frame for levels")
        p.add_argument("--ltf", choices=["15m", "1h"], default="15m",
                       help="time frame for entries (15m: 60 days of data; 1h: about two years)")
        p.add_argument("--side", choices=["both", "long", "short"], default="both")
        p.add_argument("--pivot", type=int, default=3, help="bars on each side of a higher-time-frame swing")
        p.add_argument("--ltf-pivot", type=int, default=2, help="bars on each side of an entry-time-frame swing")
        p.add_argument("--min-r", type=float, default=1.0, help="skip entries with less room than this to the target")
        p.add_argument("--max-days", type=int, default=5, help="close a trade still open after this many days")
        p.add_argument("--flat-by", help="HH:MM New York: day-trade mode, out by this time the same day")
        p.add_argument("--session", default="ny,london", help="entry sessions: ny, london, both (default) or all")
        p.add_argument("--buffer", type=float, default=0.0, help="extra distance past the correction low for the stop")
        p.add_argument("--timeout", type=int, default=60, help="higher-time-frame bars before a stalled setup is dropped")
        p.add_argument("--htf-file", help="saved Yahoo 1h chart JSON (.json or .json.gz) instead of fetching")
        p.add_argument("--ltf-file", help="saved Yahoo 15m chart JSON instead of fetching")
        p.add_argument("--now", help="ISO time (UTC) to pin the clock")
        p.add_argument("--json", action="store_true")
        p.add_argument("--write", nargs="?", const="trader/icc.json", help="save results (default trader/icc.json)")
    a = ap.parse_args(argv)
    try:
        cmd(a)
    except ICCError as e:
        print("trader-icc: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
