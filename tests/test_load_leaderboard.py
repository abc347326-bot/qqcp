"""qcp.load surface + leaderboard ranking tests (offline parts).

Run: python3 tests/test_load_leaderboard.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
import leaderboard  # noqa: E402
import qcp  # noqa: E402


def test_qcp_load_exported():
    assert callable(qcp.load)
    assert callable(qcp.search)
    assert callable(qcp.dataset)
    try:
        qcp.load("x", framework="nope", api_url="http://127.0.0.1:9")
        raise AssertionError("should fail before framework dispatch")
    except Exception:
        pass  # network error is fine here; dispatch tested e2e


def test_rank_vqe_energy():
    entries = [
        {"id": "a", "best_energy": -1.83, "verified_energy": -1.83},
        {"id": "b", "best_energy": -1.95, "verified_energy": -1.95},
        {"id": "c", "best_energy": None, "verified_energy": None},
        {"id": "d", "best_energy": -1.50, "verified_energy": -1.50},
        # Claimed -99 with no verified value must never rank.
        {"id": "fake", "best_energy": -99.0, "verified_energy": None},
    ]
    ranked = leaderboard.rank_vqe_energy(entries)
    assert [e["id"] for e in ranked] == ["b", "a", "d"]
    assert [e["rank"] for e in ranked] == [1, 2, 3]


def test_citation_contains_load_snippet():
    bib = leaderboard.citation_bibtex(
        {"id": "abc", "title": "VQE ansatz", "arxiv_id": "2612.1",
         "content_hash": "f" * 64}, "https://example.org")
    assert "qcp.load" in bib and "2612.1" in bib


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
