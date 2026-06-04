"""
filters.py — Shared filter logic for BOTH backtest and live bot.

This is the single source of truth. Any change here affects both.

Filters (in order applied):
  1. Market hours: 9:30 AM – 3:49 PM ET
  2. Gap-up: pre_halt_close / day_open - 1 >= UP_MIN_MOVE
  3. RVOL: surge_rate / baseline_rate >= MIN_RVOL

All functions are pure (no IBKR/network calls) — they work on bar data.
"""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from config.settings import (
    UP_MIN_MOVE, MIN_RVOL,
    RVOL_SURGE_MINUTES, LULD_PAUSE_MINUTES,
    ENTRY_CUTOFF_HOUR, ENTRY_CUTOFF_MINUTE,
    EXIT_HOUR, EXIT_MINUTE,
)

ET = ZoneInfo("America/New_York")


def in_trading_window(resume_dt: datetime) -> bool:
    """True if the resumption falls within the entry window (9:30–3:49 ET)."""
    if resume_dt.tzinfo is None:
        resume_dt = resume_dt.replace(tzinfo=ET)
    et = resume_dt.astimezone(ET)
    market_open = et.replace(hour=9, minute=30, second=0, microsecond=0)
    cutoff      = et.replace(hour=ENTRY_CUTOFF_HOUR, minute=ENTRY_CUTOFF_MINUTE,
                              second=0, microsecond=0)
    return market_open <= et < cutoff


def compute_metrics(
    bars: pd.DataFrame,
    resume_dt: datetime,
) -> dict:
    """
    Compute gap-up and RVOL from 1-minute bar data.

    bars: DataFrame with UTC-aware DatetimeIndex and columns: open, high, low, close, volume
    resume_dt: the halt resumption timestamp (ET or UTC-aware)

    Returns dict with keys:
        day_open_px, pre_halt_close, gap_up,
        baseline_vol, surge_vol, baseline_min, rvol,
        resume_open_px, eod_close_px
        passes, reason
    """
    result = {
        "day_open_px":    None,
        "pre_halt_close": None,
        "gap_up":         None,
        "baseline_vol":   None,
        "surge_vol":      None,
        "baseline_min":   None,
        "rvol":           None,
        "resume_open_px": None,
        "eod_close_px":   None,
        "passes":         False,
        "reason":         "",
    }

    if bars is None or bars.empty or "close" not in bars.columns:
        result["reason"] = "no bars"
        return result

    # Ensure UTC index
    idx = bars.index
    if idx.tzinfo is None:
        idx = idx.tz_localize("UTC")
    else:
        idx = idx.tz_convert("UTC")

    # Convert resume_dt to UTC
    if resume_dt.tzinfo is None:
        resume_dt = resume_dt.replace(tzinfo=ET)
    resume_utc  = pd.Timestamp(resume_dt).tz_convert("UTC")
    halt_start  = resume_utc - pd.Timedelta(minutes=LULD_PAUSE_MINUTES)
    surge_start = halt_start - pd.Timedelta(minutes=RVOL_SURGE_MINUTES)

    # Market open (same ET date as resume)
    et_dt     = resume_utc.tz_convert(ET)
    open_et   = et_dt.replace(hour=9, minute=30, second=0, microsecond=0)
    open_utc  = pd.Timestamp(open_et).tz_convert("UTC")
    exit_et   = et_dt.replace(hour=EXIT_HOUR, minute=EXIT_MINUTE, second=0, microsecond=0)
    exit_utc  = pd.Timestamp(exit_et).tz_convert("UTC")

    # Assign UTC index to a working copy
    bars_utc = bars.copy()
    bars_utc.index = idx

    # Day open
    day_open_px = float(pd.to_numeric(bars_utc.iloc[0]["close"], errors="coerce"))
    if not (np.isfinite(day_open_px) and day_open_px > 0):
        result["reason"] = "bad day open"
        return result
    result["day_open_px"] = day_open_px

    # Pre-halt close
    before_halt = bars_utc[bars_utc.index < halt_start]
    if before_halt.empty:
        result["reason"] = "no pre-halt bar"
        return result
    pre_halt_close = float(pd.to_numeric(before_halt.iloc[-1]["close"], errors="coerce"))
    if not (np.isfinite(pre_halt_close) and pre_halt_close > 0):
        result["reason"] = "bad pre-halt price"
        return result
    result["pre_halt_close"] = pre_halt_close

    # Gap-up filter
    gap = (pre_halt_close - day_open_px) / day_open_px
    result["gap_up"] = gap
    if gap < UP_MIN_MOVE:
        result["reason"] = f"gap-up {gap:.2%} < {UP_MIN_MOVE:.0%}"
        return result

    # RVOL
    surge_bars    = bars_utc[(bars_utc.index >= surge_start) & (bars_utc.index < halt_start)]
    baseline_bars = bars_utc[(bars_utc.index >= open_utc)    & (bars_utc.index < surge_start)]
    baseline_min  = (surge_start - open_utc).total_seconds() / 60.0

    if baseline_min <= 0:
        result["reason"] = "halt too close to open"
        return result

    surge_vol    = float(surge_bars["volume"].sum()) if not surge_bars.empty else 0.0
    baseline_vol = float(baseline_bars["volume"].sum()) if not baseline_bars.empty else 0.0

    result["baseline_vol"] = baseline_vol
    result["surge_vol"]    = surge_vol
    result["baseline_min"] = baseline_min

    if baseline_vol <= 0:
        result["reason"] = "zero baseline volume"
        return result

    rvol = (surge_vol / RVOL_SURGE_MINUTES) / (baseline_vol / baseline_min)
    result["rvol"] = rvol

    if rvol < MIN_RVOL:
        result["reason"] = f"rvol {rvol:.2f} < {MIN_RVOL}"
        return result

    # Resume open price
    after_resume = bars_utc[bars_utc.index >= resume_utc]
    if not after_resume.empty:
        result["resume_open_px"] = float(
            pd.to_numeric(
                after_resume.iloc[0].get("open", after_resume.iloc[0]["close"]),
                errors="coerce"
            )
        )

    # EOD close
    before_exit = bars_utc[bars_utc.index <= exit_utc]
    if not before_exit.empty:
        result["eod_close_px"] = float(
            pd.to_numeric(before_exit.iloc[-1]["close"], errors="coerce")
        )

    result["passes"] = True
    result["reason"] = "ok"
    return result
