"""TradingView webhook receiver with HMAC-SHA256 / passphrase auth, replay protection, and risk routing."""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from typing import Any, Optional

from meridian.adapters.registry import AdapterRegistry
from meridian.config import Settings
from meridian.db import Database
from meridian.market_data import MarketDataHub
from meridian.models import Order, OrderRequest, OrderSide, OrderType, WebhookAlert
from meridian.risk.manager import RiskManager
from meridian.sentiment.engine import SentimentEngine


class WebhookAuthError(Exception):
    """Raised when webhook signature or passphrase fails validation."""


class WebhookDuplicateError(Exception):
    """Raised when a duplicate/replayed alert is received."""


class WebhookRiskError(Exception):
    """Raised when pre-trade risk check vetoes a webhook order."""


class TradingViewWebhookHandler:
    """Validates, deduplicates, risk-sizes, and routes TradingView alerts."""

    def __init__(
        self,
        settings: Settings,
        adapters: AdapterRegistry,
        market_data: MarketDataHub,
        risk_manager: RiskManager,
        sentiment: SentimentEngine,
        db: Optional[Database] = None,
    ) -> None:
        self.settings = settings
        self.adapters = adapters
        self.market_data = market_data
        self.risk = risk_manager
        self.sentiment = sentiment
        self.db = db
        self._seen_hashes: set[str] = set()
        self._seen_alert_ids: set[str] = set()
        self._memory_events: list[dict[str, Any]] = []

    def verify_auth(self, raw_body: bytes, signature_header: Optional[str], alert: WebhookAlert) -> None:
        secret = self.settings.webhook_secret
        if not secret:
            return

        if signature_header:
            sig_clean = signature_header.strip()
            if sig_clean.lower().startswith("sha256="):
                sig_clean = sig_clean[7:].strip()
            expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
            if hmac.compare_digest(sig_clean.lower(), expected.lower()):
                return

        if alert.passphrase and hmac.compare_digest(alert.passphrase, secret):
            return

        raise WebhookAuthError("Invalid TradingView webhook signature or passphrase")

    @staticmethod
    def normalize_action(action: str) -> str:
        act = action.strip().lower()
        if act in {"buy", "long", "enter_long"}:
            return "buy"
        if act in {"sell", "short", "enter_short"}:
            return "sell"
        if act in {"close", "exit", "flatten", "close_long", "close_short"}:
            return "close"
        raise ValueError(f"Unsupported TradingView action: {action}")

    def _is_duplicate(self, alert_id: Optional[str], payload_hash: str) -> bool:
        if self.db:
            return self.db.is_duplicate_webhook(alert_id, payload_hash)
        if alert_id and alert_id in self._seen_alert_ids:
            return True
        return payload_hash in self._seen_hashes

    def _record_event(
        self,
        event_id: str,
        alert: WebhookAlert,
        payload_hash: str,
        status: str,
        order_id: Optional[str],
        detail: str,
    ) -> None:
        payload = alert.model_dump(exclude={"passphrase"})
        if alert.alert_id:
            self._seen_alert_ids.add(alert.alert_id)
        self._seen_hashes.add(payload_hash)
        if self.db:
            self.db.save_webhook_event(
                event_id=event_id,
                alert_id=alert.alert_id,
                payload_hash=payload_hash,
                symbol=alert.symbol.upper(),
                action=alert.action.lower(),
                status=status,
                order_id=order_id,
                detail=detail,
                payload=payload,
            )
        else:
            self._memory_events.insert(
                0,
                {
                    "event_id": event_id,
                    "alert_id": alert.alert_id,
                    "payload_hash": payload_hash,
                    "symbol": alert.symbol.upper(),
                    "action": alert.action.lower(),
                    "status": status,
                    "order_id": order_id,
                    "detail": detail,
                    "payload": payload,
                },
            )

    def list_events(self, limit: int = 50) -> list[dict[str, Any]]:
        if self.db:
            return self.db.list_webhook_events(limit=limit)
        return self._memory_events[:limit]

    async def handle_alert(
        self,
        raw_body: bytes,
        signature_header: Optional[str] = None,
        kill_switch_active: bool = False,
    ) -> dict[str, Any]:
        payload_dict = json.loads(raw_body.decode("utf-8"))
        alert = WebhookAlert(**payload_dict)
        self.verify_auth(raw_body, signature_header, alert)

        payload_hash = hashlib.sha256(raw_body).hexdigest()
        event_id = f"tv-{uuid.uuid4().hex[:10]}"

        if self._is_duplicate(alert.alert_id, payload_hash):
            raise WebhookDuplicateError("Duplicate or replayed webhook alert")

        norm_action = self.normalize_action(alert.action)
        sym = alert.symbol.upper()
        adapter = self.adapters.get(alert.broker)

        if norm_action == "close":
            order = await adapter.close_position(sym, reason=f"tradingview:{alert.comment or 'close'}")
            order_id = order.order_id if order else None
            self._record_event(event_id, alert, payload_hash, "closed", order_id, f"Closed position for {sym}")
            return {
                "event_id": event_id,
                "status": "closed" if order else "no_open_position",
                "symbol": sym,
                "order": order.model_dump() if order else None,
            }

        side = OrderSide.BUY if norm_action == "buy" else OrderSide.SELL
        quote = self.market_data.get_quote(sym)
        ref_price = alert.price or (quote.last if quote else 100.0)
        cur_atr = quote.atr if quote else ref_price * 0.015
        asset_class = self.market_data.get_asset_class(sym)
        mult = self.market_data.get_contract_multiplier(sym)
        sent = self.sentiment.get_symbol_sentiment(sym)

        account = await adapter.get_account()
        positions = await adapter.get_positions()

        stop_loss = alert.stop_loss
        take_profit = alert.take_profit

        if alert.qty is not None and alert.qty > 0:
            qty = float(alert.qty)
            if stop_loss is None or take_profit is None:
                sizing = self.risk.size_position(
                    equity=account.equity,
                    entry_price=ref_price,
                    atr=cur_atr,
                    side=side,
                    contract_multiplier=mult,
                    asset_class=asset_class,
                    sentiment_score=sent,
                )
                stop_loss = stop_loss if stop_loss is not None else sizing.stop_loss
                take_profit = take_profit if take_profit is not None else sizing.take_profit
        else:
            sizing = self.risk.size_position(
                equity=account.equity,
                entry_price=ref_price,
                atr=cur_atr,
                side=side,
                contract_multiplier=mult,
                asset_class=asset_class,
                sentiment_score=sent,
            )
            qty = sizing.final_qty
            stop_loss = stop_loss if stop_loss is not None else sizing.stop_loss
            take_profit = take_profit if take_profit is not None else sizing.take_profit

        order_notional = qty * ref_price * mult
        risk_check = self.risk.check_pre_trade_risk(
            account=account,
            positions=positions,
            order_notional=order_notional,
            side=side,
            symbol=sym,
            kill_switch_active=kill_switch_active,
            sentiment_score=sent,
        )
        if not risk_check.allowed:
            self._record_event(event_id, alert, payload_hash, "vetoed", None, risk_check.reason)
            raise WebhookRiskError(risk_check.reason)

        order_type = OrderType(alert.order_type.lower())
        req = OrderRequest(
            symbol=sym,
            side=side,
            qty=qty,
            order_type=order_type,
            limit_price=alert.limit_price,
            stop_price=alert.stop_price,
            asset_class=asset_class,
            broker=adapter.adapter_id,
            strategy_id=alert.strategy_id or "tradingview",
            stop_loss=stop_loss,
            take_profit=take_profit,
            client_order_id=alert.alert_id,
            meta={"source": "tradingview", "comment": alert.comment or ""},
        )
        order: Order = await adapter.place_order(req)
        self._record_event(event_id, alert, payload_hash, "executed", order.order_id, f"Routed {side.value} {qty} {sym} to {adapter.adapter_id}")
        return {
            "event_id": event_id,
            "status": "executed",
            "symbol": sym,
            "order": order.model_dump(),
        }
