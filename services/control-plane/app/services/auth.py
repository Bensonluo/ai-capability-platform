"""Admin auth: a single admin account with stateless HMAC session tokens.

Token = v1.<payload_b64>.<sig_b64>, HMAC-SHA256(session_secret) - no
sessions table, replicas share nothing; revocation = rotate the secret.
Empty admin_password disables the gate (dev/test only).
"""

import base64
import hashlib
import hmac
import json
import logging
import time
from dataclasses import dataclass

from app.config import get_settings

log = logging.getLogger(__name__)

TOKEN_TTL_SECONDS = 30 * 24 * 3600  # 30 days
TOKEN_PREFIX = "v1."


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


@dataclass(frozen=True, slots=True)
class SessionToken:
    raw: str
    expires_at: int  # unix seconds


def issue_token(session_secret: str) -> SessionToken:
    issued = int(time.time())
    payload = {"iat": issued, "exp": issued + TOKEN_TTL_SECONDS}
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    sig = hmac.new(session_secret.encode(), body.encode(), hashlib.sha256).digest()
    return SessionToken(raw=f"{TOKEN_PREFIX}{body}.{_b64(sig)}", expires_at=payload["exp"])


def verify_token(token: str, session_secret: str) -> bool:
    """Verify signature + expiry (constant-time compare); False on any error."""
    if not token.startswith(TOKEN_PREFIX) or not session_secret:
        return False
    parts = token[len(TOKEN_PREFIX) :].split(".")
    if len(parts) != 2:
        return False
    body, sig = parts
    expected = hmac.new(session_secret.encode(), body.encode(), hashlib.sha256).digest()
    if not hmac.compare_digest(sig, _b64(expected)):
        return False
    try:
        payload = json.loads(_unb64(body))
        exp = int(payload["exp"])
    except (ValueError, KeyError, TypeError):
        return False
    return exp > int(time.time())


# ---- Login throttle (in-process; per-replica counting suffices) ----

@dataclass(slots=True)
class _AttemptState:
    failures: int = 0
    locked_until: float = 0.0


class LoginThrottle:
    def __init__(self, max_attempts: int, lockout_seconds: int):
        self._max = max_attempts
        self._lockout = lockout_seconds
        self._state: _AttemptState = _AttemptState()

    def check(self) -> None:
        """Raise if locked out; no-op otherwise."""
        if self._state.locked_until > time.time():
            retry_after = int(self._state.locked_until - time.time()) + 1
            raise RuntimeError(f"locked:{retry_after}")

    def record_failure(self) -> int:
        self._state.failures += 1
        if self._state.failures >= self._max:
            self._state.locked_until = time.time() + self._lockout
            log.warning("admin login locked for %ds after %d failures", self._lockout, self._max)
            return self._lockout
        return 0

    def record_success(self) -> None:
        self._state = _AttemptState()

    @property
    def failures(self) -> int:
        return self._state.failures


_throttle = LoginThrottle(
    get_settings().login_max_attempts, get_settings().login_lockout_seconds
)


def verify_admin_password(password: str) -> bool:
    configured = get_settings().admin_password
    if not configured:
        return False
    return hmac.compare_digest(password.encode(), configured.encode())


def auth_enforced() -> bool:
    """Gate disabled when admin_password is unset (dev/test)."""
    return bool(get_settings().admin_password)


def get_throttle() -> LoginThrottle:
    return _throttle
