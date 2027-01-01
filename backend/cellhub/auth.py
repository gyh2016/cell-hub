"""Simple single-user password authentication and HMAC-SHA256 bearer token manager."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from pathlib import Path

logger = logging.getLogger(__name__)

_DEFAULT_TOKEN_TTL_SEC = 7 * 24 * 3600  # 7 days


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    pad = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode((data + pad).encode("ascii"))


class AuthManager:
    """Validates the configured CELLHUB_PASSWORD and issues/verifies signed bearer tokens."""

    def __init__(
        self,
        password: str,
        secret_key: str,
        secret_file_dir: Path,
        token_ttl_sec: int = _DEFAULT_TOKEN_TTL_SEC,
    ) -> None:
        self._token_ttl_sec = token_ttl_sec
        self._password = password.strip()
        self.enabled = bool(self._password)
        if not self.enabled:
            logger.info("CELLHUB_PASSWORD is empty; login authentication is currently disabled")

        self._secret = self._resolve_secret(secret_key, secret_file_dir).encode("utf-8")

    @staticmethod
    def _resolve_secret(secret_key: str, secret_file_dir: Path) -> str:
        if secret_key:
            return secret_key
        secret_file_dir.mkdir(parents=True, exist_ok=True)
        secret_path = secret_file_dir / ".secret"
        if secret_path.is_file():
            existing = secret_path.read_text(encoding="utf-8").strip()
            if existing:
                return existing
        generated = secrets.token_hex(32)
        secret_path.write_text(generated, encoding="utf-8")
        try:
            os.chmod(secret_path, 0o600)
        except OSError:
            pass
        return generated

    def verify_password(self, candidate: str) -> bool:
        if not self.enabled:
            return True
        return hmac.compare_digest(candidate.encode("utf-8"), self._password.encode("utf-8"))

    def issue_token(self, subject: str = "admin") -> tuple[str, int]:
        now = int(time.time())
        exp = now + self._token_ttl_sec
        payload = {"sub": subject, "iat": now, "exp": exp}
        body = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
        sig = _b64url_encode(hmac.new(self._secret, body.encode("ascii"), hashlib.sha256).digest())
        return f"{body}.{sig}", exp

    def verify_token(self, token: str) -> dict[str, object] | None:
        if not token or "." not in token:
            return None
        body, _, sig = token.partition(".")
        if not body or not sig:
            return None
        expected = _b64url_encode(hmac.new(self._secret, body.encode("ascii"), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, expected):
            return None
        try:
            payload = json.loads(_b64url_decode(body).decode("utf-8"))
        except Exception:
            return None
        exp = payload.get("exp")
        if not isinstance(exp, int) or exp < int(time.time()):
            return None
        return payload
