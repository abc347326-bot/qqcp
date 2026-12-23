"""Rate limiter policy and signed-URL verification.

Run: python3 tests/test_rate_limit_signed.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
from rate_limit import RateLimiter, classify  # noqa: E402
import signed_url  # noqa: E402


def test_classify():
    assert classify("GET", "/api/circuits/x/comparison") == "expensive"
    assert classify("GET", "/api/circuits/x/leaderboard") == "expensive"
    assert classify("GET", "/api/circuits") == "read"
    assert classify("POST", "/api/submissions") == "write"


def test_burst_then_block_then_refill():
    limiter = RateLimiter()
    now = 1000.0
    allowed = [limiter.check("1.2.3.4", "GET",
                             "/api/circuits/x/comparison", now=now)[0]
               for _ in range(12)]
    assert allowed[:10] == [True] * 10
    assert allowed[10:] == [False, False]
    ok, retry = limiter.check("1.2.3.4", "GET",
                              "/api/circuits/x/comparison", now=now)
    assert not ok and retry >= 1
    # Another client is unaffected; tokens refill over time.
    assert limiter.check("5.6.7.8", "GET",
                         "/api/circuits/x/comparison", now=now)[0]
    assert limiter.check("1.2.3.4", "GET",
                         "/api/circuits/x/comparison", now=now + 4)[0]


def test_signed_url_roundtrip_and_tamper():
    expires, sig = signed_url.sign("secret", "/api/circuits/x/dataset",
                                   ttl_seconds=900, now=1000)
    assert signed_url.verify("secret", "/api/circuits/x/dataset",
                             str(expires), sig, now=1500)
    assert not signed_url.verify("secret", "/api/circuits/y/dataset",
                                 str(expires), sig, now=1500)
    assert not signed_url.verify("secret", "/api/circuits/x/dataset",
                                 str(expires), sig, now=99999)
    assert not signed_url.verify("wrong", "/api/circuits/x/dataset",
                                 str(expires), sig, now=1500)


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
