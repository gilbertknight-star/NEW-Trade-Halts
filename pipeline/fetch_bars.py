"""
fetch_bars.py — Download 1-second OHLCV bars from Polygon (Massive) API.

Design:
  - One parquet file per (symbol, date): data/bars/<SYMBOL>/date=YYYY-MM-DD.parquet
  - Skips files that already exist (fully incremental)
  - Rate-limited to stay within Polygon's API limits
  - Logs every skip/success/error for auditing
"""

import logging
import time
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from urllib.parse import urlencode, urlparse, parse_qs

import pandas as pd
import requests

from config.settings import (
    MASSIVE_API_KEY, MASSIVE_BASE_URL,
    BARS_DIR, POLYGON_RATE_LIMIT_RPM,
)

log = logging.getLogger(__name__)
ET  = ZoneInfo("America/New_York")

# Seconds between requests to stay under rate limit
_SLEEP = 60.0 / POLYGON_RATE_LIMIT_RPM


def bar_path(symbol: str, event_date: date) -> Path:
    """Return the canonical path for a symbol/date bar file."""
    sym_clean = symbol.replace("/", "_").replace(" ", "_")
    p = BARS_DIR / sym_clean / f"date={event_date.isoformat()}.parquet"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def bars_exist(symbol: str, event_date: date) -> bool:
    return bar_path(symbol, event_date).exists()


def _get(session: requests.Session, path: str, params: dict | None = None,
         full_url: str | None = None) -> dict:
    if full_url:
        url = full_url
    else:
        url = f"{MASSIVE_BASE_URL}{path}"
    p = dict(params or {})
    p["apiKey"] = MASSIVE_API_KEY
    resp = session.get(url, params=p, timeout=30)
    resp.raise_for_status()
    return resp.json()


def fetch_day_bars(
    symbol: str,
    event_date: date,
    session: requests.Session | None = None,
    adjusted: bool = True,
    force: bool = False,
) -> str:
    """
    Download 1-second bars for (symbol, date) from Polygon.

    Returns:
        "cached"  — file already existed, skipped
        "ok"      — successfully downloaded and saved
        "empty"   — API returned no data
        "error"   — request or parse error
    """
    path = bar_path(symbol, event_date)

    if path.exists() and not force:
        return "cached"

    own_session = session is None
    if own_session:
        session = requests.Session()
        session.headers["User-Agent"] = "halt-strategy/1.0"

    date_s = event_date.isoformat()
    api_path = f"/v2/aggs/ticker/{symbol}/range/1/second/{date_s}/{date_s}"
    params = {
        "adjusted": str(adjusted).lower(),
        "sort": "asc",
        "limit": 50000,
    }

    rows = []
    next_url = None
    try:
        while True:
            payload = _get(session, api_path, params, full_url=next_url)
            results = payload.get("results") or []
            rows.extend(results)
            next_url = payload.get("next_url")
            if not next_url:
                break
            # strip apiKey from next_url to avoid duplication
            parsed = urlparse(next_url)
            q = {k: v[-1] for k, v in parse_qs(parsed.query).items() if k != "apiKey"}
            next_url = parsed._replace(query=urlencode(q)).geturl()
            time.sleep(_SLEEP)
    except Exception as e:
        log.warning("fetch_day_bars %s %s ERROR: %s", symbol, event_date, e)
        return "error"
    finally:
        if own_session:
            session.close()

    if not rows:
        log.debug("fetch_day_bars %s %s EMPTY", symbol, event_date)
        return "empty"

    # Build DataFrame
    df = pd.DataFrame(rows)
    if "t" not in df.columns:
        return "empty"

    df["timestamp_utc"] = pd.to_datetime(df["t"], unit="ms", utc=True, errors="coerce")
    df = df.dropna(subset=["timestamp_utc"])
    if df.empty:
        return "empty"

    df = df.drop_duplicates("timestamp_utc").sort_values("timestamp_utc")

    # Keep only RTH (9:30–16:00 ET)
    ny = df["timestamp_utc"].dt.tz_convert(ET)
    rth = ((ny.dt.hour > 9) | ((ny.dt.hour == 9) & (ny.dt.minute >= 30))) & (ny.dt.hour < 16)
    df = df.loc[rth].copy()

    # Keep only the target date in ET
    df = df.loc[df["timestamp_utc"].dt.tz_convert(ET).dt.date == event_date].copy()

    if df.empty:
        return "empty"

    rename = {"o": "open", "h": "high", "l": "low", "c": "close",
               "v": "volume", "vw": "wap", "n": "bar_count"}
    keep = [c for c in rename if c in df.columns] + ["timestamp_utc"]
    out = df[keep].rename(columns=rename).set_index("timestamp_utc")
    out.index = out.index.tz_convert("UTC").tz_localize(None)
    out.index.name = "timestamp_utc"

    out.to_parquet(path)
    log.debug("fetch_day_bars %s %s OK (%d bars)", symbol, event_date, len(out))
    return "ok"


def fetch_batch(
    jobs: list[tuple[str, date]],
    force: bool = False,
    sleep_between: float = _SLEEP,
) -> dict[str, int]:
    """
    Fetch bars for a list of (symbol, date) pairs.

    Returns counts: {"ok": N, "cached": N, "empty": N, "error": N}
    """
    session = requests.Session()
    session.headers["User-Agent"] = "halt-strategy/1.0"
    counts: dict[str, int] = {"ok": 0, "cached": 0, "empty": 0, "error": 0}

    for i, (sym, d) in enumerate(jobs):
        status = fetch_day_bars(sym, d, session=session, force=force)
        counts[status] = counts.get(status, 0) + 1
        if status not in ("cached",):
            time.sleep(sleep_between)
        if (i + 1) % 100 == 0:
            log.info("fetch_batch progress %d/%d  %s", i + 1, len(jobs), counts)

    session.close()
    log.info("fetch_batch complete: %s", counts)
    return counts
