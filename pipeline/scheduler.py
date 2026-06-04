"""
scheduler.py — Nightly data collection pipeline.

Runs on the server 24/7. Every weeknight after market close:
  1. Download that day's NASDAQ halt list and merge into master CSV
  2. Fetch 1-second bars from Polygon for every new LULD halt
  3. Rebuild the event table with the new data

Usage:
    python -m pipeline.scheduler           # run continuously
    python -m pipeline.scheduler --once    # run once now and exit
    python -m pipeline.scheduler --date 2026-06-04  # process specific date
"""

import argparse
import logging
import sys
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import schedule

from config.settings import RAW_DIR, LOGS_DIR
from pipeline.fetch_halts import ingest_nasdaq_csv, get_luld_halts
from pipeline.fetch_bars import fetch_batch, bars_exist
from pipeline.build_events import build_event_table

ET = ZoneInfo("America/New_York")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-8s %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(LOGS_DIR / "pipeline.log"),
    ],
)
log = logging.getLogger(__name__)


def run_pipeline(target_date: date | None = None) -> None:
    """Run the full pipeline for one date (default: today ET)."""
    if target_date is None:
        target_date = datetime.now(ET).date()

    log.info("=== Pipeline starting for %s ===", target_date)

    # 1. Check for a manually-placed NASDAQ halt CSV for today
    # (User can drop daily CSVs into data/raw/ — pipeline picks them up)
    csv_files = sorted(RAW_DIR.glob("*.csv"))
    ingested = 0
    for f in csv_files:
        n = ingest_nasdaq_csv(f)
        ingested += n
        if n > 0:
            log.info("Ingested %d new halts from %s", n, f.name)

    # 2. Get all LULD halts that need bars fetched
    halts = get_luld_halts(start=target_date, end=target_date)
    log.info("Found %d LULD halts for %s", len(halts), target_date)

    jobs = []
    for _, row in halts.iterrows():
        sym = row["symbol"]
        d   = row["event_dt_et"].date()
        if not bars_exist(sym, d):
            jobs.append((sym, d))

    # Deduplicate (same stock can halt multiple times per day)
    jobs = list(dict.fromkeys(jobs))
    log.info("Fetching bars for %d symbol-days", len(jobs))

    if jobs:
        from pipeline.fetch_bars import fetch_batch
        counts = fetch_batch(jobs)
        log.info("Bar fetch results: %s", counts)

    # 3. Rebuild event table
    build_event_table(start=target_date, end=target_date)
    log.info("=== Pipeline complete for %s ===", target_date)


def run_historical(start: date, end: date) -> None:
    """Backfill bars and events for a date range."""
    log.info("=== Historical pipeline: %s to %s ===", start, end)

    halts = get_luld_halts(start=start, end=end)
    log.info("Found %d LULD halts in range", len(halts))

    jobs = []
    for _, row in halts.iterrows():
        sym = row["symbol"]
        d   = row["event_dt_et"].date()
        if not bars_exist(sym, d):
            jobs.append((sym, d))
    jobs = list(dict.fromkeys(jobs))
    log.info("Fetching bars for %d symbol-days", len(jobs))

    if jobs:
        counts = fetch_batch(jobs)
        log.info("Bar fetch results: %s", counts)

    build_event_table(start=start, end=end)
    log.info("=== Historical pipeline complete ===")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true",
                        help="Run once immediately then exit")
    parser.add_argument("--date", type=str, default=None,
                        help="Process specific date (YYYY-MM-DD)")
    parser.add_argument("--start", type=str, default=None,
                        help="Historical backfill start date")
    parser.add_argument("--end", type=str, default=None,
                        help="Historical backfill end date")
    args = parser.parse_args()

    if args.start and args.end:
        from datetime import date as date_cls
        run_historical(
            date_cls.fromisoformat(args.start),
            date_cls.fromisoformat(args.end),
        )
        return

    if args.date:
        from datetime import date as date_cls
        run_pipeline(date_cls.fromisoformat(args.date))
        return

    if args.once:
        run_pipeline()
        return

    # Continuous mode: run every weekday at 4:30 PM ET
    log.info("Pipeline scheduler starting — will run nightly at 16:30 ET")
    schedule.every().monday.at("21:30").do(run_pipeline)     # 4:30 PM ET = 21:30 UTC
    schedule.every().tuesday.at("21:30").do(run_pipeline)
    schedule.every().wednesday.at("21:30").do(run_pipeline)
    schedule.every().thursday.at("21:30").do(run_pipeline)
    schedule.every().friday.at("21:30").do(run_pipeline)

    while True:
        schedule.run_pending()
        time.sleep(30)


if __name__ == "__main__":
    main()
