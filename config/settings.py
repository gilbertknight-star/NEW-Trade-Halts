"""
settings.py — Single source of truth for ALL strategy parameters.

Both the backtest engine and the live bot import from here.
Change a value here and it changes everywhere — no drift.
"""

import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

# ── Project paths ─────────────────────────────────────────────────────────────
ROOT        = Path(__file__).parent.parent
DATA_DIR    = ROOT / "data"
BARS_DIR    = DATA_DIR / "bars"
EVENTS_DIR  = DATA_DIR / "events"
RAW_DIR     = DATA_DIR / "raw"
LOGS_DIR    = ROOT / "logs"
REPORTS_DIR = ROOT / "reports"

for d in [BARS_DIR, EVENTS_DIR, RAW_DIR, LOGS_DIR, REPORTS_DIR]:
    d.mkdir(parents=True, exist_ok=True)

# ── API credentials ───────────────────────────────────────────────────────────
MASSIVE_API_KEY  = os.environ["MASSIVE_API_KEY"]
MASSIVE_BASE_URL = os.getenv("MASSIVE_BASE_URL", "https://api.polygon.io")

# ── IBKR connection ───────────────────────────────────────────────────────────
IBKR_HOST    = os.getenv("IBKR_HOST", "127.0.0.1")
IBKR_PORT    = int(os.getenv("IBKR_PORT", "4001"))
IBKR_ACCOUNT = os.getenv("IBKR_ACCOUNT", "")

# ── Strategy filters ──────────────────────────────────────────────────────────
# These are identical in backtest and live — change here, changes both.
UP_MIN_MOVE         = 0.02    # pre-halt close must be ≥ 2% above session open
MIN_RVOL            = 1.0     # surge volume rate / baseline rate ≥ 1.0
RVOL_SURGE_MINUTES  = 5       # minutes before halt_start to measure surge
LULD_PAUSE_MINUTES  = 5       # LULD pauses are always exactly 5 minutes
ENTRY_CUTOFF_HOUR   = 15      # no new entries at or after 3:49 PM ET
ENTRY_CUTOFF_MINUTE = 49
EXIT_HOUR           = 15      # EOD exit at 3:50 PM ET
EXIT_MINUTE         = 50

# ── NASDAQ halt codes to trade ────────────────────────────────────────────────
LULD_HALT_CODES = {"LUDP"}    # limit-up pause only

# ── Position sizing ───────────────────────────────────────────────────────────
POSITION_FRACTION = 0.10      # 10% of current equity per trade
MAX_POS_USD       = 100_000.0 # hard cap per position
MIN_POS_USD       = 5.0       # skip if position would be below this
CASH_RESERVE      = 0.0       # fraction of equity to keep as cash

# ── Live execution cap ────────────────────────────────────────────────────────
# Set to an integer to hard-cap shares per trade (for testing).
# Set to None for full sizing.
MAX_SHARES_OVERRIDE = 1       # 1 share during validation period

# ── Data pipeline ─────────────────────────────────────────────────────────────
HALT_RSS_URL      = "https://www.nasdaqtrader.com/rss.aspx?feed=tradehalts"
HALT_POLL_SECONDS = 3
NASDAQ_HALT_CSV_URL = "https://www.nasdaqtrader.com/trader.aspx?id=tradehalts"

# How many days of history to collect on first run
PIPELINE_LOOKBACK_DAYS = 365  # ~12 months

# Polygon API rate limit (requests per minute, conservative)
POLYGON_RATE_LIMIT_RPM = 100

# ── Files ─────────────────────────────────────────────────────────────────────
HALT_EVENTS_PARQUET = EVENTS_DIR / "halt_events.parquet"
HALT_EVENTS_CSV     = EVENTS_DIR / "halt_events.csv"
TRADES_CSV          = ROOT / "trades.csv"
STATE_FILE          = ROOT / "state.json"
VALIDATOR_LOG       = REPORTS_DIR / "validator_log.csv"
