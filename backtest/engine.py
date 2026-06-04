"""
engine.py — Capital-aware backtest engine.

Uses filters.py (shared with live bot) and bar data from pipeline.
No slippage model — measures real fill quality vs this clean sim.
"""

import logging
from datetime import date

import numpy as np
import pandas as pd

from config.settings import (
    POSITION_FRACTION, MAX_POS_USD, MIN_POS_USD, CASH_RESERVE,
    HALT_EVENTS_PARQUET,
)
from backtest.filters import in_trading_window, compute_metrics
from pipeline.fetch_bars import bar_path

log = logging.getLogger(__name__)

_bar_cache: dict = {}


def _load_bars(symbol: str, event_date: date) -> pd.DataFrame | None:
    key = (symbol, str(event_date))
    if key in _bar_cache:
        return _bar_cache[key]
    if len(_bar_cache) > 40:   # memory-safe cap for 1GB droplet
        _bar_cache.clear()
    p = bar_path(symbol, event_date)
    if not p.exists():
        _bar_cache[key] = None
        return None
    try:
        b = pd.read_parquet(p)
        b.index = pd.to_datetime(b.index, utc=True)
        _bar_cache[key] = b.sort_index()
        return _bar_cache[key]
    except Exception:
        _bar_cache[key] = None
        return None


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
        entry_px, exit_px, shares, pos_usd,
        pnl, ret_pct, equity_after
    """
    if not HALT_EVENTS_PARQUET.exists():
        raise FileNotFoundError(
            f"Event table not found: {HALT_EVENTS_PARQUET}\n"
            "Run: python -m pipeline.scheduler --once"
        )

    ev = pd.read_parquet(HALT_EVENTS_PARQUET)
    ev["halt_dt_et"] = pd.to_datetime(ev["halt_dt_et"])
    ev["event_date"] = pd.to_datetime(ev["event_date"]).dt.date

    if start:
        ev = ev[ev["event_date"] >= start]
    if end:
        ev = ev[ev["event_date"] <= end]

    ev = ev.sort_values("halt_dt_et").reset_index(drop=True)
    log.info("Backtest: %d events from %s to %s",
             len(ev), ev["event_date"].min(), ev["event_date"].max())

    equity = start_equity
    trades = []

    for event_date, day_ev in ev.groupby("event_date"):
        available  = equity * (1.0 - CASH_RESERVE)
        positions  = {}

        for _, row in day_ev.sort_values("halt_dt_et").iterrows():
            resume_dt = row["halt_dt_et"]
            if not in_trading_window(resume_dt):
                continue

            bars = _load_bars(row["symbol"], event_date)
            if bars is None or bars.empty:
                continue

            m = compute_metrics(bars, resume_dt)
            if not m["passes"]:
                continue

            entry_px = m.get("resume_open_px")
            exit_px  = m.get("eod_close_px")
            if not entry_px or entry_px <= 0 or not exit_px or exit_px <= 0:
                continue

            pos_usd = min(equity * POSITION_FRACTION, MAX_POS_USD, available)
            if pos_usd < MIN_POS_USD:
                continue

            shares = pos_usd / entry_px
            gross  = (exit_px - entry_px) * shares
            comm   = _commission(shares, pos_usd) if ibkr_commission else 0.0
            pnl    = gross - comm
            available -= pos_usd

            key = f"{row['symbol']}_{resume_dt}"
            positions[key] = {
                "date":        str(event_date),
                "symbol":      row["symbol"],
                "resume_dt":   resume_dt,
                "gap_up":      round(m["gap_up"], 4),
                "rvol":        round(m["rvol"], 2),
                "entry_px":    round(entry_px, 4),
                "exit_px":     round(exit_px, 4),
                "shares":      round(shares, 4),
                "pos_usd":     round(pos_usd, 2),
                "pnl":         round(pnl, 2),
                "ret_pct":     round((exit_px / entry_px - 1) * 100, 4),
                "equity_after": 0.0,
            }

        # EOD: book all positions
        for key, pos in positions.items():
            equity += pos["pnl"]
            pos["equity_after"] = round(equity, 2)
            trades.append(pos)

    if not trades:
        log.warning("Backtest: no trades generated")
        return pd.DataFrame()

    tr = pd.DataFrame(trades).sort_values("resume_dt").reset_index(drop=True)
    log.info("Backtest: %d trades  final equity $%.2f  win rate %.1f%%",
             len(tr), tr["equity_after"].iloc[-1],
             (tr["ret_pct"] > 0).mean() * 100)
    return tr


def _commission(shares: float, trade_value: float) -> float:
    """IBKR tiered: $0.005/share, min $1, max 1% of trade value."""
    raw = abs(shares) * 0.005
    return max(1.0, min(raw, trade_value * 0.01))
