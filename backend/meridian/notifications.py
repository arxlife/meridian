"""Multi-channel notification dispatcher (Telegram, Discord, Slack, ntfy, signed Webhook) with cooldowns and SQLite audit history."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

import httpx
from pydantic import BaseModel, Field

from meridian.config import Settings
from meridian.db import Database
from meridian.secrets import SettingsVault


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class NotificationConfig(BaseModel):
    enabled: bool = True
    notify_big_win_usd: float = Field(default=20.0, ge=0.0)
    notify_big_loss_usd: float = Field(default=15.0, ge=0.0)
    notify_drawdown_warn_pct: float = Field(default=0.025, ge=0.001, le=0.50)
    notify_kill_switch: bool = True
    notify_reconciliation: bool = True
    notify_strategy_changes: bool = True
    notify_scheduled_reviews: bool = True
    cooldown_sec: float = Field(default=60.0, ge=0.0)
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    discord_webhook_url: str = ""
    slack_webhook_url: str = ""
    ntfy_topic: str = ""
    ntfy_server: str = "https://ntfy.sh"
    ntfy_token: str = ""
    alert_webhook_url: str = ""
    alert_webhook_secret: str = ""


class NotificationManager:
    """Dispatches critical trading alerts across configured channels and persists logs in SQLite."""

    def __init__(
        self,
        settings: Settings,
        vault: SettingsVault,
        db: Database,
    ) -> None:
        self.settings = settings
        self.vault = vault
        self.db = db
        self._cooldowns: dict[str, float] = {}
        self.config = NotificationConfig()
        self.reload_from_vault()

    def _read_var(self, key: str, default: str = "") -> str:
        if self.vault.has_vault_key(key):
            val = self.vault.get_value(key)
            if val is not None and str(val).strip() != "":
                return str(val).strip()
        env_val = os.getenv(key)
        if env_val is not None and str(env_val).strip() != "":
            return str(env_val).strip()
        return default

    def _read_bool(self, key: str, default: bool) -> bool:
        raw = self._read_var(key, "")
        if not raw:
            return default
        return raw.lower() in {"1", "true", "yes", "on"}

    def _read_float(self, key: str, default: float) -> float:
        raw = self._read_var(key, "")
        if not raw:
            return default
        try:
            return float(raw)
        except ValueError:
            return default

    def reload_from_vault(self) -> NotificationConfig:
        self.config = NotificationConfig(
            enabled=self._read_bool("MERIDIAN_NOTIFICATIONS_ENABLED", self.settings.notifications_enabled),
            notify_big_win_usd=max(0.0, self._read_float("MERIDIAN_NOTIFY_BIG_WIN_USD", self.settings.notify_big_win_usd)),
            notify_big_loss_usd=max(0.0, self._read_float("MERIDIAN_NOTIFY_BIG_LOSS_USD", self.settings.notify_big_loss_usd)),
            notify_drawdown_warn_pct=max(
                0.001,
                min(0.50, self._read_float("MERIDIAN_NOTIFY_DRAWDOWN_WARN_PCT", self.settings.notify_drawdown_warn_pct)),
            ),
            notify_kill_switch=self._read_bool("MERIDIAN_NOTIFY_KILL_SWITCH", True),
            notify_reconciliation=self._read_bool("MERIDIAN_NOTIFY_RECONCILIATION", True),
            notify_strategy_changes=self._read_bool("MERIDIAN_NOTIFY_STRATEGY_CHANGES", True),
            notify_scheduled_reviews=self._read_bool("MERIDIAN_NOTIFY_SCHEDULED_REVIEWS", True),
            telegram_bot_token=self._read_var("TELEGRAM_BOT_TOKEN"),
            telegram_chat_id=self._read_var("TELEGRAM_CHAT_ID"),
            discord_webhook_url=self._read_var("DISCORD_WEBHOOK_URL"),
            slack_webhook_url=self._read_var("SLACK_WEBHOOK_URL"),
            ntfy_topic=self._read_var("NTFY_TOPIC_URL") or self._read_var("NTFY_TOPIC"),
            ntfy_server=self._read_var("NTFY_SERVER", "https://ntfy.sh") or "https://ntfy.sh",
            ntfy_token=self._read_var("NTFY_TOKEN"),
            alert_webhook_url=self._read_var("MERIDIAN_ALERT_WEBHOOK_URL"),
            alert_webhook_secret=self._read_var("MERIDIAN_ALERT_WEBHOOK_SECRET")
            or self._read_var("MERIDIAN_WEBHOOK_SECRET", self.settings.webhook_secret),
        )
        return self.config

    def configured_channels(self) -> list[str]:
        channels: list[str] = []
        if self.config.telegram_bot_token and self.config.telegram_chat_id:
            channels.append("telegram")
        if self.config.discord_webhook_url:
            channels.append("discord")
        if self.config.slack_webhook_url:
            channels.append("slack")
        if self.config.ntfy_topic:
            channels.append("ntfy")
        if self.config.alert_webhook_url:
            channels.append("webhook")
        return channels

    def status_summary(self) -> dict[str, Any]:
        channels = self.configured_channels()
        return {
            "enabled": self.config.enabled,
            "configured_channels": channels,
            "channels_count": len(channels),
            "channel_states": {
                "telegram": "telegram" in channels,
                "discord": "discord" in channels,
                "slack": "slack" in channels,
                "ntfy": "ntfy" in channels,
                "webhook": "webhook" in channels,
            },
            "thresholds": {
                "notify_big_win_usd": self.config.notify_big_win_usd,
                "notify_big_loss_usd": self.config.notify_big_loss_usd,
                "notify_drawdown_warn_pct": self.config.notify_drawdown_warn_pct,
                "notify_kill_switch": self.config.notify_kill_switch,
                "notify_reconciliation": self.config.notify_reconciliation,
                "notify_strategy_changes": self.config.notify_strategy_changes,
                "notify_scheduled_reviews": self.config.notify_scheduled_reviews,
                "cooldown_sec": self.config.cooldown_sec,
            },
        }

    async def _http_post(
        self,
        url: str,
        *,
        json_body: Optional[dict[str, Any]] = None,
        data: Optional[bytes] = None,
        headers: Optional[dict[str, str]] = None,
    ) -> tuple[bool, Optional[str]]:
        try:
            async with httpx.AsyncClient(timeout=6.0) as client:
                resp = await client.post(url, json=json_body, content=data, headers=headers)
            if 200 <= resp.status_code < 300:
                return True, None
            return False, f"HTTP {resp.status_code}: {resp.text[:160]}"
        except Exception as exc:
            return False, str(exc)

    async def _send_channel(
        self,
        channel: str,
        notification_id: str,
        event_type: str,
        severity: str,
        title: str,
        message: str,
        metadata: dict[str, Any],
        created_at: str,
    ) -> tuple[bool, Optional[str]]:
        prefix = f"[{severity.upper()}] {title}"
        if channel == "telegram":
            url = f"https://api.telegram.org/bot{self.config.telegram_bot_token}/sendMessage"
            return await self._http_post(
                url,
                json_body={
                    "chat_id": self.config.telegram_chat_id,
                    "text": f"{prefix}\n\n{message}",
                    "disable_web_page_preview": True,
                },
            )
        if channel == "discord":
            return await self._http_post(
                self.config.discord_webhook_url,
                json_body={"content": f"**{prefix}**\n{message}"},
            )
        if channel == "slack":
            return await self._http_post(
                self.config.slack_webhook_url,
                json_body={"text": f"*{prefix}*\n{message}"},
            )
        if channel == "ntfy":
            topic = self.config.ntfy_topic.strip()
            if topic.startswith(("http://", "https://")):
                url = topic
            else:
                base = self.config.ntfy_server.rstrip("/")
                url = f"{base}/{topic.lstrip('/')}"
            prio = "5" if severity in {"critical", "high"} else ("4" if severity == "warning" else "3")
            headers = {"Title": prefix[:120], "Priority": prio, "Tags": event_type}
            if self.config.ntfy_token:
                headers["Authorization"] = f"Bearer {self.config.ntfy_token}"
            return await self._http_post(
                url,
                data=message.encode("utf-8"),
                headers=headers,
            )
        if channel == "webhook":
            payload = {
                "notification_id": notification_id,
                "event_type": event_type,
                "severity": severity,
                "title": title,
                "message": message,
                "metadata": metadata,
                "created_at": created_at,
            }
            headers = {"Content-Type": "application/json"}
            if self.config.alert_webhook_secret:
                raw = json.dumps(payload, sort_keys=True).encode("utf-8")
                sig = hmac.new(
                    self.config.alert_webhook_secret.encode("utf-8"),
                    raw,
                    hashlib.sha256,
                ).hexdigest()
                headers["X-Meridian-Signature"] = f"sha256={sig}"
            return await self._http_post(self.config.alert_webhook_url, json_body=payload, headers=headers)
        return False, f"Unknown channel '{channel}'"

    async def notify(
        self,
        event_type: str,
        severity: str,
        title: str,
        message: str,
        *,
        key: Optional[str] = None,
        metadata: Optional[dict[str, Any]] = None,
        bypass_cooldown: bool = False,
    ) -> dict[str, Any]:
        self.reload_from_vault()
        if not self.config.enabled:
            return {"sent": False, "reason": "notifications_disabled", "channels": []}

        # Rule toggles
        if event_type in {"kill_switch", "kill_switch_reset"} and not self.config.notify_kill_switch:
            return {"sent": False, "reason": "rule_disabled", "channels": []}
        if event_type in {"reconciliation", "position_adopted"} and not self.config.notify_reconciliation:
            return {"sent": False, "reason": "rule_disabled", "channels": []}
        if event_type in {"strategy_change", "config_change"} and not self.config.notify_strategy_changes:
            return {"sent": False, "reason": "rule_disabled", "channels": []}
        if event_type == "scheduled_review" and not self.config.notify_scheduled_reviews:
            return {"sent": False, "reason": "rule_disabled", "channels": []}

        cd_key = f"{event_type}:{key or '*'}"
        now_mono = time.monotonic()
        if not bypass_cooldown and self.config.cooldown_sec > 0:
            last_sent = self._cooldowns.get(cd_key, -1e9)
            if (now_mono - last_sent) < self.config.cooldown_sec:
                return {"sent": False, "reason": "cooldown", "channels": []}

        channels = self.configured_channels()
        nid = f"ntf-{uuid.uuid4().hex[:10]}"
        created_at = _utc_iso()
        meta = metadata or {}

        errors: list[str] = []
        delivered_channels: list[str] = []
        for ch in channels:
            ok, err = await self._send_channel(ch, nid, event_type, severity, title, message, meta, created_at)
            if ok:
                delivered_channels.append(ch)
            elif err:
                errors.append(f"{ch}: {err}")

        delivered = len(delivered_channels) > 0
        self._cooldowns[cd_key] = now_mono
        record = {
            "notification_id": nid,
            "event_type": event_type,
            "severity": severity,
            "title": title,
            "message": message,
            "channels": channels if not delivered_channels else delivered_channels,
            "delivered": delivered,
            "error": "; ".join(errors) if errors else None,
            "metadata": meta,
            "created_at": created_at,
        }
        self.db.save_notification_log(record)
        return record

    async def send_test_ping(self) -> dict[str, Any]:
        channels = self.configured_channels()
        msg = (
            f"Meridian live telemetry check at {_utc_iso()}. "
            f"Active channels: {', '.join(channels) if channels else 'local log only (no external webhook configured)'}."
        )
        return await self.notify(
            event_type="test_ping",
            severity="info",
            title="Meridian Notification Test Ping",
            message=msg,
            key="test_ping",
            metadata={"channels": channels},
            bypass_cooldown=True,
        )

    def history(self, limit: int = 100) -> list[dict[str, Any]]:
        return self.db.list_notification_logs(limit=limit)
