"""
build_events.py — Build the enriched event table from halts + bars.

For each LULD halt:
  - Load bar file for (symbol, date)
  - Compute gap-up (pre_halt_close vs session open)
  - Compute RVOL (surge rate / baseline rate)
  - Store resume price, EOD price
  - Tag bar_status: "ok" / "empty" / "missing"

Output: data/events/halt_events.parquet
"""

import logging
from datetime import timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from config.settings import (
    HALT_EVENTS_PARQUET,
    BARS_DIR,
    UP_MIN_MOVE, MIN_RVOL, RVOL_SURGE_MINUTES,
    LULD_PAUSE_MINUTES, EXIT_HOUR, EXIT_MINUTE,
)
from pipeline.fetch_halts import get_luld_halts
from pipeline.fetch_bars import bar_path, bars_exist

log = logging.getLogger(__name__)
ET  = ZoneInfo("America/New_York")

_bar_cache: dict = {}


def _load_bars(symbol: str, event_date) -> pd.DataFrame | None:
    key = (symbol, str(event_date))
    if key in _bar_cache:
        return _bar_cache[key]
    # Memory-safe: cap the cache so a full historical build can't OOM a 1GB box.
    # Events are processed in time order, so same-day cascading halts stay hot
    # while older entries are evicted.
    if len(_bar_cache) > 40:
        _bar_cache.clear()
    p = bar_path(symbol, event_date)
    if not p.exists():
        _bar_cache[key] = None
        return None
    try:
        b = pd.read_parquet(p)
        b.index = pd.to_datetime(b.index, utc=True)
        b = b.sort_index()
        _bar_cache[key] = b
        return b
    except Exception:
        _bar_cache[key] = None
        return None


def _compute_event(row: pd.Series) -> dict:
    sym  = row["symbol"]
    d    = row["event_dt_et"].date()
    bars = _load_bars(sym, d)

    base = {
        "symbol":          sym,
        "event_date":      d,
        "halt_dt_et":      row["event_dt_et"],
        "resume_time_raw": row["resume_time"],
        "bar_status":      "missing",
        "gap_up":          None,
        "rvol":            None,
        "pre_halt_close":  None,
        "day_open_px":     None,
        "resume_open_px":  None,
        "eod_close_px":    None,
        "passes_filters":  False,
        "filter_reason":   "",
    }

    if bars is None or bars.empty:
        base["bar_status"] = "missing"
        return base

    base["bar_status"] = "ok"
    halt_utc = row["event_dt_et"].replace(tzinfo=ET).astimezone(pd.Timestamp.utcnow().tzinfo)

    # Use UTC-aware index
    open_utc  = pd.Timestamp(d.year, d.month, d.day, 13, 30, tzinfo=pd.Timestamp("UTC").tzinfo)
    halt_utc  = pd.Timestamp(row["event_dt_et"].replace(tzinfo=ET)).tz_convert("UTC")
    hs_utc    = halt_utc - pd.Timedelta(minutes=LULD_PAUSE_MINUTES)
    ss_utc    = hs_utc   - pd.Timedelta(minutes=RVOL_SURGE_MINUTES)
    exit_utc  = pd.Timestamp(d.year, d.month, d.day, EXIT_HOUR, EXIT_MINUTE, tzinfo=ET).tz_convert("UTC")

    # Pre-halt close (last bar before halt started)
    before_halt = bars[bars.index < hs_utc]
    if before_halt.empty:
        base["filter_reason"] = "no pre-halt bar"
        return base
    pre_halt_close = float(pd.to_numeric(before_halt.iloc[-1]["close"], errors="coerce"))
    day_open_px    = float(pd.to_numeric(bars.iloc[0]["close"], errors="coerce"))
    if not (np.isfinite(pre_halt_close) and pre_halt_close > 0):
        base["filter_reason"] = "bad pre-halt price"
        return base
    if not (np.isfinite(day_open_px) and day_open_px > 0):
        base["filter_reason"] = "bad day open price"
        return base

    base["pre_halt_close"] = round(pre_halt_close, 6)
    base["day_open_px"]    = round(day_open_px, 6)

    # Gap-up
    gap = (pre_halt_close - day_open_px) / day_open_px
    base["gap_up"] = round(gap, 6)
    if gap < UP_MIN_MOVE:
        base["filter_reason"] = f"gap-up {gap:.2%} < {UP_MIN_MOVE:.0%}"
        return base

    # RVOL
    surge_bars    = bars[(bars.index >= ss_utc)  & (bars.index < hs_utc)]
    baseline_bars = bars[(bars.index >= open_utc) & (bars.index < ss_utc)]
    baseline_min  = (ss_utc - open_utc).total_seconds() / 60.0

    if baseline_bars.empty or surge_bars.empty or baseline_min <= 0:
        base["filter_reason"] = "no rvol baseline"
        return base

    surge_vol    = float(surge_bars["volume"].sum())
    baseline_vol = float(baseline_bars["volume"].sum())
    if baseline_vol <= 0 or surge_vol <= 0:
        base["filter_reason"] = "zero volume"
        return base

    rvol = (surge_vol / RVOL_SURGE_MINUTES) / (baseline_vol / baseline_min)
    base["rvol"] = round(rvol, 4)
    if rvol < MIN_RVOL:
        base["filter_reason"] = f"rvol {rvol:.2f} < {MIN_RVOL}"
        return base

    # Resume open
    after_resume = bars[bars.index >= halt_utc]
    if not after_resume.empty:
        base["resume_open_px"] = round(
            float(pd.to_numeric(after_resume.iloc[0].get("open", after_resume.iloc[0]["close"]),
                                errors="coerce")), 6)

    # EOD close
    before_exit = bars[bars.index <= exit_utc]
    if not before_exit.empty:
        base["eod_close_px"] = round(
            float(pd.to_numeric(before_exit.iloc[-1]["close"], errors="coerce")), 6)

    base["passes_filters"] = True
    base["filter_reason"]  = "ok"
    return base


def build_event_table(
    start=None,
    end=None,
    force: bool = False,
) -> pd.DataFrame:
    """
    Build or update the event table.

    If HALT_EVENTS_PARQUET exists and force=False, only processes new events
    (those not already in the table).
    """
    halts = get_luld_halts(start=start, end=end)
    log.info("build_event_table: %d LULD halts to process", len(halts))

    existing_keys: set = set()
    existing = pd.DataFrame()
    if HALT_EVENTS_PARQUET.exists() and not force:
        existing = pd.read_parquet(HALT_EVENTS_PARQUET)
        existing_keys = set(
            zip(existing["symbol"].astype(str),
                pd.to_datetime(existing["halt_dt_et"]).astype(str))
        )
        log.info("build_event_table: %d existing events, processing only new ones",
                 len(existing))

    new_records = []
    for _, row in halts.iterrows():
        key = (row["symbol"], str(row["event_dt_et"]))
        if key in existing_keys:
            continue
        if not bars_exist(row["symbol"], row["event_dt_et"].date()):
            continue   # bars not fetched yet — skip until pipeline runs
        rec = _compute_event(row)
        new_records.append(rec)

    if not new_records:
        log.info("build_event_table: no new events to add")
        return existing if not existing.empty else pd.DataFrame()

    new_df = pd.DataFrame(new_records)
    combined = pd.concat([existing, new_df], ignore_index=True) if not existing.empty else new_df
    combined = combined.sort_values("halt_dt_et").reset_index(drop=True)
    combined.to_parquet(HALT_EVENTS_PARQUET)
    log.info("build_event_table: saved %d total events (%d new)",
             len(combined), len(new_records))
    return combined
