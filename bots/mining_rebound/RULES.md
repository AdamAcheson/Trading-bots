# Mining-sector moving-average rebound: pre-registered rules (2026-12-08)

## Hypothesis

At the account holder's request: after about 12 months of falling silver prices, silver
is now rebounding -- the metal's price is above its own 3-day, 7-day and 10-day moving
averages. The account holder chose to test this across the **whole mining universe**
(not just silver names) after being shown that most of it (copper, uranium, rare earths,
diversified mining) does not move with silver -- that broadening is a deliberate choice,
not an oversight, and the result should be read as a test of mining-sector momentum
generally, not of silver specifically.

## Universe

All 29 actively-traded tickers in `config/tickers.yaml` (`strategy` not `excluded`,
`manual_only` not true): AG, SVM, HL, EXK, VZLA, SIL, CDE, EQX, SSRM, DRD, FSM, FCX,
SCCO, RIO, BHP, UEC, MP, USAR, CRML, CMP, GFI, HMY, AUGO, PPTA, PAAS, WPM, HBM, CCJ, VALE.

## Rule

- **Entry:** for a ticker not currently held, if the current price is above its own
  3-day, 7-day AND 10-day simple moving average of daily closes (all three, computed
  from the last N *completed* sessions -- today's bar, if still forming, is never
  included in its own average), buy.
- **Exit:** for a ticker currently held, sell if the current price closes back below
  its 7-day SMA, OR if it is down 5% from the average entry price, whichever comes
  first.
- **Size:** $2,500 per position (whole shares, floored), capped by actual cash on hand
  -- never margin. On a ~$4,938 account this caps the test at about one to two
  concurrent positions.
- **Universe scan order:** alphabetical; cash is not reserved ahead of time, so on a day
  several names qualify at once, earlier-alphabetical tickers get filled first until
  cash runs out.

## Execution

- **Paper only**, through `IBKRPaperBrokerAdapter` (`src/broker/ibkr.py`) -- the same
  adapter already verified against TWS, with the same three independent paper-account
  checks. Nothing here changes those checks or adds a path to a live account.
- Run once per day with `scripts/run_ma_rebound.py` (see its docstring). It is not a
  continuous loop like `run_bot.py` -- the signal is daily, not intraday.
- **Price source:** IBKR's live/delayed quote if the account has one; otherwise the
  most recent daily close with a 2% cushion (buy limit = close x 1.02, sell limit =
  close x 0.98) stands in for "current price" everywhere above, both for the signal
  and for the order's limit price. This is a known approximation, not a real quote --
  see `docs/IBKR_SETUP.md`'s note that the Market Data API Acknowledgement has not
  been signed. If it is signed before this runs, the live quote is used instead and
  this paragraph no longer applies.

## What this is and is not

This is a forward paper test, not a backtest -- it was not run against history before
today because the hypothesis ("silver is rebounding right now") is about current
conditions, not a historical period. It carries none of the earlier backtests'
statistical weight (no pre-registered sample size, no bootstrap, no benchmark
comparison yet) and should not be read as having "passed" anything by running. A
fair read needs a stated number of trading days or trades before judging it -- suggest
revisiting after 15 trading days or 10 trades, whichever comes first, and comparing
against GDX buy-and-hold over the same window, the same discipline as every other bot
in this repository.

## Amendment 2026-12-09: trailing stop + sell-half-at-+10%, going forward only

At the account holder's request, made after seeing DRD -- opened 2026-12-08 under the
original rule above -- up since purchase. Flagged plainly at the time: changing an exit
rule because a specific open position is already in profit is exactly the kind of
after-the-fact tuning this repository's discipline exists to avoid. The account holder's
choice to apply this **going forward only** (not to DRD or any other position already
open) is what keeps this amendment honest -- it changes the rule for trades that have not
happened yet, not the one that prompted it.

- **Still unchanged:** exit on a close below the 7-day SMA.
- **Changed, new positions only (opened 2026-12-09 or later):** the fixed 5%-below-entry
  stop is replaced by a **5% trailing stop below the highest price seen since entry**.
- **Added, new positions only:** the first time a position reaches **+10% unrealized**
  (from average entry cost), **sell half the shares** (floored to a whole number; a
  1-share position is left alone, too small to halve). This happens once per position.
- **Positions already open when this shipped (2026-12-08 entries: whichever of AG, CDE,
  DRD, EQX, EXK, FSM, GFI, HL, HMY, PAAS, PPTA, SIL, SSRM, SVM, VZLA, WPM actually
  filled) keep the original fixed 5%-stop / no-partial-sale rule until they exit** --
  tracked in `logs/ma_rebound_state.json`, seeded automatically to the original rule the
  first time `scripts/run_ma_rebound.py` runs under this amendment.
- Not tested, same as the base rule -- this is a live paper test of a rule, not a
  backtested one. Read any apparent improvement from the trailing stop or partial sale
  with that in mind, especially early on: with so few positions on this account size, a
  handful of trades either way will look more decisive than they are.

## Addendum 2026-12-10: AG and DRD moved onto the new rule, after already being held

At the account holder's request, made after seeing AG and DRD both pull back from an
intraday high with no mechanism able to sell into it -- the "old" rule they were
grandfathered under (2026-12-09 amendment above) has no profit-taking logic at all, by
design, so it could not have captured that move regardless of the trailing stop added
yesterday. Flagged at the time, same as the original amendment: this is a second
hindsight-informed change to positions already open, this time explicitly requested as
such rather than applied "going forward only."

- `scripts/run_ma_rebound.py --promote AG,DRD` switches a held position's state from
  "old" to "new" (trailing stop + sell-half-at-+10%) starting from the run it's passed
  on. One-time per symbol; already a no-op if the symbol is already "new".
- **The trailing-stop peak starts at the price read on the promoting run, not any
  earlier intraday or daily high.** The daily bars this script reads only carry each
  session's close, not its high, so there is no reliable earlier peak to seed it with --
  this is a real limitation, not a rounding choice: a peak that happened before the
  promotion and was higher than today's reading is not protected by the trailing stop.
- EXK was not included in this request and stays on the original rule.

## Fix 2026-12-10: seed/update the trailing-stop peak from the prior session's high

Both AG and DRD spiked well above their closing price on 2026-12-09 -- visible as a long
upper wick on the daily chart -- while still on the "old" rule (no profit-taking at any
price, by design). By the time the addendum above promoted them to the new rule the next
day, the peak was seeded from price alone (effectively yesterday's close, itself a stale
fallback since quotes are still not signed off -- see Execution, above), missing that
spike entirely.

Fix: the trailing-stop peak, both when promoting a position and on every later run, is
now `max(today's price, the prior completed session's high)`. This would have seeded
AG/DRD's peaks much closer to their actual 2026-12-09 highs. It does not fully solve the
underlying problem -- it still only looks at the *most recent completed* session's high,
checked once a day, so a same-day spike-and-reverse within one session (or a multi-day
run where the peak was two or more sessions back) can still be missed. Catching that
fully would need either more frequent runs during the day, or widening the lookback
beyond one prior session -- neither implemented, both left for a future, separately
dated change if the account holder wants them.

## Automation 2026-12-10: scheduled every 15 minutes, market-hours-gated

At the account holder's request, `scripts/run_ma_rebound.py --place-orders` now runs
every 15 minutes via a `launchd` job on the account holder's Mac, instead of being run
by hand once a day. This is what makes the trailing-stop/partial-profit logic above
actually check intraday, not just once a day at whatever moment the account holder
happened to run the script.

Added the same day: the script now refuses to run at all -- no IBKR connection even
attempted -- outside 9:30-16:00 US/Eastern, Mon-Fri (`market_is_open()`). Without this,
the scheduled job would have placed an entry/exit order every 15 minutes around the
clock; IBKR itself queues an after-hours order to the next session's open rather than
filling it, so the script's own "didn't fill, don't leave it resting on a stale price"
logic was cancelling it right back out every single time -- harmless (no fills, no
cost) but noisy, and it meant the signal being logged overnight was always computed
against a closed, non-moving market. `--ignore-market-hours` overrides this for a
manual check. This check does not know about market holidays (e.g. Thanksgiving,
Christmas) -- a holiday will still read as "open" and attempt to run.

## Note 2026-12-17: the "old" regime has aged out of the portfolio on its own

The account holder asked whether the 2026-12-10 EXK promotion (see Addendum above)
should really be extended to every held position, not just EXK, since there was never
a deliberate reason for some positions to keep the no-profit-taking rule and others not
-- only the accident of which batch they were entered in. Agreed in principle, but a
live check (`adapter.get_positions()` plus `logs/ma_rebound_state.json`) at the time
found it already moot:

- The only two open positions, VZLA and EXK, were both already on the "new" regime.
- VZLA was entered after 2026-12-09 and so defaulted to "new" automatically, same as
  every entry since that amendment.
- The EXK position seen here is **not** the one promoted in the 2026-12-10 addendum --
  that original 226-share, $7.553-avg-cost position had already exited on its own (the
  old rule's 7-day-SMA-cross or 5% stop) and been replaced by a fresh 300-share,
  $8.315-avg-cost entry, which likewise defaulted to "new" on entry. The planned
  `--promote EXK` command was therefore never run; it would have been a no-op.
- GFI, the other old-regime holding as of 2026-12-14, had also fully exited by this
  date under its own old-rule conditions.

Net effect: every 2026-12-08-era position has by now either been explicitly promoted
(AG, DRD, 2026-12-10) or exited naturally and been superseded by a fresh entry that
defaults to "new". No old-regime position remains open, so there is nothing left to
promote -- not because of one blanket command, but because the old regime only ever
applied to a fixed, shrinking set of positions that has now fully turned over.

## Fix 2026-12-22: exits only use prices from after the purchase

Approved by the account holder. Two defects, both live since the 15-minute schedule
started:

- The trailing-stop peak included the previous session's high even when that session
  came before the purchase, so a new position could be sold on the next check. The
  peak now counts only quotes and session highs from after the buy. Positions already
  held have their peak rebuilt once from `logs/ma_rebound.jsonl`.
- The 7-day SMA exit fired on any intraday price below the average. It now uses the
  last completed daily close (on or after the day of purchase) and sells at the next
  session's first run, which carries overnight gap risk.

The 5% stops are still checked intraday. Entry is unchanged, so a position sold on
one run can still be bought back on a later run the same day. Trades made before this
date were made under the defective exits; do not count them when judging the rule.
