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
- **Encrypted Web UI Settings Vault (Zero `.env` Needed)**: Configure broker credentials, AI keys, risk thresholds, TradingView webhook secrets, and arbitrary custom environment variables directly in the **Settings & Vault** tab (`GET/PUT /api/settings`). Secrets are encrypted at rest with Fernet (`data/.meridian.key`) inside SQLite (`app_settings`) and hot-reload adapters and AI harnesses immediately without restarting or editing `.env`.
- **7 AI & CLI Harnesses**: `openrouter`, `vercel_ai_gateway`, `lm_studio`, `claude`, `codex`, `agy`, `hermes` (safe `asyncio.create_subprocess_exec`, never `shell=True`).

## Quick Start (Zero `.env` Required)

```bash
./start.sh               # Full UI + API on http://localhost:8000
./start.sh --dev         # Backend reload (:8000) + Vite HMR (:5173)
./start.sh --headless    # API-only autonomous mode (MERIDIAN_HEADLESS=1)
```

Once running, open the **Settings & Vault** tab in the Web UI to add broker API keys, AI keys, risk parameters, or custom variables.

### Home Container Auto-Update (CI/CD)

Every push to `main` triggers [`.github/workflows/ci-cd.yml`](.github/workflows/ci-cd.yml) to run `pytest`, build the frontend, and publish multi-arch container images (`linux/amd64`, `linux/arm64`) to `ghcr.io/arxlife/meridian:latest`.

**Option A — Docker Container + Watchtower (`nicholas-fedor/watchtower`, Docker 29+ compatible, auto-pulls every 2 minutes):**

```bash
docker compose -f docker-compose.prod.yml pull
docker compose -f docker-compose.prod.yml up -d
# Verify Watchtower polling logs:
docker logs -f meridian-watchtower
# Or headless autonomous mode:
docker compose -f docker-compose.prod.yml --profile headless up -d
```

**Option B — Native Linux / Proxmox LXC (`systemd` + Auto-Rollback):**

```bash
sudo ./scripts/install-systemd.sh
```

This installs `meridian.service` and `meridian-updater.timer` (running [`scripts/auto-update.sh`](scripts/auto-update.sh) every 2 minutes with `flock` locking, incremental dependency/frontend rebuilds, `/api/health` verification, and automatic `git reset` rollback if an update fails health checks).

### Local Docker Build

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

### Architecture & Strategy Research

See [`docs/AUTONOMY_AND_STRATEGY_RESEARCH.md`](docs/AUTONOMY_AND_STRATEGY_RESEARCH.md) for the full 23/5 equities & 24/7 crypto autonomy roadmap and empirical day-trading / scalping strategy research.

### Running Tests

```bash
.venv/bin/pytest -v
```

