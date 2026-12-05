# Meridian Production Autonomy Blueprint (23/5 & 24/7) & Empirical Day-Trading / Scalping Research

> Prepared for Meridian v0.1.0 · Context: US 23/5 equities launch (Dec 6, 2026) alongside 23/5 CME futures and 24/7 crypto markets.

---

## Part 1: What Else Needs to Happen for Full Production Autonomy?

Meridian currently ships with the core execution state machine: SQLite WAL persistence, encrypted Web UI settings vault (`app_settings` + Fernet `.meridian.key`), dynamic ATR/Kelly sizing, monotonic trailing stops, walk-forward OOS lab, 7 broker adapters, and TradingView webhooks.

To run **unattended live capital 23/5 and 24/7** from a home Linux container, six architectural upgrades are required, ordered by priority:

### Priority 0 — Capital & Connectivity Safety (Must Have Before Live Orders)

1. **Replace Synthetic Tick Loop with Live Streaming Market Data + Stale-Feed Watchdog**
   - Current [`MarketDataHub`](../backend/meridian/market_data.py) generates deterministic GBM/regime bars in memory.
   - **Upgrade**: Add WebSocket stream ingesters (`Alpaca SIP/IEX`, `Kraken WebSocket v2` L1/L2, `IBKR / Databento / Tradovate` futures ticks) feeding a multi-timeframe bar aggregator (`5s` micro-bars, `1m`, `5m`, `15m`, `1h`).
   - **Watchdog**: Track `last_quote_age_ms` per symbol; automatically pause entries and reject stale signals if feed lag exceeds `2,500ms` (day trading/scalping) or `500ms` (order-flow scalping).

2. **23/5 Equities, 23/5 Futures, & 24/7 Crypto Session & Liquidity Regime Engine**
   - Starting **December 6, 2026**, Nasdaq, NYSE Arca, Cboe EDGX, MEMX, and 24X National Exchange expand US equities to **23/5 trading**:
     - **US Equities (23/5)**: Overnight `21:00–04:00 ET`, Pre-Market `04:00–09:30 ET`, Core RTH `09:30–16:00 ET` (Opening/Closing Crosses remain anchored here), Post-Market `16:00–20:00 ET`, Daily Maintenance Pause `20:00–21:00 ET`.
     - **CME Globex Futures (23/5)**: `18:00–17:00 ET` Sun–Fri, Maintenance Pause `17:00–18:00 ET`.
     - **Crypto Spot/Perps (24/7)**: Continuous trading with funding snapshots at `00:00`, `08:00`, `16:00 UTC` and thin weekend order books.
   - **Required Session Guardrails**:
     - **Spread-to-ATR Gate**: Overnight US equity spreads are routinely 3x–10x wider than RTH. Block market entries whenever `bid_ask_spread / ATR_1m > 0.15` or `spread_bps > max_spread_bps`.
     - **Strict Order Type Enforcement**: Use `LIMIT` or post-only orders exclusively outside `09:30–16:00 ET`; never cross thin overnight books with market orders.
     - **Session Transition & Order Expiry Cleanup**: Unfilled Nasdaq overnight orders automatically cancel at session boundaries; Meridian must re-sync open order state at `04:00 ET`, `09:30 ET`, `16:00 ET`, and `21:00 ET`, and detect exchange LULD/regulatory trading halts.

3. **Startup Broker Reconciliation & Server-Side Protective Brackets**
   - With Watchtower / systemd auto-updates restarting the container on pushes to `main`, Meridian **must** run `reconcile_broker_state()` on boot before enabling autonomous trading:
     - Fetch live broker positions and open orders; reconcile discrepancies against SQLite `positions` and `orders`.
   - **Native Bracket / OCO Orders**: Submit initial stop-loss and take-profit as server-side OCO/bracket orders at the broker (`Alpaca`, `Tradovate`, `IBKR`) whenever supported, rather than relying solely on local polling. If home power or ISP drops, broker-hosted stops still protect capital.

### Priority 1 — Alpha Self-Governance & Home Security

4. **Scheduled Walk-Forward Retraining + Shadow Canary + Edge-Decay Circuit Breaker**
   - Schedule [`WalkForwardLab`](../backend/meridian/lab/walk_forward.py) automatically (daily for 23/5 equities during `20:00–21:00 ET` pause; every 12h for 24/7 crypto).
   - Route newly promoted champions through a **24–48 hour Shadow/Paper Canary** comparing live simulated slippage against backtest expectations before scaling live capital.
   - Add rolling **CUSUM / Sharpe decay auto-demotion**: disable any strategy whose rolling 25-trade live expectancy falls more than `2σ` below OOS baseline.

5. **Out-of-Band Alerting & Home Network Hardening**
   - Dispatch async alerts to `MERIDIAN_ALERT_WEBHOOK_URL` (configurable in the **Settings & Vault** tab) on: kill-switch trip, broker disconnect, feed stale > 10s, daily drawdown > 50% of limit, and CI auto-update restarts.
   - Keep Meridian bound behind **Tailscale** or **Caddy/Nginx reverse proxy with HTTPS + HTTP Basic/OIDC auth** before exposing the Web UI or TradingView webhook endpoint outside LAN.

### Priority 2 — Execution Telemetry

6. **Implementation-Shortfall Feedback Loop**: Log `decision_price` vs `actual_fill_price` on every fill, track realized slippage per symbol and session (`RTH` vs `Overnight` vs `Weekend Crypto`), and feed actual realized costs dynamically back into `WalkForwardLab` backtests.

---

## Part 2: Empirical Research on Day Trading & Scalping Strategies

### The Transaction Cost Reality Check

Short-horizon scalping lives or dies on **turnover vs. spread + fees**:
- Empirical retail broker execution studies show effective all-in round-trip costs from bid-ask spreads and routing vary from **`0.07%` to `0.45%`** even with zero-commission equities; institutional NYSE studies put average all-in costs around **`0.26%`** per round trip.
- If a high-frequency mean-reversion or scalping signal earns `0.30%` gross per trade over 400 trades/year, `0.25%–0.30%` realized slippage compresses net edge to **zero**.
- **Rule**: High-turnover scalping (< 15m hold) must either **(a)** earn passive **maker rebates / zero spread crossing** via limit/post-only quotes, **(b)** operate on ultra-tight-tick futures (`ES`/`NQ`) or high-RVOL catalysts where impulse magnitude is `3x–8x` spread, or **(c)** gate strictly on relative volume and microstructure imbalance.

---

### Top 6 Research-Backed Strategies for Meridian

| # | Strategy | Empirical Evidence / Anchor Literature | Best Markets & Timeframe | Why It Survives Real Costs |
|---|----------|---------------------------------------|--------------------------|--------------------------|
| **1** | **5-Minute ORB on High Relative-Volume ("Stocks in Play")** | **Zarattini, Barbon & Aziz (2024)**, *Swiss Finance Institute Research Paper N°24-98*: backtested 7,000+ US stocks (2016–2023). Filtering to `Price > $5`, `14d ADV >= 1M`, `ATR > $0.50`, `RVOL >= 100%` (top 20 daily) produced **`41.6%` annualized return** and **`2.81` Sharpe** (vs `0.48` Sharpe unfiltered). `5m` ORB dramatically outperformed `15m/30m/60m`. Note: A Sept 2026 pre-registered futures study confirms *unfiltered* ORB fails on `ES`/`NQ` futures without catalyst/RVOL selection. | US Equities (`RTH 09:35 ET`), `1m–5m` bars | Trades only institutional catalyst days where directional drift overwhelms spread; tight initial stop (`10% * 14d ATR`) yields asymmetric `R:R`. |
| **2** | **Order Flow Imbalance (OFI) & Queue-Imbalance Scalping** | **Cont, Kukanov & Stoikov (2014)**, *Journal of Financial Econometrics* 12(1):47–88; **Gould & Bonart**: demonstrated a near-linear causal link between best-bid/best-ask order-book event imbalance ($\Delta V^b - \Delta V^a$) and short-horizon mid-price returns, with impact slope inversely proportional to top-of-book depth. | CME Futures (`ES`, `NQ`), Spot/Perp Crypto (`BTC-USD`, `ETH-USD`), `5s–1m` | Predicts next-tick pressure *before* price bars print; strongest on large-tick instruments (`ES`) where queue depth prevents rapid flickering. |
| **3** | **Regime-Gated Session-Anchored VWAP & Liquidity Sweep** | Institutional VWAP execution benchmarks + intraday mean-reversion studies: classic Bollinger/Z-score systems lose to turnover unless paired with **ADX/trend stand-down** and **wide Z-score bands** (`|Z| >= 2.0`) + small per-trade risk (`0.25%–0.50%` equity). | `SPY`, `QQQ`, `ES`, `NQ`, `BTC-USD`, `1m–5m` | Anchoring VWAP separately to `09:30 ET` (RTH), `21:00 ET` (23/5 Overnight), and `00:00 UTC` (Crypto) prevents stale multi-day drift bias. |
| **4** | **24/7 Crypto Perpetual Funding-Rate & Post-Cascade Reversion** | MDPI (*Mathematics* 2026) & Oct 2025 Crypto Liquidation Cascade microstructure studies: perpetual swaps represent ~**93%** of crypto futures volume; forced liquidation cascades create temporary `1%–4%` dislocations on `BTC`/`ETH`/`SOL` while funding spikes predict crowded positioning. | Crypto (`BTC-USD`, `ETH-USD`, `SOL-USD`), `1m–15m` | Entering via **passive maker limit orders** only *after* Open Interest drops and taker liquidation volume peaks captures mean reversion while earning maker fee tiers. |
| **5** | **23/5 Overnight-to-RTH Session Handover & Futures Lead/Lag** | Nasdaq / NYSE Arca / Morgan Lewis Dec 2026 `23/5` launch analysis: `21:00–04:00 ET` equity liquidity is fractionally thinner than CME `ES`/`NQ` (`18:00–17:00 ET` Globex). Thin overnight prints on `SPY`/`QQQ`/`NVDA` frequently overshoot fair value implied by `ES`/`NQ`. | `SPY`/`QQQ`/Mega-Cap vs `ES`/`NQ`, `1m–5m` | Uses deep `ES`/`NQ` pricing as truth anchor to fade thin `23/5` equity mispricings using limit orders only. |
| **6** | **Avellaneda-Stoikov Passive Market Making (with OFI Skew)** | **Avellaneda & Stoikov (2008)**; maker/taker microstructure literature: quotes reservation price $r = s - q \gamma \sigma^2 \tau$ around mid-price, skewing quotes by inventory $q$ and pulling quotes defensively when OFI signals toxic flow. | Crypto (`BTC-USD`, `ETH-USD`) on maker-rebate tiers (`Kraken` maker schedule) | Turns bid-ask spread and exchange maker rebates from a cost drag into primary PnL source. |

---

### Session-by-Strategy Activation Matrix

| Market Session (ET) | `5m ORB (RVOL)` | `OFI Micro-Scalp` | `Anchored VWAP Rev` | `Crypto Liq/Funding` | `23/5 Lead/Lag` |
|---------------------|-----------------|-------------------|---------------------|----------------------|-----------------|
| **US Open (`09:30–10:30 ET`)** | **ON (Primary)** | ON (`ES`/`NQ`) | OFF (Wait for range) | ON (24/7) | Handover flatten |
| **US Midday (`10:30–15:30 ET`)** | Trailing manage | **ON (Primary)** | **ON (Primary)** | ON (24/7) | OFF |
| **US Close (`15:30–16:00 ET`)** | Flatten EOD | ON (Tight risk) | OFF (MOC imbalance) | ON (24/7) | OFF |
| **Post-Market (`16:00–20:00 ET`)** | OFF | `ES`/`NQ` until `17:00` | Limit-Only (`spread < 0.1 ATR`) | ON (24/7) | Limit-Only |
| **US Maint Pause (`20:00–21:00 ET`)** | **HALTED (Equities)** | `ES`/`NQ` ON | **HALTED (Equities)** | ON (24/7) | **HALTED** |
| **23/5 Overnight (`21:00–04:00 ET`)** | OFF | `BTC`/`ETH` + `ES`/`NQ` | Limit-Only (Strict spread cap) | **ON (Primary)** | **ON (Limit-Only)** |
| **Weekend (`Fri 17:00–Sun 18:00 ET`)** | OFF | Crypto Only | Crypto Limit-Only | **ON (Wider vol gate)** | OFF |

---

### Recommended Next Implementation Phase for Meridian

1. **Session & Liquidity Gate (`backend/meridian/market_hours.py`)**: Enforce `RTH`, `EXTENDED`, `OVERNIGHT_23_5`, `MAINTENANCE_PAUSE`, and `CRYPTO_24_7` state checks + `spread_bps / ATR` vetoes before any strategy emits a live order.
2. **Live WebSocket Feeds**: Wire `Alpaca WS` (stocks/crypto), `Kraken WS v2` (L1/L2 book for real OFI), and `Tradovate / IBKR` ticks into `MarketDataHub`.
3. **New Strategy Modules**: Implement `OpeningRangeBreakoutStrategy` (5m RVOL > 2.0 "Stocks in Play"), `OrderFlowImbalanceStrategy` (Cont-Kukanov-Stoikov L1/L2 OFI), and `CryptoCascadeFundingStrategy` inside [`backend/meridian/strategies/`](../backend/meridian/strategies/implementations.py).
4. **Startup Reconciliation & Native OCO Brackets**: Reconcile SQLite vs broker state on every container restart and emit server-side protective stop/target brackets.
