#!/usr/bin/env python3
"""Mining-sector moving-average rebound: one daily pass. See
bots/mining_rebound/RULES.md for the pre-registered rule this implements.

Entry: current price above the 3-day, 7-day AND 10-day SMA of completed daily
closes. Exit: current price below the 7-day SMA, or down 5% from average cost.
Size: $2,500/position, cash-capped, never margin.

Run this ONCE per trading day (it is not a continuous loop, unlike run_bot.py).
TWS must be open, logged into Paper Trading, "Read-Only API" UNTICKED (this
script places orders; scripts/ibkr_check.py is the read-only connectivity test).

Usage:
    python3 scripts/run_ma_rebound.py                 # dry run: prints signals, places no orders
    python3 scripts/run_ma_rebound.py --place-orders   # actually trades the paper account
    python3 scripts/run_ma_rebound.py --place-orders --symbols AG,HL,SVM   # a subset

Logs one JSON line per symbol per run to logs/ma_rebound.jsonl.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from datetime import datetime, timezone
from typing import Dict, List, Optional, Sequence

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from config_loader import load_config  # noqa: E402
from broker.base import OrderSide  # noqa: E402
from broker.ibkr import IBKRPaperBrokerAdapter  # noqa: E402

LOG_PATH = os.path.join(ROOT, "logs", "ma_rebound.jsonl")
MA_PERIODS = (3, 7, 10)
EXIT_MA = 7
STOP_PCT = 0.05
POSITION_DOLLARS = 2500.0
PRICE_CUSHION_PCT = 0.02  # used only when no live/delayed quote is available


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


def exit_signal(current_price: float, closes: Sequence[float], avg_cost: float) -> Dict:
    mas = moving_averages(closes)
    stopped = avg_cost > 0 and current_price <= avg_cost * (1 - STOP_PCT)
    below_ma7 = EXIT_MA in mas and current_price < mas[EXIT_MA]
    return {"signal": bool(stopped or below_ma7), "stopped": stopped,
            "below_ma7": below_ma7, "moving_averages": mas}


# --- IBKR plumbing -----------------------------------------------------------------

def daily_closes(ib, contract, days_back: int = 15) -> List[float]:
    """Completed-session daily closes, oldest first. Excludes today's bar if the
    market is open and today's session is still forming (IBKR's useRTH daily bar
    for an in-progress session updates live; we only want settled closes)."""
    bars = ib.reqHistoricalData(contract, endDateTime="", durationStr=f"{days_back} D",
                                 barSizeSetting="1 day", whatToShow="TRADES", useRTH=True,
                                 formatDate=1, keepUpToDate=False)
    if not bars:
        return []
    today = datetime.now(timezone.utc).date()
    closes = []
    for b in bars:
        d = b.date if hasattr(b.date, "year") else datetime.fromisoformat(str(b.date)).date()
        if d >= today:
            continue  # still forming; not a completed close
        closes.append(float(b.close))
    return closes


def current_price(ib, contract, fallback_close: Optional[float]) -> Dict:
    """Live or delayed quote if available; otherwise fallback_close (the last
    completed daily close) with a note that this is an approximation."""
    for mdt, label in ((1, "live"), (3, "delayed")):
        ib.reqMarketDataType(mdt)
        ticker = ib.reqMktData(contract, "", False, False)
        ib.sleep(4)
        last = ticker.last if ticker.last and ticker.last == ticker.last else None
        bid = ticker.bid if ticker.bid and ticker.bid == ticker.bid else None
        ask = ticker.ask if ticker.ask and ticker.ask == ticker.ask else None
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


def log(entry: Dict) -> None:
    os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
    with open(LOG_PATH, "a") as f:
        f.write(json.dumps(entry) + "\n")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--place-orders", action="store_true",
                    help="Actually submit orders. Without this flag, only prints signals.")
    ap.add_argument("--symbols", default=None, help="Comma-separated subset; default is the full mining universe.")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=7497, help="7497 TWS paper (default), 4002 IB Gateway paper")
    ap.add_argument("--client-id", type=int, default=31, help="Any id not already used by another program connected to TWS.")
    args = ap.parse_args(argv)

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

    run_at = datetime.now(timezone.utc).isoformat()
    for symbol in universe:
        try:
            contract = adapter._contract(symbol)  # reuses the adapter's qualified-contract cache
        except Exception as exc:  # noqa: BLE001 -- IBKR didn't recognise the symbol
            print(f"{symbol}: SKIP  could not qualify contract: {exc}")
            continue

        closes = daily_closes(ib, contract)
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
            ex = exit_signal(price, closes, held.avg_price)
            entry.update(decision="EXIT" if ex["signal"] else "HOLD", **ex)
            if ex["signal"]:
                reason = "stop" if ex["stopped"] else "below 7-day SMA"
                print(f"{symbol}: EXIT  ({reason}) price {price:.2f} vs 7-day SMA "
                      f"{ex['moving_averages'].get(7, float('nan')):.2f}, avg cost {held.avg_price:.2f}")
                if args.place_orders:
                    limit = marketable_limit(price_info, fallback_close, OrderSide.SELL)
                    order = adapter.submit_limit_order(symbol, OrderSide.SELL, held.quantity, limit)
                    entry["order"] = order.__dict__
                    print(f"        order {order.status.value}: {order.filled_quantity}/{held.quantity} "
                          f"@ {order.avg_fill_price}")
            else:
                print(f"{symbol}: HOLD  price {price:.2f}, 7-day SMA "
                      f"{ex['moving_averages'].get(7, float('nan')):.2f}, avg cost {held.avg_price:.2f}")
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
        else:
            print(f"{symbol}: no signal  price {price:.2f} vs {ma_str}")
        log(entry)

    adapter.disconnect()
    print("\nDone. Full log: logs/ma_rebound.jsonl")
    return 0


if __name__ == "__main__":
    sys.exit(main())
