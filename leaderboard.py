"""Task leaderboards over circuit bodies.

A simulator comparison answers "which engine ran this circuit best";
a task leaderboard answers "who reached the lowest VQE energy with
this Ansatz" -- ranking bodies that share a structure_hash by their
reported best energy, with the exact observable expectation and the
best real-device/community expectation alongside, so a claimed energy
can be checked against measurement data.  Entries carry whether
weights/parameters/benchmark data are downloadable, which is what
makes the ranking actionable (load the winner's parameters in one
line instead of re-optimising for hours).
"""
from __future__ import annotations


def rank_vqe_energy(entries: list[dict]) -> list[dict]:
    """Rank by the simulator-verified energy, never the claimed one.

    best_energy is what the submitter reported; verified_energy is the
    recomputed expectation.  They can differ within tolerance, and a
    claimed value must never decide the order.
    """
    ranked = [e for e in entries
              if e.get("verified_energy") is not None]
    ranked.sort(key=lambda e: e["verified_energy"])
    for i, entry in enumerate(ranked, 1):
        entry = dict(entry)
        entry["rank"] = i
        ranked[i - 1] = entry
    return ranked


def citation_bibtex(entry: dict, base_url: str = "") -> str:
    key = f"qcp_{entry['id']}"
    return (
        f"@misc{{{key},\n"
        f"  title = {{{entry.get('title', 'Quantum circuit')}}},\n"
        f"  howpublished = {{Quantum Circuit Platform, circuit "
        f"{entry['id']}}},\n"
        f"  note = {{arXiv:{entry.get('arxiv_id', '')}; "
        f"content_hash {str(entry.get('content_hash', ''))[:16]}; "
        f"parameters/weights/benchmark data via "
        f"qcp.load(\\\"{entry['id']}\\\", with_data=True)}},\n"
        f"  url = {{{base_url}/c/{entry['id']}}}\n}}")
