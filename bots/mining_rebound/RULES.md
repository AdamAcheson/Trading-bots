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
