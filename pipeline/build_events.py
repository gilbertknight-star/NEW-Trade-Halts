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
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from config.settings import HALT_EVENTS_PARQUET, BARS_DIR
from backtest.filters import compute_metrics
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


def _resume_dt(row: pd.Series):
    """Build the resumption datetime (ET) from resume_date/resume_time,
    falling back to the halt date if resume_date is blank."""
    halt_dt = pd.to_datetime(row["event_dt_et"])
    rd = str(row.get("resume_date") or "").strip()
    rt = str(row.get("resume_time") or "").strip()
    if not rt:
        return None
    try:
        t = datetime.strptime(rt[:8], "%H:%M:%S").time()
    except ValueError:
        return None
    try:
        d = pd.to_datetime(rd).date() if rd else halt_dt.date()
    except Exception:
        d = halt_dt.date()
    return datetime(d.year, d.month, d.day, t.hour, t.minute, t.second, tzinfo=ET)


def _compute_event(row: pd.Series) -> dict:
    """Compute one event record using the SHARED filter (backtest.filters)."""
    sym       = row["symbol"]
    d         = pd.to_datetime(row["event_dt_et"]).date()
    resume_dt = _resume_dt(row)
    bars      = _load_bars(sym, d)

    base = {
        "symbol":          sym,
        "event_date":      d,
        "halt_dt_et":      pd.to_datetime(row["event_dt_et"]),
        "resume_dt_et":    resume_dt,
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
        return base
    base["bar_status"] = "ok"

    if resume_dt is None:
        base["filter_reason"] = "no resume time"
        return base

    m = compute_metrics(bars, resume_dt)
    base.update({
        "gap_up":         round(m["gap_up"], 6)        if m["gap_up"]        is not None else None,
        "rvol":           round(m["rvol"], 4)          if m["rvol"]          is not None else None,
        "pre_halt_close": round(m["pre_halt_close"],6) if m["pre_halt_close"] is not None else None,
        "day_open_px":    round(m["day_open_px"], 6)   if m["day_open_px"]   is not None else None,
        "resume_open_px": round(m["resume_open_px"],6) if m["resume_open_px"] is not None else None,
        "eod_close_px":   round(m["eod_close_px"], 6)  if m["eod_close_px"]  is not None else None,
        "passes_filters": bool(m["passes"]),
        "filter_reason":  m["reason"],
    })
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
