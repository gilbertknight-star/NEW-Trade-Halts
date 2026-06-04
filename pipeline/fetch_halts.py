"""
fetch_halts.py — Download and maintain the NASDAQ halt history.

Sources:
  1. nasdaqtrader.com historical halt CSV (bulk download, manual or scripted)
  2. NASDAQ RSS feed (live, polled every N seconds by the live bot)

This module handles the historical side: downloading, parsing, and
maintaining a clean master halt CSV under data/raw/.
"""

import csv
import logging
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests

from config.settings import RAW_DIR, LULD_HALT_CODES

log = logging.getLogger(__name__)
ET  = ZoneInfo("America/New_York")

MASTER_CSV = RAW_DIR / "halts_master.csv"
MASTER_COLS = [
    "halt_date", "halt_time", "symbol", "name",
    "exchange", "reason", "resume_date", "resume_time",
    "event_dt_et",   # parsed ET datetime of halt
]


def load_master() -> pd.DataFrame:
    """Load the master halt CSV, or return empty DataFrame if none exists."""
    if not MASTER_CSV.exists():
        return pd.DataFrame(columns=MASTER_COLS)
    df = pd.read_csv(MASTER_CSV, parse_dates=["event_dt_et"])
    return df


def save_master(df: pd.DataFrame) -> None:
    df.to_csv(MASTER_CSV, index=False)
    log.info("Saved master halt CSV: %d rows -> %s", len(df), MASTER_CSV)


def ingest_nasdaq_csv(path: str | Path) -> int:
    """
    Parse a raw NASDAQ halt CSV (downloaded from nasdaqtrader.com)
    and merge into the master CSV.

    Returns number of new rows added.
    """
    path = Path(path)
    raw = pd.read_csv(path, dtype=str).fillna("")

    # Normalise column names — NASDAQ changes them occasionally
    raw.columns = [c.strip().lower().replace(" ", "_") for c in raw.columns]
    col_map = {
        "halt_date": ["halt_date", "haltdate", "date"],
        "halt_time": ["halt_time", "halttime", "time"],
        "symbol":    ["symbol", "issue_symbol"],
        "name":      ["name", "issue_name"],
        "exchange":  ["exchange", "market"],
        "reason":    ["reason", "reason_codes", "halt_reason"],
        "resume_date": ["resume_date", "resumptiondate", "resumption_date"],
        "resume_time": ["resume_time", "resumptiontime", "resumption_quote_time",
                        "nyse_resume_time", "resumption_trade_time"],
    }
    rename = {}
    for target, candidates in col_map.items():
        for c in candidates:
            if c in raw.columns:
                rename[c] = target
                break
    raw = raw.rename(columns=rename)

    # Parse event_dt_et
    records = []
    for _, r in raw.iterrows():
        hd = r.get("halt_date", "").strip()
        ht = r.get("halt_time", "").strip()
        sym = r.get("symbol", "").strip().upper()
        reason = r.get("reason", "").strip()
        if not hd or not sym:
            continue
        try:
            dt_str = f"{hd} {ht}" if ht else hd
            dt = datetime.strptime(dt_str[:19], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            try:
                dt = datetime.strptime(hd[:10], "%Y-%m-%d")
            except ValueError:
                continue
        records.append({
            "halt_date":   r.get("halt_date", ""),
            "halt_time":   r.get("halt_time", ""),
            "symbol":      sym,
            "name":        r.get("name", ""),
            "exchange":    r.get("exchange", ""),
            "reason":      reason,
            "resume_date": r.get("resume_date", ""),
            "resume_time": r.get("resume_time", ""),
            "event_dt_et": dt,
        })

    new_df = pd.DataFrame(records)
    if new_df.empty:
        return 0

    master = load_master()
    # Deduplicate on (symbol, event_dt_et)
    if not master.empty:
        existing = set(zip(master["symbol"], master["event_dt_et"].astype(str)))
        new_df = new_df[~new_df.apply(
            lambda r: (r["symbol"], str(r["event_dt_et"])) in existing, axis=1
        )]
    if new_df.empty:
        log.info("ingest_nasdaq_csv: no new rows")
        return 0

    combined = pd.concat([master, new_df], ignore_index=True)
    combined = combined.sort_values("event_dt_et").reset_index(drop=True)
    save_master(combined)
    log.info("ingest_nasdaq_csv: added %d rows from %s", len(new_df), path)
    return len(new_df)


def get_luld_halts(
    start: date | None = None,
    end: date | None = None,
    market_hours_only: bool = True,
) -> pd.DataFrame:
    """
    Return LULD halts (LUDP code) from the master CSV,
    filtered to market hours and with a valid resume time.
    """
    df = load_master()
    if df.empty:
        return df

    df["event_dt_et"] = pd.to_datetime(df["event_dt_et"])

    # Filter to LULD codes only
    luld_mask = df["reason"].str.upper().str.strip().isin(
        {c.upper() for c in LULD_HALT_CODES} | {"LULD PAUSE", "LULD PAUSE UP", "LUDP"}
    )
    # Also accept plain "LULD pause" text (some exports use text not code)
    luld_mask |= df["reason"].str.contains("LULD", case=False, na=False)
    df = df[luld_mask].copy()

    # Must have a resume time
    df = df[df["resume_time"].str.strip().ne("")]

    if market_hours_only:
        h = df["event_dt_et"].dt.hour
        m = df["event_dt_et"].dt.minute
        in_hours = (h > 9) | ((h == 9) & (m >= 30))
        in_hours &= h < 16
        df = df[in_hours]

    if start:
        df = df[df["event_dt_et"].dt.date >= start]
    if end:
        df = df[df["event_dt_et"].dt.date <= end]

    return df.reset_index(drop=True)
