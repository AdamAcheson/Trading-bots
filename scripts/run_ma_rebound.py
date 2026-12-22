#!/usr/bin/env python3
"""Mining-sector moving-average rebound: one daily pass. See
bots/mining_rebound/RULES.md for the pre-registered rule this implements.

Entry: current price above the 3-day, 7-day AND 10-day SMA of completed daily
closes. Size: $2,500/position, cash-capped, never margin.

Exit rule depends on when a position was opened (2026-12-09 amendment, going
forward only -- see RULES.md):
  - Opened before 2026-12-09 ("old" regime): sell on a close below the 7-day SMA,
    or down 5% from average entry cost. Tracked in logs/ma_rebound_state.json,
    seeded automatically the first run after this amendment for any position
    already open.
  - Opened 2026-12-09 or later ("new" regime): sell on a close below the 7-day
    SMA, or a 5% trailing stop below the highest price since entry (not a fixed
    stop from entry cost); separately, the first time the position reaches +10%
    unrealized, half the shares are sold (once).

Run this ONCE per trading day (it is not a continuous loop, unlike run_bot.py).
TWS must be open, logged into Paper Trading, "Read-Only API" UNTICKED (this
script places orders; scripts/ibkr_check.py is the read-only connectivity test).

Run on a schedule (e.g. every 15 minutes via launchd/cron)? By default this
skips entirely -- no IBKR connection attempted -- when the market is closed
(outside 9:30-16:00 US/Eastern, Mon-Fri; does not know about market holidays).
Pass --ignore-market-hours to force a run anyway, e.g. for a manual dry-run
check after hours.

Usage:
    python3 scripts/run_ma_rebound.py                 # dry run: prints signals, places no orders
    python3 scripts/run_ma_rebound.py --place-orders   # actually trades the paper account
    python3 scripts/run_ma_rebound.py --place-orders --symbols AG,HL,SVM   # a subset
    python3 scripts/run_ma_rebound.py --place-orders --promote AG,DRD      # one-time: move
                                                        # already-held positions onto the new rule
    python3 scripts/run_ma_rebound.py --ignore-market-hours   # dry run even after hours

Logs one JSON line per symbol per run to logs/ma_rebound.jsonl.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from datetime import datetime, time as dt_time, timezone
from typing import Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from config_loader import load_config  # noqa: E402
from broker.base import OrderSide  # noqa: E402
from broker.ibkr import IBKRPaperBrokerAdapter  # noqa: E402

LOG_PATH = os.path.join(ROOT, "logs", "ma_rebound.jsonl")
STATE_PATH = os.path.join(ROOT, "logs", "ma_rebound_state.json")
MA_PERIODS = (3, 7, 10)
EXIT_MA = 7
STOP_PCT = 0.05          # "old" regime: fixed stop below entry cost
TRAIL_STOP_PCT = 0.05    # "new" regime: trailing stop below the peak price since entry
PARTIAL_PROFIT_PCT = 0.10  # "new" regime: sell half the position the first time this is reached
POSITION_DOLLARS = 2500.0
PRICE_CUSHION_PCT = 0.02  # used only when no live/delayed quote is available

MARKET_TZ = ZoneInfo("America/New_York")
MARKET_OPEN = dt_time(9, 30)
MARKET_CLOSE = dt_time(16, 0)


def market_is_open(now: Optional[datetime] = None) -> bool:
    """Regular NYSE/NASDAQ session: 9:30-16:00 US/Eastern, Mon-Fri. Does NOT
    account for market holidays (e.g. Thanksgiving, Christmas) -- added
    2026-12-10 only to stop the scheduled job from burning through
    place-order/cancel cycles overnight and on weekends; a holiday will still
    show as "open" by this check alone."""
    now = (now or datetime.now(timezone.utc)).astimezone(MARKET_TZ)
    return now.weekday() < 5 and MARKET_OPEN <= now.time() < MARKET_CLOSE


# --- pure signal logic (unit-tested in tests/test_ma_rebound.py, no IBKR needed) ----

def moving_averages(closes: Sequence[float]) -> Dict[int, float]:
    """closes: completed daily closes, oldest first. Returns whichever of
    MA_PERIODS there is enough history for."""
    out = {}
    for n in MA_PERIODS:
        if len(closes) >= n:
            out[n] = sum(closes[-n:]) / n
    return out


def entry_signal(current_price: float, closes: Sequence[float]) -> Dict:
    mas = moving_averages(closes)
    ready = all(n in mas for n in MA_PERIODS)
    signal = ready and all(current_price > mas[n] for n in MA_PERIODS)
    return {"signal": bool(signal), "ready": ready, "moving_averages": mas}


def exit_signal(current_price: float, closes: Sequence[float], avg_cost: float,
                 regime: str = "old", peak_price: Optional[float] = None,
                 recent_high: Optional[float] = None,
                 close_since_entry: bool = True) -> Dict:
    """regime "old": the original fixed 5% stop below entry cost (positions opened
    before the 2026-12-09 amendment keep this rule until they exit -- see
    bots/mining_rebound/RULES.md). regime "new": a 5% trailing stop below the
    highest price seen since entry, instead of the fixed stop. Either regime still
    exits on a close below the 7-day SMA.

    The 7-day exit (2026-12-22 fix) looks only at the last COMPLETED session's
    close, never at today's intraday price, and only once that close happened on
    or after the day of purchase (close_since_entry). The stops stay intraday.

    recent_high: the prior completed session's intraday high. Pass it only if that
    session came after the day of purchase (2026-12-22 fix), otherwise a price
    from before you owned the shares can trip the trailing stop at once."""
    mas = moving_averages(closes)
    below_ma7 = bool(close_since_entry and EXIT_MA in mas and closes[-1] < mas[EXIT_MA])
    if regime == "new":
        updated_peak = max(peak_price or current_price, current_price, recent_high or current_price)
        stopped = current_price <= updated_peak * (1 - TRAIL_STOP_PCT)
        return {"signal": bool(stopped or below_ma7), "stopped": stopped,
                "below_ma7": below_ma7, "moving_averages": mas, "peak_price": updated_peak}
    stopped = avg_cost > 0 and current_price <= avg_cost * (1 - STOP_PCT)
    return {"signal": bool(stopped or below_ma7), "stopped": stopped,
            "below_ma7": below_ma7, "moving_averages": mas, "peak_price": None}


def partial_profit_signal(current_price: float, avg_cost: float) -> bool:
    """regime "new" only: has the position reached +10% unrealized, the trigger to
    sell half (once)?"""
    return avg_cost > 0 and current_price >= avg_cost * (1 + PARTIAL_PROFIT_PCT)


def promote_to_new(current_price: float, recent_high: Optional[float] = None) -> Dict:
    """A one-time, explicit switch of an "old"-regime position onto the 2026-12-09
    rule (--promote), e.g. bots/mining_rebound/RULES.md addendum 2026-12-10 (AG,
    DRD moved onto the new rule after already being held). The trailing-stop peak
    starts at max(today's price, the prior completed session's high) -- see
    exit_signal's docstring for why recent_high matters; even with it, this is
    still not a full intraday peak, only the most recent session's."""
    return {"regime": "new", "peak_price": max(current_price, recent_high or current_price),
            "half_sold": False}


# --- IBKR plumbing -----------------------------------------------------------------

def daily_bars(ib, contract, days_back: int = 15) -> List[Dict]:
    """Completed sessions only, oldest first, each as {"date", "close", "high"}.
    Excludes today's bar if the market is open and today's session is still
    forming (IBKR's useRTH daily bar for an in-progress session updates live; we
    only want settled sessions)."""
    bars = ib.reqHistoricalData(contract, endDateTime="", durationStr=f"{days_back} D",
                                 barSizeSetting="1 day", whatToShow="TRADES", useRTH=True,
                                 formatDate=1, keepUpToDate=False)
    if not bars:
        return []
    today = datetime.now(timezone.utc).date()
    out = []
    for b in bars:
        d = b.date if hasattr(b.date, "year") else datetime.fromisoformat(str(b.date)).date()
        if d >= today:
            continue  # still forming; not a completed session
        out.append({"date": d.isoformat(), "close": float(b.close), "high": float(b.high)})
    return out


def _valid_price(v) -> Optional[float]:
    """IBKR uses -1 (and sometimes NaN) as a "field not available" sentinel for
    an unsubscribed/delayed tick, not a real price. A stock price is never <= 0,
    so anything that isn't a positive, non-NaN number is treated as missing.
    Found 2026-12-10: AUGO/CMP/FSM/RIO all came back with ticker.last == -1.0,
    which the old check (`if ticker.last and ticker.last == ticker.last`) let
    through as a real price because -1.0 is truthy and not NaN."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and f > 0 else None  # f == f excludes NaN


def current_price(ib, contract, fallback_close: Optional[float]) -> Dict:
    """Live or delayed quote if available; otherwise fallback_close (the last
    completed daily close) with a note that this is an approximation."""
    for mdt, label in ((1, "live"), (3, "delayed")):
        ib.reqMarketDataType(mdt)
        ticker = ib.reqMktData(contract, "", False, False)
        ib.sleep(4)
        last = _valid_price(ticker.last)
        bid = _valid_price(ticker.bid)
        ask = _valid_price(ticker.ask)
        ib.cancelMktData(contract)
        if last or (bid and ask):
            price = float(last or (bid + ask) / 2)
            return {"price": price, "source": label, "bid": bid, "ask": ask}
    if fallback_close is None:
        return {"price": None, "source": "unavailable", "bid": None, "ask": None}
    return {"price": fallback_close, "source": "last_close_approx", "bid": None, "ask": None}


def marketable_limit(price_info: Dict, fallback_close: float, side: OrderSide) -> float:
    """A limit price meant to fill now. Prefers the real bid/ask; falls back to the
    last close with a cushion when no quote is available (see RULES.md)."""
    if price_info["bid"] and price_info["ask"]:
        return price_info["ask"] * 1.001 if side == OrderSide.BUY else price_info["bid"] * 0.999
    base = price_info["price"] or fallback_close
    return base * (1 + PRICE_CUSHION_PCT) if side == OrderSide.BUY else base * (1 - PRICE_CUSHION_PCT)


def market_date(when: Optional[datetime] = None) -> str:
    return (when or datetime.now(timezone.utc)).astimezone(MARKET_TZ).date().isoformat()


def entry_from_log(symbol: str, avg_cost: float, price: float) -> Tuple[str, float]:
    """(entry_date, peak since entry) for a position whose state predates
    entry_date, rebuilt from the run log: the last filled buy, then every real
    quote seen after it. With no buy on record, start over from today."""
    bought_on, peak = None, avg_cost
    if os.path.exists(LOG_PATH):
        with open(LOG_PATH) as f:
            for line in f:
                rec = json.loads(line)
                if rec.get("symbol") != symbol:
                    continue
                if rec.get("decision") == "ENTER" and (rec.get("order") or {}).get("filled_quantity"):
                    bought_on = market_date(datetime.fromisoformat(rec["run_at"]))
                    peak = avg_cost
                elif bought_on and rec.get("price_source") in ("live", "delayed"):
                    peak = max(peak, rec["price"])
    if bought_on is None:
        return market_date(), max(avg_cost, price)
    return bought_on, max(peak, price)


def log(entry: Dict) -> None:
    os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
    with open(LOG_PATH, "a") as f:
        f.write(json.dumps(entry) + "\n")


def load_state() -> Dict[str, Dict]:
    """Per-symbol state that survives between runs: which exit regime a held
    position is under ("old" fixed-stop, grandfathered, or "new" trailing-stop +
    partial-profit), its trailing peak price, and whether the +10% partial sale
    has already happened. Not needed for symbols with no open position."""
    if not os.path.exists(STATE_PATH):
        return {}
    with open(STATE_PATH) as f:
        return json.load(f)


def save_state(state: Dict[str, Dict]) -> None:
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    with open(STATE_PATH, "w") as f:
        json.dump(state, f, indent=2, sort_keys=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--place-orders", action="store_true",
                    help="Actually submit orders. Without this flag, only prints signals.")
    ap.add_argument("--symbols", default=None, help="Comma-separated subset; default is the full mining universe.")
    ap.add_argument("--promote", default=None,
                    help="Comma-separated symbols currently held under the 'old' rule to switch onto the "
                         "2026-12-09 rule (trailing stop + sell-half at +10 percent), starting now. "
                         "One-time, explicit, applies even on a dry run (it's a bookkeeping change, not "
                         "a trade). See RULES.md.")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=7497, help="7497 TWS paper (default), 4002 IB Gateway paper")
    ap.add_argument("--client-id", type=int, default=31, help="Any id not already used by another program connected to TWS.")
    ap.add_argument("--ignore-market-hours", action="store_true",
                    help="Run even when the market is closed (for a manual check). "
                         "The scheduled launchd job does not set this.")
    args = ap.parse_args(argv)

    if not args.ignore_market_hours and not market_is_open():
        now_et = datetime.now(MARKET_TZ)
        print(f"Market closed ({now_et.strftime('%Y-%m-%d %H:%M %Z')}) -- skipping this run. "
              f"Regular hours are 9:30-16:00 US/Eastern, Mon-Fri (holidays not accounted for). "
              f"Pass --ignore-market-hours to run anyway.")
        return 0

    promote = {s.strip().upper() for s in (args.promote or "").split(",") if s.strip()}

    cfg = load_config()
    if args.symbols:
        universe = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    else:
        universe = sorted(t for t, tc in cfg.tickers.items() if not tc.is_excluded and not tc.manual_only)

    broker_cfg = {"ibkr": {"host": args.host, "port": args.port, "client_id": args.client_id}}
    adapter = IBKRPaperBrokerAdapter(broker_cfg)
    ib = adapter.ib
    print(f"Connected to {args.host}:{args.port}, account {adapter.account}, "
          f"{'PLACING ORDERS' if args.place_orders else 'DRY RUN (no orders)'}\n")

    account = adapter.get_account()
    cash = account.cash
    positions = adapter.get_positions()
    print(f"Cash: ${cash:,.2f}  Positions: {list(positions) or 'none'}\n")

    # Positions already open the first time this runs after the 2026-12-09 amendment
    # (trailing stop + sell-half-at-+10%) have no state entry yet. Grandfather them
    # into the "old" regime they were actually entered under -- going forward only,
    # per the account holder's instruction; only a position opened from here on gets
    # "new". See bots/mining_rebound/RULES.md, amendment 2026-12-09.
    state = load_state()
    for sym in positions:
        if sym not in state:
            state[sym] = {"regime": "old", "peak_price": None, "half_sold": False}

    run_at = datetime.now(timezone.utc).isoformat()
    for symbol in universe:
        try:
            contract = adapter._contract(symbol)  # reuses the adapter's qualified-contract cache
        except Exception as exc:  # noqa: BLE001 -- IBKR didn't recognise the symbol
            print(f"{symbol}: SKIP  could not qualify contract: {exc}")
            continue

        bars = daily_bars(ib, contract)
        closes = [b["close"] for b in bars]
        fallback_close = closes[-1] if closes else None
        price_info = current_price(ib, contract, fallback_close)
        price = price_info["price"]
        entry = {"symbol": symbol, "run_at": run_at, "price": price, "price_source": price_info["source"]}

        if price is None or len(closes) < max(MA_PERIODS):
            print(f"{symbol}: SKIP  no usable price/history (price={price}, {len(closes)} closes)")
            entry["decision"] = "SKIP_NO_DATA"
            log(entry)
            continue

        held = positions.get(symbol)
        if held and held.quantity > 0:
            st = state.setdefault(symbol, {"regime": "old", "peak_price": None, "half_sold": False})
            if symbol in promote and st.get("regime") != "new":
                st.update(promote_to_new(price))
                state[symbol] = st
                print(f"{symbol}: PROMOTED to the new rule (trailing stop + sell-half-at-+10%), "
                      f"peak seeded at {st['peak_price']:.2f}")
            regime = st.get("regime", "old")
            if regime == "new" and not st.get("entry_date"):
                st["entry_date"], st["peak_price"] = entry_from_log(symbol, held.avg_price, price)
            entry_date = st.get("entry_date")
            last = bars[-1]
            recent_high = last["high"] if entry_date and last["date"] > entry_date else None
            ex = exit_signal(price, closes, held.avg_price, regime=regime,
                              peak_price=st.get("peak_price"), recent_high=recent_high,
                              close_since_entry=not entry_date or last["date"] >= entry_date)
            entry.update(decision="EXIT" if ex["signal"] else "HOLD", regime=regime, **ex)
            if ex["signal"]:
                reason = ("trailing stop" if (ex["stopped"] and regime == "new")
                          else "stop" if ex["stopped"] else "below 7-day SMA")
                print(f"{symbol}: EXIT  ({reason}, {regime} rule) price {price:.2f}, last close "
                      f"{closes[-1]:.2f} vs 7-day SMA {ex['moving_averages'].get(7, float('nan')):.2f}, "
                      f"avg cost {held.avg_price:.2f}")
                if args.place_orders:
                    limit = marketable_limit(price_info, fallback_close, OrderSide.SELL)
                    order = adapter.submit_limit_order(symbol, OrderSide.SELL, held.quantity, limit)
                    entry["order"] = order.__dict__
                    print(f"        order {order.status.value}: {order.filled_quantity}/{held.quantity} "
                          f"@ {order.avg_fill_price}")
                    if order.filled_quantity:
                        state.pop(symbol, None)
                log(entry)
                continue

            if regime == "new":
                st["peak_price"] = ex["peak_price"]
            if regime == "new" and not st.get("half_sold") and partial_profit_signal(price, held.avg_price):
                half_qty = held.quantity // 2
                entry["decision"] = "PARTIAL_EXIT"
                if half_qty >= 1:
                    print(f"{symbol}: PARTIAL EXIT (+10%, new rule) price {price:.2f} vs avg cost "
                          f"{held.avg_price:.2f} -- selling {half_qty}/{held.quantity} shares")
                    if args.place_orders:
                        limit = marketable_limit(price_info, fallback_close, OrderSide.SELL)
                        order = adapter.submit_limit_order(symbol, OrderSide.SELL, half_qty, limit)
                        entry["order"] = order.__dict__
                        print(f"        order {order.status.value}: {order.filled_quantity}/{half_qty} "
                              f"@ {order.avg_fill_price}")
                        if order.filled_quantity:
                            st["half_sold"] = True
                else:
                    print(f"{symbol}: +10% reached ({regime} rule) but {held.quantity} share(s) is too few "
                          f"to halve -- holding")
            else:
                print(f"{symbol}: HOLD ({regime} rule) price {price:.2f}, 7-day SMA "
                      f"{ex['moving_averages'].get(7, float('nan')):.2f}, avg cost {held.avg_price:.2f}"
                      + (f", peak {st['peak_price']:.2f}" if regime == "new" and st.get("peak_price") else ""))
            log(entry)
            continue

        en = entry_signal(price, closes)
        entry.update(decision="ENTER" if en["signal"] else "NO_SIGNAL", **en)
        mas = en["moving_averages"]
        ma_str = ", ".join(f"{n}d {mas.get(n, float('nan')):.2f}" for n in MA_PERIODS)
        if en["signal"]:
            qty = math.floor(min(POSITION_DOLLARS, cash) / price)
            if qty <= 0:
                print(f"{symbol}: ENTER signal but cash ${cash:,.2f} cannot buy 1 share @ {price:.2f} -- skipped")
                entry["decision"] = "SKIP_NO_CASH"
            else:
                print(f"{symbol}: ENTER  price {price:.2f} > {ma_str} -- {qty} shares (~${qty * price:,.2f})")
                if args.place_orders:
                    limit = marketable_limit(price_info, fallback_close, OrderSide.BUY)
                    order = adapter.submit_limit_order(symbol, OrderSide.BUY, qty, limit)
                    entry["order"] = order.__dict__
                    print(f"        order {order.status.value}: {order.filled_quantity}/{qty} "
                          f"@ {order.avg_fill_price}")
                    if order.filled_quantity:
                        cash -= order.filled_quantity * (order.avg_fill_price or limit)
                        # New position opened under the 2026-12-09 amendment: trailing
                        # stop + sell-half-at-+10%, not the old fixed stop.
                        state[symbol] = promote_to_new(order.avg_fill_price or limit)
                        state[symbol]["entry_date"] = market_date()
        else:
            print(f"{symbol}: no signal  price {price:.2f} vs {ma_str}")
        log(entry)

    adapter.disconnect()
    save_state(state)
    print("\nDone. Full log: logs/ma_rebound.jsonl  State: logs/ma_rebound_state.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
