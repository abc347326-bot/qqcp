"""HMAC-signed, expiring download URLs for large payloads.

Dataset bundles and weights files are the expensive/large responses.
When REQUIRE_SIGNED_DOWNLOADS is set, they need either a bearer token
or a signed URL issued by POST /api/circuits/<id>/signed-url, so a
public link cannot be hot-linked / scraped indefinitely.  The same
scheme is implemented in web/functions/_lib.js (signUrl/verifySigned).
"""
from __future__ import annotations

import hashlib
import hmac
import time


def sign(secret: str, path: str, ttl_seconds: int = 900,
         now: float | None = None) -> tuple[int, str]:
    expires = int((now or time.time()) + ttl_seconds)
    mac = hmac.new(secret.encode(), f"{path}|{expires}".encode(),
                   hashlib.sha256).hexdigest()
    return expires, mac


def verify(secret: str, path: str, expires: str | None,
           signature: str | None, now: float | None = None) -> bool:
    if not secret or not expires or not signature:
        return False
    try:
        exp = int(expires)
    except ValueError:
        return False
    if exp < (now or time.time()):
        return False
    expected = hmac.new(secret.encode(), f"{path}|{exp}".encode(),
                        hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)
