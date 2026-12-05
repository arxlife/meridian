# Meridian Autonomous Multi-Asset Trading System

Meridian is an institutional multi-asset autonomous trading workstation combining a Python FastAPI + `asyncio` + SQLite WAL + `numpy` quantitative backend with a React / TypeScript / Vite Vanilla CSS dark-slate terminal UI.

## Core Capabilities

- **6 Quantitative Industry Strategies**:
  - `momentum_breakout`: Donchian channel breakouts + EMA trend alignment + ADX filter
  - `mean_reversion_zscore`: Rolling Z-score + RSI + Bollinger `%B`
  - `vwap_microstructure`: Rolling VWAP ATR bands + volume-surge order-flow proxy
  - `dual_ema_macd_trend`: Fast/slow EMA trend separation + MACD histogram acceleration
  - `stat_arb_pairs`: OLS hedge ratio ($\beta$) spread mean-reversion
  - `options_vol_surface`: Realized vs implied volatility (VRP) + 30DTE Black-Scholes Greeks
- **Walk-Forward Out-of-Sample (OOS) Self-Improvement Lab**: Zero-leakage rolling IS/OOS splits with embargo bars, parameter grid search, WFE & gate checks, champion promotion, SQLite versioning, and one-click rollback.
- **Generalized Black-Scholes-Merton Engine**: Pure `numpy`/`math` pricing, 1st & 2nd order Greeks ($\Delta, \Gamma, \nu, \Theta, \rho$, Vanna, Charm, Volga), hybrid Newton-Raphson + bisection Implied Volatility solver, option chain generator with skew/smile, and portfolio Greeks aggregation.
- **Dynamic Risk Engine**: ATR-normalized position sizing, clamped fractional Kelly sizing, monotonic trailing stop-loss with breakeven ratchet, take-profit management, daily drawdown kill-switch, and sentiment veto.
- **News & Sentiment Engine**: Financial lexicon + negation/intensifier scoring, multi-asset symbol extraction, exponential time decay, and SQLite persistence.
- **7 Pluggable Execution Broker Adapters + TradingView Webhooks**:
  - `paper` (full stateful multi-asset simulator), `alpaca`, `kraken` (HMAC-SHA512), `ibkr`, `tradovate`, `ninjatrader` (ATI/OIF commands), `tastytrade`
  - `POST /api/webhooks/tradingview` with HMAC-SHA256 / passphrase verification and replay/duplicate protection
- **7 AI & CLI Harnesses**: `openrouter`, `vercel_ai_gateway`, `lm_studio`, `claude`, `codex`, `agy`, `hermes` (safe `asyncio.create_subprocess_exec`, never `shell=True`).

## Quick Start

```bash
cp .env.example .env
./start.sh               # Full UI + API on http://localhost:8000
./start.sh --dev         # Backend reload (:8000) + Vite HMR (:5173)
./start.sh --headless    # API-only autonomous mode (MERIDIAN_HEADLESS=1)
```

### Docker & Headless Profile

```bash
docker compose up --build -d
docker compose --profile headless up --build -d meridian-headless
```

### `meridian-cli`

```bash
./meridian-cli greeks price --spot 100 --strike 100 --dte 30 --rate 0.05 --vol 0.25 --type call
./meridian-cli greeks iv --price 3.0626 --spot 100 --strike 100 --dte 30 --rate 0.05 --type call
./meridian-cli strategies list
./meridian-cli lab run --strategy momentum_breakout --symbol SPY --local
./meridian-cli status
./meridian-cli adapters list
```

### Running Tests

```bash
.venv/bin/pytest -v
```
