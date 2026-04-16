from __future__ import annotations

import base64
import hashlib
import hmac
import os
import unicodedata
from typing import Optional


def canonicalize_username_for_pid(value: Optional[str]) -> str:
    if value is None:
        return ""
    normalized = unicodedata.normalize("NFKC", str(value))
    normalized = normalized.strip().lower()
    normalized = normalized.lstrip("@")
    return normalized


def pseudonymize_canonical_username(canonical_username: str, secret_key: bytes) -> str:
    digest = hmac.new(secret_key, canonical_username.encode("utf-8"), hashlib.sha256).digest()
    token = base64.b32encode(digest[:10]).decode("ascii").rstrip("=")[:16]
    return f"usr_{token}"


def pseudonymize_username(value: Optional[str], secret_key: bytes) -> Optional[str]:
    canonical = canonicalize_username_for_pid(value)
    if not canonical:
        return None
    return pseudonymize_canonical_username(canonical, secret_key)


def select_username_source(username_norm: Optional[str], username_raw: Optional[str]) -> tuple[Optional[str], str]:
    if username_norm is not None and str(username_norm).strip() != "":
        return str(username_norm), "username_norm"
    if username_raw is not None and str(username_raw).strip() != "":
        return str(username_raw), "username_raw"
    return None, "none"


def get_pseudonym_key_from_env(env_var_name: str = "PSEUDONYM_KEY") -> bytes:
    key = os.getenv(env_var_name)
    if key is None or key == "":
        raise RuntimeError(
            f"Missing required environment variable {env_var_name}. "
            "Set a strong secret key before running pseudonymisation."
        )
    return key.encode("utf-8")
