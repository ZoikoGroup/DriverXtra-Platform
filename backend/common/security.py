"""Production security utilities, secret validation helpers, and log redaction filters."""

import logging
import re
from typing import Any


_PLACEHOLDER_MARKERS = (
    "placeholder",
    "replace_with",
    "change-in-production",
    "django-insecure-",
    "ci-only-insecure-",
)

_EXACT_INSECURE_SECRETS = frozenset({
    "whsec_test_placeholder_secret",
    "whsec_test_stripe_secret",
    "rzp_test_webhook_secret",
    "test_webhook_secret",
    "test_secret",
    "secret",
    "changeme",
})

_REDACTION_PATTERNS = (
    (re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(Basic\s+)[A-Za-z0-9+/=]+", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"\b(sk_(?:live|test)|rk_(?:live|test)|whsec)_[A-Za-z0-9]{6,}\b"), r"\1_[REDACTED]"),
    (
        re.compile(
            r"(['\"]?(?:password|secret_key|key_secret|webhook_secret|razorpay_signature|stripe-signature|client_secret|access_token|refresh_token)['\"]?\s*[:=]\s*['\"]?)([^'\",\s}]+)",
            re.IGNORECASE,
        ),
        r"\1[REDACTED]",
    ),
)


def is_placeholder_secret(value: str | None) -> bool:
    """Return True when a secret/credential is empty or uses a known placeholder/insecure default."""
    cleaned = (value or "").strip()
    if not cleaned:
        return True
    lowered = cleaned.lower()
    if lowered in _EXACT_INSECURE_SECRETS:
        return True
    return any(marker in lowered for marker in _PLACEHOLDER_MARKERS)


def validate_secret_key_for_runtime(secret_key: str, *, debug: bool, is_testing: bool) -> None:
    """Enforce non-empty SECRET_KEY everywhere and a strong non-default SECRET_KEY in production."""
    cleaned = (secret_key or "").strip()
    if not cleaned:
        raise ValueError("SECRET_KEY must be configured in the .env file or environment.")
    if not debug and not is_testing:
        if is_placeholder_secret(cleaned) or len(cleaned) < 32:
            raise ValueError(
                "Production SECRET_KEY must be at least 32 characters and cannot use a default or placeholder value."
            )


def redact_sensitive_text(text: Any) -> str:
    """Mask tokens, Authorization headers, secrets, and signatures in log messages."""
    rendered = str(text)
    for pattern, replacement in _REDACTION_PATTERNS:
        rendered = pattern.sub(replacement, rendered)
    return rendered


class SensitiveDataRedactionFilter(logging.Filter):
    """Logging filter that scrubs credentials and payment secrets from formatted log records."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            formatted = record.getMessage()
        except Exception:
            formatted = str(record.msg)
        scrubbed = redact_sensitive_text(formatted)
        record.msg = scrubbed
        record.args = ()
        return True
