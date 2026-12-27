"""Keep credentials out of logs and error details.

httpx and h11 put the offending value in some messages, for example
``Illegal header value b'Bearer <token>\\n'``, and a URL may carry
``user:password@``. Everything that turns an exception into text for a log
or a response goes through :func:`redact`.
"""

from __future__ import annotations

import re

REDACTED = "<redacted>"

# Credential-shaped values: token68 (RFC 7235) characters, 8 or more.
_CRED = r"[A-Za-z0-9._~+/=-]{8,}"
# Authorization schemes followed by their credential.
_AUTH_RE = re.compile(r"(?i)\b(bearer|basic)(\s+)" + _CRED)
# userinfo in a URL: scheme://user:password@host
_USERINFO_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s@'\"]+@")
# Header-like "authorization: value" / "x-...-token: value" pairs.
_HEADER_RE = re.compile(
    r"(?i)\b(authorization|proxy-authorization|x-[a-z0-9-]*token)(['\"]?\s*[:=]\s*['\"]?)(?!(?:bearer|basic)\s)" + _CRED
)


def redact(text: str) -> str:
    """Return ``text`` with credentials replaced by ``<redacted>``."""
    text = _AUTH_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", text)
    text = _HEADER_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", text)
    return _USERINFO_RE.sub(lambda m: f"{m.group(1)}{REDACTED}@", text)


def describe_exception(e: BaseException) -> str:
    """``Type: message`` with credentials removed."""
    return redact(f"{type(e).__name__}: {e}" if str(e) else type(e).__name__)
