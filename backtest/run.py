"""
run.py — CLI entry point for the backtest.

Usage:
    python -m backtest.run
    python -m backtest.run --start 2025-06-01 --end 2026-06-04
    python -m backtest.run --equity 902.79 --no-commission
"""

import argparse
import logging
import sys
from datetime import date
from pathlib import Path

import numpy as np

from config.settings import REPORTS_DIR
from backtest.engine import run

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-8s %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)


def main() -> None:
    ap = argparse.ArgumentParser(description="Run LULD halt resumption backtest")
    ap.add_argument("--start",         type=str,   default=None)
    ap.add_argument("--end",           type=str,   default=None)
    ap.add_argument("--equity",        type=float, default=1_000.0)
    ap.add_argument("--no-commission", action="store_true")
    ap.add_argument("--out",           type=str,   default=None)
    args = ap.parse_args()

    start = date.fromisoformat(args.start) if args.start else None
    end   = date.fromisoformat(args.end)   if args.end   else None

    tr = run(
        start=start, end=end,
        start_equity=args.equity,
        ibkr_commission=not args.no_commission,
    )

    if tr.empty:
        print("No trades generated.")
        return

    funded = tr[tr["funded"]] if "funded" in tr.columns else tr
    eq = tr["equity_after"].values
    rm = np.maximum.accumulate(eq)
    dd = ((eq - rm) / rm * 100).min()

    n_days = tr["date"].nunique()

    print(f"\n{'='*55}")
    print("BACKTEST RESULTS")
    print(f"{'='*55}")
    print(f"  Period:          {tr['date'].min()} to {tr['date'].max()}  ({n_days} trading days)")
    print(f"  Qualifying signals: {len(tr):,}  ({len(tr)/max(n_days,1):.2f}/day)")
    print(f"  Funded trades:      {len(funded):,}  ({len(funded)/max(n_days,1):.2f}/day)")
    print(f"  Funded win rate:    {(funded['pnl']>0).mean():.1%}")
    print(f"  Median signal ret:  {tr['ret_pct'].median():+.2f}%")
    print(f"  Avg signal ret:     {tr['ret_pct'].mean():+.2f}%")
    print(f"  Max drawdown:    {dd:.1f}%")
    print(f"  Start equity:    ${args.equity:,.2f}")
    print(f"  End equity:      ${eq[-1]:,.2f}")
    print(f"  Total return:    {(eq[-1]/args.equity - 1)*100:+,.0f}%")

    out_path = Path(args.out) if args.out else REPORTS_DIR / "backtest_trades.csv"
    tr.to_csv(out_path, index=False)
    print(f"\n  Trades saved: {out_path}")


if __name__ == "__main__":
    main()
