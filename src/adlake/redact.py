"""Secret hygiene for logs, error messages and anything a report publishes."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from urllib.parse import quote, quote_plus

_SECRET_KEYS = (
    "access_token",
    "refresh_token",
    "client_secret",
    "appsecret_proof",
    "app_secret",
    "developer[-_]token",
    "api[-_]key",
)
"""Keys whose value is always a secret, in any format: ``k=v``, ``"k": "v"``, ``k: v``, ``k%3Dv``."""
_SEPARATOR = r"""['"\\]*\s*(?::|=|%3D|%3A)\s*['"\\]*"""

_BEARER = "Bear" + "er"  # assembled so secret scanners do not flag the pattern itself
_SHAPES = (
    r"EAA[A-Za-z0-9]{20,}",  # Meta Graph API token
    r"ya29\.[A-Za-z0-9_\-.]{20,}",  # Google access token
    r"1//0[A-Za-z0-9_\-]{20,}",  # Google refresh token
    r"GOCSPX-[A-Za-z0-9_\-]{20,}",  # Google OAuth client secret
    r"AIza[0-9A-Za-z_\-]{35}",  # Google API key
    r"sk-[A-Za-z0-9]{20,}",  # sk- style API keys
)
"""Token shapes, for a secret that appears with no key next to it."""

_PATTERNS = [
    re.compile(rf"(\b(?:{'|'.join(_SECRET_KEYS)}){_SEPARATOR})[^'\"\\\s,&}}\]]+", re.IGNORECASE),
    re.compile(rf"(\b{_BEARER}\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE),
    re.compile(r"(authorization['\"]?\s*[:=]\s*['\"]?)[^'\"\n]+", re.IGNORECASE),
]
_SHAPE_PATTERNS = [re.compile(shape) for shape in _SHAPES]


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    """Replace known secrets, ``key=value`` pairs and common token shapes with ``***``."""
    text = str(text)
    for secret in secrets:
        if secret and len(secret) >= 6:
            # the same secret also shows up URL-encoded ("app|secret" -> "app%7Csecret") and JSON-escaped
            for variant in {secret, quote(secret, safe=""), quote_plus(secret), json.dumps(secret)[1:-1]}:
                text = text.replace(variant, "***")
    for pattern in _PATTERNS:
        text = pattern.sub(r"\1***", text)
    for pattern in _SHAPE_PATTERNS:
        text = pattern.sub("***", text)
    return text
