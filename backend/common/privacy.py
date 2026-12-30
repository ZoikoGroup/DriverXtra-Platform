"""Public display-name sanitization helpers preventing accidental email leaks on public endpoints."""

import re

_EMAIL_LIKE_RE = re.compile(r'[^\s@]+@[^\s@]+\.[^\s@]+')


def safe_public_display_name(user, *, fallback: str = "DriverXtra User") -> str:
    """Returns a user's non-email public name, never falling back to email or email local-part."""
    if not user:
        return fallback
    first = str(getattr(user, 'first_name', '') or '').strip()
    last = str(getattr(user, 'last_name', '') or '').strip()
    combined = f"{first} {last}".strip()
    if not combined:
        return fallback
    if '@' in combined or _EMAIL_LIKE_RE.search(combined):
        return fallback
    return combined


def safe_public_abbreviated_name(user, *, fallback: str = "Customer") -> str:
    """Returns 'First L.' for reviewers when present and safe, never exposing email."""
    if not user:
        return fallback
    first = str(getattr(user, 'first_name', '') or '').strip()
    last = str(getattr(user, 'last_name', '') or '').strip()
    if not first and not last:
        return fallback
    combined = f"{first} {last}".strip()
    if '@' in combined or _EMAIL_LIKE_RE.search(combined):
        return fallback
    if first and last:
        return f"{first} {last[0]}."
    return combined
