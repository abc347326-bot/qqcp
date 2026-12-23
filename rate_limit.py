"""Per-IP token-bucket rate limiting, shared policy with the edge.

Buckets by endpoint cost class:
  expensive  /comparison /leaderboard /dataset  30/min, burst 10
  write      POST/PUT/DELETE                    60/min, burst 20
  read       other GET                          300/min, burst 60

Cloudflare WAF rate limiting (own zone) is the first line in
production; this in-process limiter is the second line and the only
one available on a *.pages.dev subdomain or the local server.
"""
from __future__ import annotations

import threading
import time

POLICY = {
    "expensive": (30 / 60, 10),
    "write": (60 / 60, 20),
    "read": (300 / 60, 60),
}
EXPENSIVE_SUFFIXES = ("/comparison", "/leaderboard", "/dataset",
                      "/benchmarks")


def classify(method: str, path: str) -> str:
    if method == "GET" and path.endswith(EXPENSIVE_SUFFIXES):
        return "expensive"
    if method != "GET":
        return "write"
    return "read"


class RateLimiter:
    def __init__(self, policy: dict | None = None):
        self.policy = policy or POLICY
        self._buckets: dict[tuple[str, str], tuple[float, float]] = {}
        self._lock = threading.Lock()

    def check(self, client: str, method: str, path: str,
              now: float | None = None) -> tuple[bool, int]:
        """Return (allowed, retry_after_seconds)."""
        cls = classify(method, path)
        rate, burst = self.policy[cls]
        now = time.monotonic() if now is None else now
        with self._lock:
            tokens, last = self._buckets.get((client, cls), (burst, now))
            tokens = min(burst, tokens + (now - last) * rate)
            if tokens >= 1:
                self._buckets[(client, cls)] = (tokens - 1, now)
                return True, 0
            self._buckets[(client, cls)] = (tokens, now)
            return False, max(1, int((1 - tokens) / rate) + 1)
