"""Unit tests for the pure signal logic in scripts/run_ma_rebound.py (no IBKR
connection needed -- see bots/mining_rebound/RULES.md for the rule itself)."""

import json
import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import run_ma_rebound  # noqa: E402
from run_ma_rebound import (  # noqa: E402
    _valid_price, entry_signal, exit_signal, market_is_open, moving_averages,
    partial_profit_signal, promote_to_new,
)

ET = ZoneInfo("America/New_York")


def test_moving_averages_needs_enough_history():
    closes = [10.0, 11.0]  # only 2 closes
    mas = moving_averages(closes)
    assert mas == {}  # not even 3 days of history yet


def test_moving_averages_computes_available_windows():
    closes = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]  # 10 closes, oldest first
    mas = moving_averages(closes)
    assert mas[3] == (8 + 9 + 10) / 3
    assert mas[7] == sum(range(4, 11)) / 7
    assert mas[10] == sum(range(1, 11)) / 10


def test_entry_signal_true_when_above_all_three_mas():
    closes = [10.0] * 10  # flat history, all MAs = 10.0
    result = entry_signal(current_price=11.0, closes=closes)
    assert result["signal"] is True
    assert result["ready"] is True


def test_entry_signal_false_when_below_any_ma():
    # Oldest 3 closes are a spike (40), most recent 7 are flat (10): pulls the
    # 10-day SMA up without moving the 3-day/7-day SMAs, which only see the flat part.
    closes = [40.0, 40.0, 40.0] + [10.0] * 7
    result = entry_signal(current_price=12.0, closes=closes)
    assert result["moving_averages"][3] < 12.0
    assert result["moving_averages"][7] < 12.0
    assert result["moving_averages"][10] > 12.0
    assert result["signal"] is False


def test_entry_signal_false_without_enough_history():
    result = entry_signal(current_price=100.0, closes=[1.0, 2.0])
    assert result["ready"] is False
    assert result["signal"] is False


def test_exit_signal_stop_loss():
    closes = [10.0] * 10
    result = exit_signal(current_price=9.4, closes=closes, avg_cost=10.0)  # -6%
    assert result["stopped"] is True
    assert result["signal"] is True


def test_exit_signal_below_seven_day_ma():
    closes = [12.0] * 9 + [10.0]  # last completed close is under the 7-day SMA
    result = exit_signal(current_price=10.5, closes=closes, avg_cost=10.5)
    assert result["below_ma7"] is True
    assert result["signal"] is True


def test_exit_signal_false_when_holding_above_ma_and_not_stopped():
    closes = [10.0] * 10
    result = exit_signal(current_price=10.5, closes=closes, avg_cost=10.0)
    assert result["signal"] is False


# --- 2026-12-09 amendment: "new"-regime trailing stop + partial profit -------------

def test_new_regime_trailing_stop_from_peak_not_entry():
    closes = [10.0] * 10  # 7-day SMA way below current price, so it can't be what trips this
    # Price ran up to a peak of 20, then fell to 19 -- down only 5% from the peak,
    # but up 90% from the original $10 entry. The old fixed stop would never fire here.
    result = exit_signal(current_price=19.0, closes=closes, avg_cost=10.0,
                          regime="new", peak_price=20.0)
    assert result["stopped"] is True
    assert result["signal"] is True


def test_new_regime_no_stop_while_making_new_highs():
    closes = [10.0] * 10
    result = exit_signal(current_price=25.0, closes=closes, avg_cost=10.0,
                          regime="new", peak_price=20.0)
    assert result["signal"] is False
    assert result["peak_price"] == 25.0  # today's new high becomes the tracked peak


def test_old_regime_ignores_peak_price_and_uses_fixed_stop():
    closes = [10.0] * 10
    # Even given a peak_price, "old" regime must use the original fixed-from-entry stop.
    result = exit_signal(current_price=9.4, closes=closes, avg_cost=10.0,
                          regime="old", peak_price=20.0)
    assert result["stopped"] is True
    assert result["peak_price"] is None


def test_partial_profit_signal_triggers_at_plus_ten_percent():
    assert partial_profit_signal(current_price=11.0, avg_cost=10.0) is True
    assert partial_profit_signal(current_price=10.99, avg_cost=10.0) is False


# --- 2026-12-10 bugfix: IBKR's -1 "no quote" sentinel must not read as a price ----

def test_valid_price_rejects_ibkr_unavailable_sentinel():
    # AUGO/CMP/FSM/RIO all returned ticker.last == -1.0 on 2026-12-10 with no
    # subscription; the old check let this through as a real price.
    assert _valid_price(-1.0) is None


def test_valid_price_rejects_nan_and_zero():
    assert _valid_price(float("nan")) is None
    assert _valid_price(0.0) is None
    assert _valid_price(None) is None


def test_valid_price_accepts_real_price():
    assert _valid_price(12.76) == 12.76


# --- 2026-12-10: promoting an already-held "old" position onto the new rule -------

def test_promote_to_new_seeds_peak_at_given_price_and_resets_half_sold():
    assert promote_to_new(current_price=12.55) == {
        "regime": "new", "peak_price": 12.55, "half_sold": False,
    }


# --- 2026-12-10 fix: seed/update the trailing-stop peak from the prior session's --
# --- high, not just price, so a spike-then-fade isn't missed by a once-a-day check

def test_promote_to_new_uses_recent_high_when_higher_than_current_price():
    # AG/DRD both spiked above their close on 2026-12-09 while still on the "old"
    # rule, then were promoted the next day after the price had already fallen back.
    # Seeding from price alone (13.01) would miss that spike (13.20); recent_high fixes it.
    result = promote_to_new(current_price=13.01, recent_high=13.20)
    assert result["peak_price"] == 13.20


def test_promote_to_new_ignores_recent_high_when_lower_than_current_price():
    result = promote_to_new(current_price=13.01, recent_high=12.50)
    assert result["peak_price"] == 13.01


def test_exit_signal_folds_recent_high_into_the_tracked_peak():
    closes = [10.0] * 10
    result = exit_signal(current_price=12.0, closes=closes, avg_cost=10.0,
                          regime="new", peak_price=12.0, recent_high=13.20)
    assert result["peak_price"] == 13.20
    # 12.0 is down ~9.1% from the 13.20 peak -- past the 5% trailing stop.
    assert result["stopped"] is True


# --- 2026-12-10: skip scheduled runs entirely while the market is closed ----------

def test_market_is_open_during_regular_hours():
    assert market_is_open(datetime(2026, 12, 10, 10, 0, tzinfo=ET)) is True  # Thursday 10am


def test_market_is_open_false_before_open():
    assert market_is_open(datetime(2026, 12, 10, 9, 0, tzinfo=ET)) is False


def test_market_is_open_false_at_and_after_close():
    assert market_is_open(datetime(2026, 12, 10, 16, 0, tzinfo=ET)) is False
    assert market_is_open(datetime(2026, 12, 10, 20, 0, tzinfo=ET)) is False


def test_market_is_open_true_at_the_open_boundary():
    assert market_is_open(datetime(2026, 12, 10, 9, 30, tzinfo=ET)) is True


def test_market_is_open_false_on_weekend():
    assert market_is_open(datetime(2026, 12, 12, 12, 0, tzinfo=ET)) is False  # Saturday


def test_market_is_open_converts_other_timezones_to_eastern():
    # 14:30 UTC is 9:30am ET during EST (UTC-5) -- the open boundary.
    from datetime import timezone as dt_timezone
    assert market_is_open(datetime(2026, 12, 10, 14, 30, tzinfo=dt_timezone.utc)) is True


# --- 2026-12-22 fix: exits only use prices from after the purchase ----------------

def test_intraday_dip_below_seven_day_ma_does_not_exit():
    closes = [10.0] * 9 + [12.0]  # last close above the average
    result = exit_signal(current_price=9.9, closes=closes, avg_cost=10.0)
    assert result["signal"] is False


def test_close_from_before_purchase_does_not_exit():
    closes = [12.0] * 9 + [10.0]
    result = exit_signal(current_price=12.5, closes=closes, avg_cost=12.5, regime="new",
                         peak_price=12.5, close_since_entry=False)
    assert result["signal"] is False


def test_entry_from_log_ignores_prices_before_the_last_buy(tmp_path, monkeypatch):
    def rec(day, price, decision="HOLD", filled=0):
        return json.dumps({"symbol": "EXK", "run_at": f"2026-12-{day}T15:00:00+00:00",
                           "price": price, "price_source": "delayed", "decision": decision,
                           "order": {"filled_quantity": filled}})
    path = tmp_path / "log.jsonl"
    path.write_text("\n".join([rec(10, 9.9), rec(17, 8.3, "ENTER", 300), rec(18, 8.6)]) + "\n")
    monkeypatch.setattr(run_ma_rebound, "LOG_PATH", str(path))
    assert run_ma_rebound.entry_from_log("EXK", 8.315, 8.4) == ("2026-12-17", 8.6)
