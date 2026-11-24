"""Central secret redaction and small security helpers."""

from __future__ import annotations

import os
from urllib.parse import quote

_SECRET_HINTS = ("API_KEY", "TOKEN", "SECRET", "PASSWORD")
_KNOWN_SECRETS = (
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GROQ_API_KEY",
)


def _secret_values() -> list[str]:
    values: set[str] = set()
    names = set(_KNOWN_SECRETS)
    names.update(name for name in os.environ if any(hint in name.upper() for hint in _SECRET_HINTS))
    for name in names:
        value = os.environ.get(name, "").strip()
        # Short values are usually placeholders; redacting them would mangle logs.
        if len(value) >= 8:
            values.add(value)
    return sorted(values, key=len, reverse=True)


def redact(text: str) -> str:
    """Replace every known secret in ``text``, including URL-encoded forms."""

    result = str(text)
    for value in _secret_values():
        result = result.replace(value, "[REDACTED]")
        quoted = quote(value, safe="")
        if quoted != value:
            result = result.replace(quoted, "[REDACTED]")
    return result
