"""
engine.py — Capital-aware backtest engine.

Reads the pre-computed event table (built by pipeline/build_events.py, which uses
the shared backtest/filters.py). The engine just applies position sizing,
the daily capital constraint, and compounding — no bar reloading, no filter
recomputation (the build step already did that with the shared filter).
"""

import logging
from datetime import date

import numpy as np
import pandas as pd

from config.settings import (
    POSITION_FRACTION, MAX_POS_USD, MIN_POS_USD, CASH_RESERVE,
    HALT_EVENTS_PARQUET,
)
from backtest.filters import in_trading_window

log = logging.getLogger(__name__)


def _commission(shares: float, trade_value: float) -> float:
    """IBKR tiered: $0.005/share, min $1, max 1% of trade value."""
    raw = abs(shares) * 0.005
    return max(1.0, min(raw, trade_value * 0.01))


def run(
    start: date | None = None,
    end:   date | None = None,
    start_equity: float = 1_000.0,
    ibkr_commission: bool = True,
) -> pd.DataFrame:
    """
    Run the backtest over the event table.

    Returns a DataFrame of trades with columns:
        date, symbol, resume_dt, gap_up, rvol,
        entry_px, exit_px, shares, pos_usd, pnl, ret_pct,
        funded, equity_after
    """
    if not HALT_EVENTS_PARQUET.exists():
        raise FileNotFoundError(
            f"Event table not found: {HALT_EVENTS_PARQUET}\n"
            "Run: python -m pipeline.scheduler --once  (or a historical backfill)"
        )

    ev = pd.read_parquet(HALT_EVENTS_PARQUET)
    ev["event_date"]  = pd.to_datetime(ev["event_date"]).dt.date
    ev["resume_dt_et"] = pd.to_datetime(ev["resume_dt_et"])

    if start:
        ev = ev[ev["event_date"] >= start]
    if end:
        ev = ev[ev["event_date"] <= end]

    # Only events that passed all filters AND have valid entry/exit prices
    sig = ev[ev["passes_filters"] == True].copy()
    sig = sig[sig["resume_open_px"].notna() & sig["eod_close_px"].notna()]
    sig = sig[(sig["resume_open_px"] > 0) & (sig["eod_close_px"] > 0)]
    sig = sig.sort_values("resume_dt_et").reset_index(drop=True)

    log.info("Backtest: %d qualifying signals from %s events (%s to %s)",
             len(sig), len(ev),
             ev["event_date"].min() if len(ev) else "-",
             ev["event_date"].max() if len(ev) else "-")

    equity = start_equity
    trades = []

    for event_date, day_sig in sig.groupby("event_date"):
        available = equity * (1.0 - CASH_RESERVE)
        day_positions = []

        for _, row in day_sig.sort_values("resume_dt_et").iterrows():
            if not in_trading_window(row["resume_dt_et"]):
                continue

            entry_px = float(row["resume_open_px"])
            exit_px  = float(row["eod_close_px"])

            pos_usd = min(equity * POSITION_FRACTION, MAX_POS_USD, available)
            funded  = pos_usd >= MIN_POS_USD
            if not funded:
                # qualified but no capital — record as unfunded (0 pnl)
                day_positions.append({
                    "date": str(event_date), "symbol": row["symbol"],
                    "resume_dt": row["resume_dt_et"],
                    "gap_up": row["gap_up"], "rvol": row["rvol"],
                    "entry_px": round(entry_px, 4), "exit_px": round(exit_px, 4),
                    "shares": 0.0, "pos_usd": 0.0, "pnl": 0.0,
                    "ret_pct": round((exit_px/entry_px - 1)*100, 4),
                    "funded": False, "equity_after": 0.0,
                })
                continue

            shares = pos_usd / entry_px
            gross  = (exit_px - entry_px) * shares
            comm   = _commission(shares, pos_usd) if ibkr_commission else 0.0
            pnl    = gross - comm
            available -= pos_usd

            day_positions.append({
                "date": str(event_date), "symbol": row["symbol"],
                "resume_dt": row["resume_dt_et"],
                "gap_up": row["gap_up"], "rvol": row["rvol"],
                "entry_px": round(entry_px, 4), "exit_px": round(exit_px, 4),
                "shares": round(shares, 4), "pos_usd": round(pos_usd, 2),
                "pnl": round(pnl, 2),
                "ret_pct": round((exit_px/entry_px - 1)*100, 4),
                "funded": True, "equity_after": 0.0,
            })

        # EOD: book all funded positions, then stamp equity
        for pos in day_positions:
            if pos["funded"]:
                equity += pos["pnl"]
            pos["equity_after"] = round(equity, 2)
            trades.append(pos)

    if not trades:
        log.warning("Backtest: no trades generated")
        return pd.DataFrame()

    tr = pd.DataFrame(trades).sort_values("resume_dt").reset_index(drop=True)
    funded = tr[tr["funded"]]
    log.info("Backtest: %d signals, %d funded, final equity $%.2f, funded win rate %.1f%%",
             len(tr), len(funded),
             tr["equity_after"].iloc[-1] if len(tr) else start_equity,
             (funded["pnl"] > 0).mean() * 100 if len(funded) else 0)
    return tr
