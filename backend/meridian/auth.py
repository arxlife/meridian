"""Opt-in operator authentication for HTTP API, Web UI, and WebSocket streams."""

from __future__ import annotations

import hashlib
import hmac
import math
import secrets
import threading
import time
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from fastapi import Request, WebSocket
    from meridian.config import Settings

SESSION_COOKIE_NAME = "meridian_session"
DEFAULT_SESSION_TTL_SEC = 7 * 24 * 3600
DEFAULT_MAX_FAILED_ATTEMPTS = 5
DEFAULT_LOCKOUT_SECONDS = 300.0


def _header_get(headers: Any, name: str) -> Optional[str]:
    if not headers:
        return None
    val = headers.get(name)
    if val is not None:
        return val
    low = name.lower()
    val = headers.get(low)
    if val is not None:
        return val
    try:
        items = headers.items()
    except AttributeError:
        return None
    for k, v in items:
        if str(k).lower() == low:
            return v
    return None


class AuthManager:
    """Manages opt-in password/token authentication, signed cookies, and IP lockout."""

    def __init__(
        self,
        settings: Optional[Settings] = None,
        password: Optional[str] = None,
        token: Optional[str] = None,
        session_ttl_sec: int = DEFAULT_SESSION_TTL_SEC,
        max_failed_attempts: int = DEFAULT_MAX_FAILED_ATTEMPTS,
        lockout_seconds: float = DEFAULT_LOCKOUT_SECONDS,
    ) -> None:
        self._lock = threading.Lock()
        self.session_ttl_sec = max(1, int(session_ttl_sec))
        self.max_failed_attempts = max(1, int(max_failed_attempts))
        self.lockout_seconds = max(0.0, float(lockout_seconds))
        self._password: str = ""
        self._token: str = ""
        # client_ip -> (consecutive_failures, locked_until_mono, last_attempt_mono)
        self._failed_attempts: dict[str, tuple[int, float, float]] = {}

        base_pw = getattr(settings, "auth_password", "") if settings is not None else ""
        base_tok = getattr(settings, "auth_token", "") if settings is not None else ""
        resolved_pw = base_pw if password is None else password
        resolved_tok = base_tok if token is None else token
        self.configure(resolved_pw, resolved_tok)

    @property
    def password_configured(self) -> bool:
        with self._lock:
            return bool(self._password)

    @property
    def token_configured(self) -> bool:
        with self._lock:
            return bool(self._token)

    @property
    def enabled(self) -> bool:
        with self._lock:
            return bool(self._password or self._token)

    def configure(self, password: str = "", token: str = "") -> None:
        new_pw = (password or "").strip()
        new_tok = (token or "").strip()
        with self._lock:
            changed = (new_pw != self._password) or (new_tok != self._token)
            self._password = new_pw
            self._token = new_tok
            if changed or not (new_pw or new_tok):
                self._failed_attempts.clear()

    def status_dict(self) -> dict[str, bool]:
        with self._lock:
            pw_set = bool(self._password)
            tok_set = bool(self._token)
            return {
                "enabled": pw_set or tok_set,
                "password_configured": pw_set,
                "token_configured": tok_set,
            }

    def _signing_key_locked(self) -> bytes:
        if not (self._password or self._token):
            return b""
        material = (
            f"meridian-session-v1:{len(self._password)}:{self._password}"
            f":{len(self._token)}:{self._token}"
        )
        return hashlib.sha256(material.encode("utf-8")).digest()

    def _prune_stale_attempts_locked(self, now: float) -> None:
        if len(self._failed_attempts) <= 4096:
            return
        stale_cutoff = now - max(self.lockout_seconds * 2.0, 3600.0)
        stale_ips = [
            ip
            for ip, (_, locked_until, last_seen) in self._failed_attempts.items()
            if locked_until <= now and last_seen < stale_cutoff
        ]
        for ip in stale_ips:
            del self._failed_attempts[ip]

    def is_locked_out(self, client_ip: str = "unknown") -> bool:
        ip = (client_ip or "unknown").strip() or "unknown"
        now = time.monotonic()
        with self._lock:
            entry = self._failed_attempts.get(ip)
            if not entry:
                return False
            _, locked_until, _ = entry
            if locked_until > now:
                return True
            if locked_until > 0.0:
                self._failed_attempts.pop(ip, None)
            return False

    def lockout_remaining_seconds(self, client_ip: str = "unknown") -> float:
        ip = (client_ip or "unknown").strip() or "unknown"
        now = time.monotonic()
        with self._lock:
            entry = self._failed_attempts.get(ip)
            if not entry:
                return 0.0
            _, locked_until, _ = entry
            if locked_until > now:
                return locked_until - now
            return 0.0

    def verify_password(self, candidate: Optional[str], client_ip: str = "unknown") -> tuple[bool, str]:
        ip = (client_ip or "unknown").strip() or "unknown"
        now = time.monotonic()
        with self._lock:
            if not self._password:
                return False, "Operator password authentication is not configured."

            entry = self._failed_attempts.get(ip)
            count = 0
            if entry is not None:
                prev_count, locked_until, _ = entry
                if locked_until > now:
                    remaining = max(1, int(math.ceil(locked_until - now)))
                    return False, f"Too many failed login attempts. Try again in {remaining}s."
                if locked_until > 0.0:
                    self._failed_attempts.pop(ip, None)
                    count = 0
                else:
                    count = prev_count

            cand_bytes = candidate.encode("utf-8") if isinstance(candidate, str) else b""
            pw_bytes = self._password.encode("utf-8")
            matched = bool(cand_bytes) and hmac.compare_digest(cand_bytes, pw_bytes)

            if matched:
                self._failed_attempts.pop(ip, None)
                return True, ""

            count += 1
            self._prune_stale_attempts_locked(now)
            if count >= self.max_failed_attempts:
                locked_until = now + self.lockout_seconds
                self._failed_attempts[ip] = (count, locked_until, now)
                wait_sec = max(1, int(math.ceil(self.lockout_seconds)))
                return False, f"Too many failed login attempts. IP locked out for {wait_sec}s."

            self._failed_attempts[ip] = (count, 0.0, now)
            remaining_tries = self.max_failed_attempts - count
            attempt_word = "attempt" if remaining_tries == 1 else "attempts"
            return False, f"Invalid password ({remaining_tries} {attempt_word} remaining before lockout)."

    def verify_token(self, candidate: Optional[str]) -> bool:
        if not candidate or not isinstance(candidate, str):
            return False
        with self._lock:
            tok = self._token
        if not tok:
            return False
        return hmac.compare_digest(candidate.encode("utf-8"), tok.encode("utf-8"))

    def issue_session_cookie(self, ttl_seconds: Optional[float] = None) -> str:
        with self._lock:
            key = self._signing_key_locked()
            ttl = float(self.session_ttl_sec) if ttl_seconds is None else float(ttl_seconds)
        if not key:
            return ""
        exp_ms = int(time.time() * 1000) + int(round(ttl * 1000.0))
        nonce = secrets.token_urlsafe(12)
        payload = f"{exp_ms}.{nonce}"
        sig = hmac.new(key, payload.encode("ascii"), hashlib.sha256).hexdigest()
        return f"{payload}.{sig}"

    def verify_session_cookie(self, cookie_value: Optional[str]) -> bool:
        if not cookie_value or not isinstance(cookie_value, str):
            return False
        raw = cookie_value.strip()
        parts = raw.split(".")
        if len(parts) != 3:
            return False
        exp_str, nonce, sig = parts
        if not exp_str or not nonce or not sig:
            return False
        try:
            exp_ms = int(exp_str)
            payload_bytes = f"{exp_str}.{nonce}".encode("ascii")
            sig_bytes = sig.encode("ascii")
        except (ValueError, UnicodeEncodeError):
            return False

        with self._lock:
            key = self._signing_key_locked()
        if not key:
            return False

        expected_sig = hmac.new(key, payload_bytes, hashlib.sha256).hexdigest().encode("ascii")
        if not hmac.compare_digest(sig_bytes, expected_sig):
            return False
        now_ms = int(time.time() * 1000)
        return now_ms < exp_ms

    @staticmethod
    def extract_bearer_token(authorization: Optional[str]) -> Optional[str]:
        if not authorization or not isinstance(authorization, str):
            return None
        parts = authorization.strip().split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            tok = parts[1].strip()
            return tok or None
        return None

    @staticmethod
    def client_ip_from_request(request: Any) -> str:
        if request is None:
            return "unknown"
        client = getattr(request, "client", None)
        host = getattr(client, "host", None) if client is not None else None
        if host and isinstance(host, str) and host.strip():
            return host.strip()
        return "unknown"

    def is_authenticated(
        self,
        authorization: Optional[str] = None,
        cookie_value: Optional[str] = None,
        query_token: Optional[str] = None,
    ) -> bool:
        if not self.enabled:
            return True
        bearer = self.extract_bearer_token(authorization)
        if bearer and self.verify_token(bearer):
            return True
        if cookie_value and self.verify_session_cookie(cookie_value):
            return True
        if query_token and isinstance(query_token, str) and self.verify_token(query_token.strip()):
            return True
        return False

    def _authenticate_connection(self, conn: Any) -> bool:
        if not self.enabled:
            return True
        if conn is None:
            return False
        headers = getattr(conn, "headers", None)
        cookies = getattr(conn, "cookies", None)
        query_params = getattr(conn, "query_params", None)

        auth_header = _header_get(headers, "Authorization")
        cookie_val = cookies.get(SESSION_COOKIE_NAME) if cookies else None
        token_param = query_params.get("token") if query_params else None
        access_token_param = query_params.get("access_token") if query_params else None

        if self.is_authenticated(
            authorization=auth_header,
            cookie_value=cookie_val,
            query_token=token_param,
        ):
            return True
        if access_token_param:
            return self.is_authenticated(query_token=access_token_param)
        return False

    def authenticate_request(self, request: Request) -> bool:
        return self._authenticate_connection(request)

    def authenticate_websocket(self, websocket: WebSocket) -> bool:
        return self._authenticate_connection(websocket)
