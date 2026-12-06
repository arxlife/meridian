"""Encrypted SQLite credential & variable vault backed by Fernet (zero .env management)."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from cryptography.fernet import Fernet, InvalidToken

from meridian.db import Database


_VALID_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_MASK_PREFIX = "••••"


@dataclass(frozen=True)
class VariableSpec:
    key: str
    label: str
    category: str  # "core" | "risk" | "brokers" | "ai" | "notifications" | "custom"
    is_secret: bool = False
    default: str = ""
    input_type: str = "text"  # "text" | "password" | "number" | "boolean" | "select"
    options: tuple[str, ...] = ()
    description: str = ""


KNOWN_VARIABLES: tuple[VariableSpec, ...] = (
    # --- Core Engine ---
    VariableSpec("MERIDIAN_DEFAULT_BROKER", "Active Default Broker", "core", False, "paper", "select", ("paper", "alpaca", "kraken", "ibkr", "tradovate", "ninjatrader", "tastytrade"), "Default execution broker adapter on startup."),
    VariableSpec("MERIDIAN_AUTONOMOUS", "Autonomous Mode on Boot", "core", False, "0", "boolean", ("0", "1"), "Start autonomous trading loop automatically."),
    VariableSpec("MERIDIAN_TICK_INTERVAL", "Engine Tick Interval (sec)", "core", False, "1.5", "number", (), "Background market/risk step interval in seconds."),
    VariableSpec("MERIDIAN_BAR_TIMEFRAME", "Live/Sim Forming Bar Timeframe", "core", False, "1h", "select", ("1m", "5m", "15m", "1h", "4h", "1d"), "Candle interval mutated in real time before opening a new bar."),
    VariableSpec("MERIDIAN_SIM_TIME_SCALE", "Simulated Clock Speed Multiplier", "core", False, "1.0", "number", (), "1.0 = real-time candles; higher values speed up simulated candle rollovers (e.g. 60 = 1m bar/sec)."),
    VariableSpec("MERIDIAN_INITIAL_CAPITAL", "Initial Paper Capital ($)", "core", False, "1000.0", "number", (), "Starting equity for fresh paper accounts ($1,000 small-account default)."),
    VariableSpec("MERIDIAN_MARKET_DATA_MODE", "Paper Market Data Feed", "core", False, "live", "select", ("live", "simulated"), "Use live real-world quotes (Yahoo/Kraken/Alpaca) or offline synthetic simulation."),
    VariableSpec("MERIDIAN_LIVE_POLL_INTERVAL", "Live Quote Refresh Interval (sec)", "core", False, "12.0", "number", (), "Minimum seconds between real-time quote refreshes across equities, futures, FX, and crypto."),
    VariableSpec("MERIDIAN_RECONCILE_ON_STARTUP", "Re-Adopt Orphan Positions on Startup", "core", False, "1", "boolean", ("0", "1"), "Automatically reconcile broker positions/stops against SQLite & prior signals at boot."),
    VariableSpec("MERIDIAN_REVIEW_SCHEDULE_ENABLED", "Scheduled Strategy Reviews Enabled", "core", False, "1", "boolean", ("0", "1"), "Periodically snapshot and rank all strategies based on rolling trade performance."),
    VariableSpec("MERIDIAN_REVIEW_INTERVAL_HOURS", "Strategy Review Cadence (hours)", "core", False, "24", "select", ("6", "24", "72", "168"), "Hours between automated multi-strategy performance scorecards."),
    VariableSpec("MERIDIAN_REVIEW_AUTO_APPLY", "Auto-Pause Underperforming Strategies", "core", False, "0", "boolean", ("0", "1"), "Allow scheduled reviews to automatically pause chronic negative-expectancy strategies."),
    VariableSpec("MERIDIAN_WEBHOOK_SECRET", "TradingView Webhook Secret", "core", True, "", "password", (), "HMAC-SHA256 / passphrase secret protecting /api/webhooks/tradingview."),
    VariableSpec("MERIDIAN_AUTH_PASSWORD", "Operator Dashboard Password", "core", True, "", "password", (), "Optional Web UI / API login password (leave blank to disable authentication)."),
    VariableSpec("MERIDIAN_AUTH_TOKEN", "Operator API Bearer Token", "core", True, "", "password", (), "Optional static Bearer token for API, CLI, and WebSocket clients (leave blank to disable)."),
    VariableSpec("MERIDIAN_AI_HARNESS", "Default AI / CLI Harness", "core", False, "openrouter", "select", ("openrouter", "vercel_ai_gateway", "lm_studio", "claude", "codex", "agy", "hermes"), "Primary AI model or CLI harness."),
    VariableSpec("MERIDIAN_SHADOW_TRACKING", "Shadow Trade Tracking", "core", False, "1", "boolean", ("0", "1"), "Track blocked or skipped signals in a virtual shadow ledger to evaluate missed-edge quality."),
    VariableSpec("MERIDIAN_WS_STREAMING", "WebSocket Real-Time Streaming", "core", False, "1", "boolean", ("0", "1"), "Enable real-time WebSocket quote streaming when supported instead of polling only."),
    VariableSpec("MERIDIAN_MAX_QUOTE_AGE_SEC", "Max Quote Staleness (sec)", "core", False, "90.0", "number", (), "Reject autonomous entries when the latest live quote age exceeds this many seconds."),
    VariableSpec("MERIDIAN_SMART_LIMIT_EXEC", "Smart Limit Execution", "core", False, "1", "boolean", ("0", "1"), "Use spread-aware marketable limit orders instead of blind market orders when appropriate."),
    VariableSpec("MERIDIAN_LIVE_NEWS_ENABLED", "Live News Feed Ingestion", "core", False, "1", "boolean", ("0", "1"), "Fetch real-time market and symbol headlines for sentiment and catalyst monitoring."),
    VariableSpec("MERIDIAN_AI_CATALYST_VETO", "AI Catalyst Entry Veto", "core", False, "0", "boolean", ("0", "1"), "Consult configured AI harness to veto new entries ahead of adverse breaking catalysts."),

    # --- Notifications & Out-of-Band Alerts ---
    VariableSpec("MERIDIAN_NOTIFICATIONS_ENABLED", "Enable Critical Alert Notifications", "notifications", False, "1", "boolean", ("0", "1"), "Dispatch kill-switch, big win/loss, drawdown, orphan adoption, and review alerts."),
    VariableSpec("TELEGRAM_BOT_TOKEN", "Telegram Bot Token", "notifications", True, "", "password", (), "Telegram BotFather token (e.g. 123456:ABC-DEF...)."),
    VariableSpec("TELEGRAM_CHAT_ID", "Telegram Chat / Channel ID", "notifications", False, "", "text", (), "Target Telegram chat_id or channel ID receiving Meridian alerts."),
    VariableSpec("DISCORD_WEBHOOK_URL", "Discord Webhook URL", "notifications", True, "", "password", (), "Discord channel webhook URL for formatted alert embeds."),
    VariableSpec("SLACK_WEBHOOK_URL", "Slack Incoming Webhook URL", "notifications", True, "", "password", (), "Slack incoming webhook URL for Meridian notifications."),
    VariableSpec("NTFY_TOPIC_URL", "ntfy Topic URL", "notifications", False, "", "text", (), "Self-hosted or ntfy.sh topic endpoint (e.g. https://ntfy.sh/meridian-alerts)."),
    VariableSpec("NTFY_TOKEN", "ntfy Bearer Token (Optional)", "notifications", True, "", "password", (), "Optional ntfy auth token for protected topics."),
    VariableSpec("MERIDIAN_ALERT_WEBHOOK_URL", "Custom JSON Alert Webhook URL", "notifications", True, "", "password", (), "Custom HTTP endpoint receiving signed JSON event webhooks."),
    VariableSpec("MERIDIAN_ALERT_WEBHOOK_SECRET", "Custom Alert Webhook HMAC Secret", "notifications", True, "", "password", (), "Optional HMAC-SHA256 signing secret sent via X-Meridian-Signature."),
    VariableSpec("MERIDIAN_NOTIFY_BIG_WIN_USD", "Big Win Alert Threshold ($)", "notifications", False, "20.0", "number", (), "Send notification when realized net PnL reaches or exceeds this USD amount."),
    VariableSpec("MERIDIAN_NOTIFY_BIG_LOSS_USD", "Big Loss Alert Threshold ($)", "notifications", False, "15.0", "number", (), "Send notification when realized net loss reaches or exceeds this USD amount."),
    VariableSpec("MERIDIAN_NOTIFY_DRAWDOWN_WARN_PCT", "Drawdown Warning Threshold (fraction)", "notifications", False, "0.025", "number", (), "Alert when account drawdown crosses this fraction (0.025 = 2.5%)."),

    # --- Risk Management ---
    VariableSpec("MERIDIAN_RISK_PER_TRADE_PCT", "Risk Per Trade (fraction)", "risk", False, "0.015", "number", (), "Fraction of equity risked per trade stop distance (0.015 = $15 on $1,000)."),
    VariableSpec("MERIDIAN_KELLY_FRACTION", "Kelly Multiplier", "risk", False, "0.25", "number", (), "Fractional Kelly scaling factor (0.25 = quarter Kelly)."),
    VariableSpec("MERIDIAN_MAX_KELLY_CAP", "Max Kelly Allocation Cap", "risk", False, "0.10", "number", (), "Hard cap on fractional Kelly notional allocation per trade."),
    VariableSpec("MERIDIAN_ATR_SL_MULT", "Initial Stop-Loss ATR Multiplier", "risk", False, "2.2", "number", (), "Base ATR multiple for volatility-aware initial stop-loss placement."),
    VariableSpec("MERIDIAN_ATR_TP_MULT", "Take-Profit ATR Multiplier", "risk", False, "4.0", "number", (), "Base ATR multiple for runner take-profit target."),
    VariableSpec("MERIDIAN_PARTIAL_TP_R", "Partial Take-Profit Trigger (R-multiple)", "risk", False, "1.15", "number", (), "R-multiple at which partial scale-out triggers and stop locks at profit."),
    VariableSpec("MERIDIAN_PARTIAL_TP_FRACTION", "Partial Take-Profit Scale-Out Fraction", "risk", False, "0.60", "number", (), "Fraction of position closed at TP1 (e.g. 0.60 = 60%)."),
    VariableSpec("MERIDIAN_BREAKEVEN_TRIGGER_R", "Breakeven Trigger (R-multiple)", "risk", False, "1.0", "number", (), "Move SL to entry+fee buffer once unrealized profit reaches this R multiple."),
    VariableSpec("MERIDIAN_TRAILING_ATR_MULT", "Trailing Stop ATR Multiplier", "risk", False, "1.65", "number", (), "Base ATR distance for profit-zone Chandelier trailing stop with retracement cushion."),
    VariableSpec("MERIDIAN_STALE_TRADE_BARS", "Stale Trade Time-Stop Bars", "risk", False, "20", "number", (), "Close non-advancing trades (<0.25R) after this many bars without TP1."),
    VariableSpec("MERIDIAN_DYNAMIC_STOPS", "Dynamic Multi-Phase Trailing Stops", "risk", False, "1", "boolean", ("0", "1"), "Adapt initial & trailing stops to volatility expansion, time-decay, profit tiers, and momentum exhaustion."),
    VariableSpec("MERIDIAN_ALLOW_FRACTIONAL_EQUITIES", "Fractional Equity Share Sizing", "risk", False, "1", "boolean", ("0", "1"), "Allow sub-1 share sizing on equities/ETFs so small accounts can size SPY/NVDA/AAPL with fixed dollar risk."),
    VariableSpec("MERIDIAN_MAX_DAILY_DRAWDOWN_PCT", "Daily Drawdown Kill-Switch", "risk", False, "0.04", "number", (), "Halt autonomous trading if daily drawdown hits threshold (0.04 = 4% = $40 on $1k)."),
    VariableSpec("MERIDIAN_MAX_GROSS_LEVERAGE", "Max Gross Leverage", "risk", False, "1.5", "number", (), "Maximum gross portfolio exposure / equity."),
    VariableSpec("MERIDIAN_MAX_OPEN_POSITIONS", "Max Open Positions", "risk", False, "4", "number", (), "Maximum concurrent open positions."),
    VariableSpec("MERIDIAN_MAX_SYMBOL_EXPOSURE_PCT", "Max Single-Symbol Exposure", "risk", False, "0.30", "number", (), "Maximum portfolio allocation per single symbol (0.30 = 30%)."),
    VariableSpec("MERIDIAN_MAX_PORTFOLIO_HEAT_PCT", "Max Concurrent Portfolio Heat", "risk", False, "0.045", "number", (), "Maximum total open stop-loss dollar risk across all un-locked positions (0.045 = 4.5%)."),
    VariableSpec("MERIDIAN_MAX_CORRELATED_POSITIONS", "Max Correlated Same-Side Positions", "risk", False, "2", "number", (), "Maximum open positions in the same asset class and direction."),
    VariableSpec("MERIDIAN_MIN_ORDER_NOTIONAL", "Minimum Order Notional ($)", "risk", False, "15.0", "number", (), "Minimum notional dollar size per trade for small accounts."),
    VariableSpec("MERIDIAN_SENTIMENT_VETO_THRESHOLD", "Sentiment Veto Threshold", "risk", False, "-0.75", "number", (), "Block long entries when symbol sentiment falls below this score."),
    VariableSpec("MERIDIAN_MTF_ALIGNMENT", "Multi-Timeframe Alignment", "risk", False, "1", "boolean", ("0", "1"), "Score and adjust entries based on higher-timeframe trend alignment."),
    VariableSpec("MERIDIAN_MTF_STRICT", "Strict MTF Trend Filter", "risk", False, "0", "boolean", ("0", "1"), "Block counter-trend entries that disagree with the higher-timeframe trend bias."),
    VariableSpec("MERIDIAN_CORRELATION_GUARD", "Correlation Concentration Guard", "risk", False, "1", "boolean", ("0", "1"), "Guard against adding new positions highly correlated with existing open exposure."),
    VariableSpec("MERIDIAN_MAX_PAIRWISE_CORR", "Max Pairwise Return Correlation", "risk", False, "0.80", "number", (), "Maximum allowed absolute return correlation between a candidate symbol and open positions."),
    VariableSpec("MERIDIAN_PYRAMIDING_ENABLED", "Winner Pyramiding Enabled", "risk", False, "1", "boolean", ("0", "1"), "Allow scaling into profitable open positions during strong trend continuation."),
    VariableSpec("MERIDIAN_MAX_PYRAMID_ADDS", "Max Pyramid Adds Per Position", "risk", False, "1", "number", (), "Maximum number of scale-in add-on entries permitted per open position."),
    VariableSpec("MERIDIAN_EQUITY_SESSION_GUARD", "Equity Session Timing Guard", "risk", False, "1", "boolean", ("0", "1"), "Guard equity entries against illiquid open/close windows and non-regular session gaps."),
    VariableSpec("MERIDIAN_COST_EDGE_MAX_PCT", "Max Cost-to-Edge Ratio", "risk", False, "0.22", "number", (), "Reject entries whose estimated spread, slippage, and fees exceed this fraction of expected target profit."),
    VariableSpec("MERIDIAN_ACCOUNT_TYPE", "Account Settlement / Margin Type", "risk", False, "margin", "select", ("cash", "margin"), "margin uses margin buying power with unlimited day trades at all account sizes; cash enforces T+1 settled cash (GFV guard)."),
    VariableSpec("MERIDIAN_GFV_GUARD", "Cash Account T+1 GFV Guard", "risk", False, "1", "boolean", ("0", "1"), "Prevent Good Faith Violations by blocking buys exceeding settled cash."),
    VariableSpec("MERIDIAN_CRYPTO_ALLOW_SHORT", "Allow Crypto Margin Shorts", "risk", False, "0", "boolean", ("0", "1"), "Keep off (0) on spot-only accounts; enable (1) only with Kraken margin."),
    VariableSpec("MERIDIAN_CRYPTO_MAKER_LIMIT", "Prefer Crypto Maker Limit Entries", "risk", False, "1", "boolean", ("0", "1"), "Route passive bid/ask limit entries to reduce crypto taker fees."),
    VariableSpec("MERIDIAN_FUTURES_INTRADAY_ONLY", "Futures Intraday Margin + EOD Flatten", "risk", False, "1", "boolean", ("0", "1"), "Use intraday futures margins and auto-flatten before 17:00 ET if under overnight margin."),
    VariableSpec("MERIDIAN_FUTURES_MAX_MARGIN_PCT", "Max Futures Margin Utilization", "risk", False, "0.40", "number", (), "Max fraction of equity allocated to initial/intraday futures margin per position."),
    VariableSpec("MERIDIAN_FUTURES_FLATTEN_MINS", "CME EOD Auto-Flatten Minutes", "risk", False, "15", "number", (), "Auto-flatten intraday futures positions this many minutes before 17:00 ET halt."),
    VariableSpec("MERIDIAN_OPTIONS_AUTO_CONTRACTS", "Auto-Route Real Options Contracts", "risk", False, "0", "boolean", ("0", "1"), "Route OptionsVolSurface signals to real OCC contracts or vertical debit spreads."),
    VariableSpec("MERIDIAN_OPTIONS_MIN_DTE", "Options Minimum DTE (Days)", "risk", False, "14", "number", (), "Minimum days to expiration for autonomous option contract selection."),
    VariableSpec("MERIDIAN_OPTIONS_MAX_DTE", "Options Maximum DTE (Days)", "risk", False, "45", "number", (), "Maximum days to expiration for autonomous option contract selection."),
    VariableSpec("MERIDIAN_OPTIONS_EXIT_DTE", "Options Pin-Risk Auto-Exit DTE", "risk", False, "2", "number", (), "Automatically close open option contracts at or below this DTE to prevent assignment."),
    VariableSpec("MERIDIAN_OPTIONS_MAX_SPREAD_PCT", "Options Max Bid-Ask Spread Fraction", "risk", False, "0.12", "number", (), "Skip illiquid options whose spread exceeds this fraction of midpoint."),
    VariableSpec("MERIDIAN_OPTIONS_MIN_OI", "Options Minimum Open Interest", "risk", False, "100", "number", (), "Minimum contract open interest required for automated selection."),
    VariableSpec("MERIDIAN_OPTIONS_VERTICAL_SPREADS", "Prefer Vertical Spreads on Small Accounts", "risk", False, "1", "boolean", ("0", "1"), "Fall back to defined-risk debit vertical spreads when single-leg contracts exceed cap."),

    # --- Broker Credentials ---
    VariableSpec("APCA_API_KEY_ID", "Alpaca API Key ID", "brokers", False, "", "text", (), "Alpaca Markets API Key ID."),
    VariableSpec("APCA_API_SECRET_KEY", "Alpaca API Secret Key", "brokers", True, "", "password", (), "Alpaca Markets API Secret Key."),
    VariableSpec("APCA_API_BASE_URL", "Alpaca Base URL", "brokers", False, "https://paper-api.alpaca.markets", "text", (), "Use paper-api.alpaca.markets or api.alpaca.markets."),

    VariableSpec("KRAKEN_API_KEY", "Kraken API Key", "brokers", False, "", "text", (), "Kraken Spot/Margin API Key."),
    VariableSpec("KRAKEN_API_SECRET", "Kraken API Private Secret (b64)", "brokers", True, "", "password", (), "Kraken base64 private key for HMAC-SHA512 request signing."),

    VariableSpec("IBKR_BASE_URL", "IBKR Client Portal URL", "brokers", False, "https://localhost:5000/v1/api", "text", (), "IBKR Client Portal Gateway REST URL."),
    VariableSpec("IBKR_ACCOUNT_ID", "IBKR Account ID", "brokers", False, "", "text", (), "Interactive Brokers account identifier."),
    VariableSpec("IBKR_TWS_HOST", "IBKR TWS / Gateway Host", "brokers", False, "127.0.0.1", "text", (), "TWS or IB Gateway socket host."),
    VariableSpec("IBKR_TWS_PORT", "IBKR TWS / Gateway Port", "brokers", False, "7497", "number", (), "7497 paper / 7496 live."),

    VariableSpec("TRADOVATE_USERNAME", "Tradovate Username", "brokers", False, "", "text", (), "Tradovate account login username."),
    VariableSpec("TRADOVATE_PASSWORD", "Tradovate Password", "brokers", True, "", "password", (), "Tradovate account login password."),
    VariableSpec("TRADOVATE_CID", "Tradovate Client ID (CID)", "brokers", False, "", "text", (), "Tradovate API client ID."),
    VariableSpec("TRADOVATE_SECRET", "Tradovate API Secret", "brokers", True, "", "password", (), "Tradovate API secret."),
    VariableSpec("TRADOVATE_ENV", "Tradovate Environment", "brokers", False, "demo", "select", ("demo", "live"), "demo or live Tradovate endpoint."),

    VariableSpec("NINJATRADER_BRIDGE_URL", "NinjaTrader ATI Bridge URL", "brokers", False, "", "text", (), "HTTP bridge endpoint relaying OIF commands to NT8."),
    VariableSpec("NINJATRADER_ACCOUNT", "NinjaTrader Account Name", "brokers", False, "Sim101", "text", (), "Target NinjaTrader account (e.g. Sim101)."),
    VariableSpec("NINJATRADER_ATI_HOST", "NinjaTrader ATI Host", "brokers", False, "127.0.0.1", "text", (), "NinjaTrader 8 Automated Trading Interface host."),
    VariableSpec("NINJATRADER_ATI_PORT", "NinjaTrader ATI Port", "brokers", False, "36973", "number", (), "Default NinjaTrader 8 ATI port 36973."),

    VariableSpec("TASTYTRADE_USERNAME", "TastyTrade Username", "brokers", False, "", "text", (), "TastyTrade login username."),
    VariableSpec("TASTYTRADE_PASSWORD", "TastyTrade Password", "brokers", True, "", "password", (), "TastyTrade password."),
    VariableSpec("TASTYTRADE_ACCOUNT", "TastyTrade Account Number", "brokers", False, "", "text", (), "TastyTrade account identifier."),
    VariableSpec("TASTYTRADE_ENV", "TastyTrade Environment", "brokers", False, "sandbox", "select", ("sandbox", "live"), "sandbox (cert) or live TastyTrade API."),

    # --- AI & CLI Harnesses ---
    VariableSpec("OPENROUTER_API_KEY", "OpenRouter API Key", "ai", True, "", "password", (), "Bearer API key for openrouter.ai."),
    VariableSpec("OPENROUTER_MODEL", "OpenRouter Default Model", "ai", False, "anthropic/claude-3.5-sonnet", "text", (), "Model slug on OpenRouter."),
    VariableSpec("AI_GATEWAY_API_KEY", "Vercel AI Gateway API Key", "ai", True, "", "password", (), "API key for Vercel AI Gateway."),
    VariableSpec("VERCEL_AI_GATEWAY_URL", "Vercel AI Gateway URL", "ai", False, "https://ai-gateway.vercel.sh/v1", "text", (), "OpenAI-compatible gateway URL."),
    VariableSpec("VERCEL_AI_MODEL", "Vercel AI Default Model", "ai", False, "openai/gpt-4o-mini", "text", (), "Default model identifier for Vercel AI Gateway."),
    VariableSpec("LM_STUDIO_BASE_URL", "LM Studio Base URL", "ai", False, "http://localhost:1234/v1", "text", (), "Local LM Studio OpenAI-compatible URL."),
    VariableSpec("LM_STUDIO_MODEL", "LM Studio Model", "ai", False, "local-model", "text", (), "Loaded local model name in LM Studio."),
    VariableSpec("LM_STUDIO_API_KEY", "LM Studio API Key", "ai", True, "lm-studio", "password", (), "Optional API key if LM Studio auth is enabled."),
    VariableSpec("CLAUDE_CLI_BIN", "Claude CLI Binary", "ai", False, "claude", "text", (), "Executable name or full path for Claude Code CLI."),
    VariableSpec("CODEX_CLI_BIN", "Codex CLI Binary", "ai", False, "codex", "text", (), "Executable name or full path for OpenAI Codex CLI."),
    VariableSpec("AGY_CLI_BIN", "Antigravity CLI Binary", "ai", False, "agy", "text", (), "Executable name or full path for agy CLI."),
    VariableSpec("HERMES_CLI_BIN", "Hermes CLI Binary", "ai", False, "hermes", "text", (), "Executable name or full path for hermes CLI."),
)

KNOWN_SPEC_MAP: dict[str, VariableSpec] = {spec.key: spec for spec in KNOWN_VARIABLES}


def mask_secret(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 6:
        return _MASK_PREFIX
    return f"{_MASK_PREFIX}{value[-4:]}"


def is_valid_key(key: str) -> bool:
    return bool(_VALID_KEY_RE.match(key.strip()))


class SettingsVault:
    """Fernet-encrypted SQLite variable store layered over os.environ (without mutating os.environ)."""

    def __init__(self, db: Database, data_dir: Path) -> None:
        self.db = db
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.key_file = self.data_dir / ".meridian.key"
        self._fernet = self._init_fernet()

    def _init_fernet(self) -> Fernet:
        env_key = os.getenv("MERIDIAN_VAULT_KEY", "").strip()
        if env_key:
            return Fernet(env_key.encode("utf-8"))

        if self.key_file.is_file():
            raw_key = self.key_file.read_bytes().strip()
            try:
                os.chmod(self.key_file, 0o600)
            except OSError:
                pass
            return Fernet(raw_key)

        generated = Fernet.generate_key()
        self.key_file.write_bytes(generated)
        try:
            os.chmod(self.key_file, 0o600)
        except OSError:
            pass
        return Fernet(generated)

    def _encrypt(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("utf-8")

    def _decrypt(self, ciphertext: str) -> str:
        try:
            return self._fernet.decrypt(ciphertext.encode("utf-8")).decode("utf-8")
        except (InvalidToken, Exception):
            # Fallback if stored plaintext previously or invalid token
            return ""

    def has_vault_key(self, key: str) -> bool:
        return self.db.get_app_setting(key.strip()) is not None

    def get_value(self, key: str, default: Optional[str] = None) -> Optional[str]:
        row = self.db.get_app_setting(key.strip())
        if row is not None:
            raw = row["value"]
            return self._decrypt(raw) if row["is_secret"] else raw
        env_val = os.getenv(key)
        if env_val is not None and env_val != "":
            return env_val
        spec = KNOWN_SPEC_MAP.get(key)
        if default is not None:
            return default
        return spec.default if spec else None

    def get_str(self, key: str, default: str = "") -> str:
        val = self.get_value(key, default)
        return val if val is not None else default

    def resolved_env_map(self) -> dict[str, str]:
        """Return merged os.environ + decrypted vault variables for CLI subprocesses."""
        merged = dict(os.environ)
        for row in self.db.list_app_settings():
            val = self._decrypt(row["value"]) if row["is_secret"] else row["value"]
            if val != "":
                merged[row["key"]] = val
        return merged

    def set_var(
        self,
        key: str,
        value: str,
        is_secret: Optional[bool] = None,
        category: Optional[str] = None,
        description: Optional[str] = None,
    ) -> bool:
        clean_key = key.strip()
        if not is_valid_key(clean_key):
            raise ValueError(f"Invalid variable name '{key}': must match ^[A-Za-z_][A-Za-z0-9_]*$")

        # Never overwrite an existing secret with its masked display placeholder
        if value.startswith(_MASK_PREFIX):
            return False

        spec = KNOWN_SPEC_MAP.get(clean_key)
        existing = self.db.get_app_setting(clean_key)

        resolved_secret = (
            bool(is_secret)
            if is_secret is not None
            else (spec.is_secret if spec else (existing["is_secret"] if existing else False))
        )
        resolved_cat = category or (spec.category if spec else (existing["category"] if existing else "custom"))
        resolved_desc = (
            description
            if description is not None
            else (spec.description if spec else (existing["description"] if existing else ""))
        )

        stored_val = self._encrypt(value) if resolved_secret else value
        self.db.upsert_app_setting(
            key=clean_key,
            value=stored_val,
            is_secret=resolved_secret,
            category=resolved_cat,
            description=resolved_desc,
        )
        return True

    def set_many(self, updates: list[dict[str, Any]]) -> int:
        changed = 0
        for item in updates:
            key = str(item.get("key", "")).strip()
            value = str(item.get("value", ""))
            if not key:
                continue
            did_write = self.set_var(
                key=key,
                value=value,
                is_secret=item.get("is_secret"),
                category=item.get("category"),
                description=item.get("description"),
            )
            if did_write:
                changed += 1
        return changed

    def delete_var(self, key: str) -> bool:
        return self.db.delete_app_setting(key.strip())

    def list_masked(self) -> list[dict[str, Any]]:
        rows_by_key = {r["key"]: r for r in self.db.list_app_settings()}
        out: list[dict[str, Any]] = []

        for spec in KNOWN_VARIABLES:
            row = rows_by_key.pop(spec.key, None)
            env_val = os.getenv(spec.key, "")
            if row is not None:
                plain = self._decrypt(row["value"]) if row["is_secret"] else row["value"]
                source = "vault"
                updated_at = row["updated_at"]
            elif env_val != "":
                plain = env_val
                source = "env"
                updated_at = None
            elif spec.default != "":
                plain = spec.default
                source = "default"
                updated_at = None
            else:
                plain = ""
                source = "unset"
                updated_at = None

            out.append(
                {
                    "key": spec.key,
                    "label": spec.label,
                    "category": spec.category,
                    "is_secret": spec.is_secret,
                    "value": mask_secret(plain) if spec.is_secret else plain,
                    "configured": bool(plain),
                    "source": source,
                    "input_type": spec.input_type,
                    "options": list(spec.options),
                    "description": spec.description,
                    "default": "" if spec.is_secret else spec.default,
                    "is_custom": False,
                    "updated_at": updated_at,
                }
            )

        # Include arbitrary custom variables added through Web UI
        for key, row in sorted(rows_by_key.items()):
            plain = self._decrypt(row["value"]) if row["is_secret"] else row["value"]
            out.append(
                {
                    "key": key,
                    "label": key,
                    "category": row["category"] or "custom",
                    "is_secret": row["is_secret"],
                    "value": mask_secret(plain) if row["is_secret"] else plain,
                    "configured": bool(plain),
                    "source": "vault",
                    "input_type": "password" if row["is_secret"] else "text",
                    "options": [],
                    "description": row["description"] or "Custom environment variable",
                    "default": "",
                    "is_custom": True,
                    "updated_at": row["updated_at"],
                }
            )

        return out
