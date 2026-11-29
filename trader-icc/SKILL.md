---
name: trader-icc
description: >-
  ICC Strategy. Indication, correction, continuation: a swing-structure
  method from a YouTube course, turned into fixed rules that can be tested.
  Marks swing highs and lows on the 1h (or 4h), waits for a close through
  one (the indication), lets price pull back (the correction), and enters
  when the 15m breaks its own counter-structure back in the trend's
  direction (the continuation), stop under the pullback, target the
  indication's high. Backtests the rules on any Yahoo symbol and says where
  ICC stands right now. Never places or sizes an order. Use when the user
  says "ICC", "indication correction continuation", "run the ICC
  backtest", "where is ICC on QQQ", "is there an ICC setup", "test the
  YouTube strategy", or "mark up my levels".
argument-hint: "[backtest|scan] SYMBOL"
---

# trader-icc

ICC comes from a free YouTube course (12 videos, transcripts reviewed
2026-11-29). The teacher trades it by eye on gold, NASDAQ futures and
Bitcoin. This skill pins each step to a number so the method can be
backtested instead of taken on faith. **The backtest is the point.** Run
it before trusting the method with money, paper or live.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/icc.py" backtest QQQ                 # 1h levels, 15m entries, last 60 days
python3 "${CLAUDE_SKILL_DIR}/icc.py" backtest GC=F --ltf 1h       # 1h only: about two years, more trades
python3 "${CLAUDE_SKILL_DIR}/icc.py" backtest QQQ --flat-by 15:55 # day-trade mode, matches the rest of the pack
python3 "${CLAUDE_SKILL_DIR}/icc.py" backtest NQ=F --htf 4h       # 4h levels
python3 "${CLAUDE_SKILL_DIR}/icc.py" scan QQQ                     # where ICC stands right now, both sides
```

Other flags: `--side long|short|both`, `--pivot N` (bars each side of a
level swing, default 3), `--ltf-pivot N` (default 2), `--min-r R` (default
1.0), `--max-days N` (default 5), `--session ny,london|ny|london|all`,
`--buffer X` (extra stop distance), `--json`, `--write [path]` (default
`trader/icc.json`), `--htf-file` / `--ltf-file` (saved Yahoo chart JSON),
`--now` (pin the clock, ISO UTC).

Symbols are Yahoo's: `QQQ`, `SPY`, `GLD` for stocks and ETFs; `NQ=F`
(NASDAQ futures), `GC=F` (gold futures), `BTC-USD` for what the teacher
actually trades. Futures and crypto trade nearly 24 hours, so `--session`
matters there. Stocks only have regular-hours bars.

## The method, as taught

1. **Structure first.** Uptrend = higher highs and higher lows; downtrend =
   lower highs and lower lows. Sideways price that breaks both is
   consolidation: don't trade it.
2. **Levels come from the higher time frame only** (1h, 4h, daily). Never
   mark levels on the 15m or 5m. Below a swing high, sellers are in
   control; above a swing low, buyers are.
3. **Indication.** Price breaks a swing high or low and makes a new high or
   low. That shows the direction, the entry zone (just past the broken
   level) and the target (the new extreme). Don't trade the breakout itself.
4. **Correction.** After a new high or low, price pulls back to shake out
   late breakout traders ("liquidity"). Watch it on the 15m. It does not
   have to return all the way to the level.
5. **Continuation (the entry).** On the 15m or 5m, the pullback's own
   structure flips back: price breaks the last lower high (for a long) while
   back on the right side of the higher-time-frame level. "Wait for the
   second time around." Stop under the correction's low (the higher low);
   target the indication's high, and hold for more if the trend keeps going.
6. **All time frames should agree.** Trade in session (London, New York
   9:30), not overnight. Trade instruments that move. Few trades: the teacher
   says six or seven a month, often held for days.

## How the rules pin it down

These are judgment calls the videos leave to the eye. Each one is a flag
you can change, and the backtest shows how much it matters.

| step | rule in `icc.py` |
| --- | --- |
| swing | pivot high: higher than `--pivot` bars on each side; known only after the right-side bars close (no peeking) |
| indication | a higher-time-frame **close** past the latest swing; the latest opposite swing is the origin |
| correction | starts once the indication leg's own swing extreme is confirmed. Void if price breaks the origin, or runs past the extreme before an entry |
| continuation | an entry-time-frame close past its latest counter-swing (formed during the correction), on the right side of the broken level, in session, with at least `--min-r` to the target |
| exit | stop = correction extreme (plus `--buffer`), target = indication extreme. A bar touching both counts as the stop. Out at `--max-days`, or `--flat-by` |

Not modeled: the teacher's scaling in and out, partial profits, holding
past the first target, news avoidance, and "whichever time frame looks
cleaner". Fills are at bar closes with no spread or slippage, so real
results are worse.

## Steps

1. `backtest SYMBOL --ltf 1h` first: two years of hourly data gives enough
   trades to judge. Then `backtest SYMBOL` (15m entries) for the last 60
   days. Under 30 trades, say plainly that it proves nothing.
2. Report win rate, average R, profit factor, worst drawdown and the
   verdict as printed. Compare the win rate to the break-even rate it shows.
   Do not round a loss up into "promising".
3. If the user wants to tune flags, change one at a time, and warn that
   picking the best of many runs overfits: it will look better than it trades.
4. `scan SYMBOL` for the live picture. If a side is in CORRECTION, that is
   the level, target and void line to watch; the entry has not fired.
5. Paper only, through the pack's own gates: trader-risk, then
   trader-broker with the user's explicit yes. ICC's default holds for up
   to 5 days, while trader-broker and trader-risk assume day trades closed
   by the flat-by time. Use `--flat-by 15:55` to test it as a day trade, or
   tell the user that holding overnight is outside what the pack protects.

## What the videos claim that this skill does not take on faith

- **The income claims are unverified** ($14M lifetime, $1.1M in three weeks,
  $100K days) and inconsistent: one video says a 70% daily win rate, another
  "over 90%". Screens of a P&L app are not audited results.
- **One stat is explained wrong.** The video says a profit factor "over two
  is profitable" and "two is break even". Above 1.0 is profitable; 1.0 is
  break-even. The report here uses the correct definition.
- **"Liquidity grabs" and "the market wants you to lose"** are stories told
  after the fact. They can't be tested; the price rules can.
- **Calls like "BTC to 50K"** are opinions, not part of the method.
- **Worth keeping:** practice on demo first, build capital before trading,
  don't trade with your last $50, avoid dead markets, take fewer trades.

## Safety

- Education and tooling, not financial advice. A backtest is a rules check
  on free Yahoo data, not a forecast.
- It never places, sizes or approves an order. Orders go only through
  trader-risk and trader-broker, with the user's explicit yes, paper by default.
- Futures, leverage and crypto can lose more, and faster, than the
  stock day trades the rest of this pack is built for.
