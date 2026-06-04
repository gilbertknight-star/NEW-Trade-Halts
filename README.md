# LULD Halt Resumption Strategy

Clean, production-ready implementation of a LULD halt resumption trading strategy.

## Structure

```
halt-strategy/
├── config/settings.py      # ALL parameters — one place, no drift
├── pipeline/               # Nightly data collection (Polygon/Massive)
├── backtest/               # Backtest engine using same filters as live
├── live/                   # Live trading bot (IBKR)
├── analysis/               # Daily validator, reports, robustness
└── deploy/                 # Server setup scripts
```

## Quick Start

### 1. Set up credentials
```bash
cp .env.example .env
# Edit .env with your Massive API key and IBKR account
```

### 2. Ingest historical halt data
Drop your NASDAQ halt CSV into `data/raw/`, then:
```bash
python -m pipeline.scheduler --start 2025-06-01 --end 2026-06-04
```

### 3. Run the backtest
```bash
python -m backtest.run --start 2025-06-01 --end 2026-06-04 --equity 902.79
```

### 4. Start live trading (server)
```bash
bash deploy/setup.sh
systemctl enable --now halt-trader pipeline-nightly.timer
```

## Key Design Principles

- **Single filter source**: `backtest/filters.py` is shared by backtest AND live bot
- **Incremental pipeline**: only fetches new data, safe to interrupt
- **One config file**: all parameters in `config/settings.py`
- **No secrets in code**: everything via `.env`
