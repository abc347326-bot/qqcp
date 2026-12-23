"""Multi-engine comparison derived from benchmark_runs.

Fidelity here is distribution fidelity against the ideal reference run:
  fidelity = (sum_k sqrt(p_k q_k))^2   (classical / Bhattacharyya)
  tvd      = 0.5 * sum_k |p_k - q_k|
computed at read time from stored counts/probabilities, so the metric
definition can improve without re-running engines.  The reference is
the noiseless run with exact probabilities when available, else the
noiseless sampled run with the most shots.  Skipped/error runs are
listed with their reason -- an engine that cannot run (Stim on a
non-Clifford circuit, cuQuantum without a GPU, a real device without
credentials) is information, not a zero.
"""
from __future__ import annotations

import math


def _valid_distribution(raw: dict) -> dict[str, float] | None:
    """Reject negative / NaN / infinite / non-numeric entries instead of
    crashing math.sqrt -- one poisoned community run must not 500 the
    whole comparison view."""
    probs = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not key or set(key) - {"0", "1"}:
            return None
        try:
            v = float(value)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(v) or v < 0:
            return None
        probs[key] = probs.get(key, 0.0) + v
    total = sum(probs.values())
    if not total or not math.isfinite(total):
        return None
    return {k: v / total for k, v in probs.items()}


# Canonical bit order is big-endian display (leftmost char = highest
# qubit), matching Qiskit counts and our statevector.  Cirq/Braket
# measurement keys are q0-first (little-endian); runs declare
# config.bit_order, defaulting by engine name.
_LITTLE_ENDIAN_ENGINES = ("cirq", "braket", "pennylane")


def _bit_order(run: dict) -> str:
    config = run.get("config") or {}
    result = run.get("result") or {}
    order = config.get("bit_order") or (result.get("config") or {}).get(
        "bit_order")
    if order in ("little", "big"):
        return order
    engine = str(run.get("engine") or result.get("engine") or "").lower()
    return "little" if any(e in engine for e in _LITTLE_ENDIAN_ENGINES) \
        else "big"


def _distribution(result: dict, run: dict | None = None) -> dict | None:
    raw = result.get("probabilities") or result.get("counts")
    if not raw or not isinstance(raw, dict):
        return None
    probs = _valid_distribution(raw)
    if probs is None:
        return None
    if run is not None and _bit_order(run) == "little":
        probs = {k[::-1]: v for k, v in probs.items()}
    return probs


def _is_platform_run(run: dict) -> bool:
    """Only platform-produced runs may be the ideal reference.  A
    community run claiming noise=None with a million fake shots must
    not hijack the baseline every fidelity is measured against."""
    if run.get("contributed_by"):
        return False
    config = run.get("config") or {}
    result = run.get("result") or {}
    if config.get("community") or (result.get("config") or {}).get(
            "community"):
        return False
    return True


def _is_noisy(run: dict) -> bool:
    config = run.get("config") or {}
    result = run.get("result") or {}
    noise = config.get("noise", (result.get("config") or {}).get("noise"))
    return noise is not None


def _noise_label(run: dict) -> str:
    config = run.get("config") or {}
    result = run.get("result") or {}
    noise = config.get("noise", (result.get("config") or {}).get("noise"))
    if noise is None:
        return "ideal"
    if isinstance(noise, str):
        return noise
    parts = [noise.get("model", "noise")]
    for key in ("p", "p1", "p2", "readout"):
        if key in noise:
            parts.append(f"{key}={noise[key]}")
    return " ".join(parts)


def compare_runs(runs: list[dict],
                 observables: list[dict] | None = None) -> dict:
    """runs: benchmark_runs rows with result/config as dicts."""
    reference = None
    for run in runs:
        result = run.get("result") or {}
        if _is_platform_run(run) and result.get("status") == "ok" \
                and not _is_noisy(run) and result.get("probabilities") \
                and _distribution(result, run):
            reference = run
            break
    if reference is None:
        candidates = [r for r in runs
                      if _is_platform_run(r)
                      and (r.get("result") or {}).get("status") == "ok"
                      and not _is_noisy(r) and _distribution(r["result"], r)]
        if candidates:
            reference = max(candidates,
                            key=lambda r: r.get("shots") or 0)
    ref_dist = (_distribution(reference["result"], reference)
                if reference else None)

    rows = []
    for run in runs:
        result = run.get("result") or {}
        dist = _distribution(result, run)
        fidelity = tvd = None
        if dist and ref_dist:
            keys = set(dist) | set(ref_dist)
            fidelity = round(sum(math.sqrt(dist.get(k, 0) * ref_dist.get(k, 0))
                                 for k in keys) ** 2, 6)
            tvd = round(0.5 * sum(abs(dist.get(k, 0) - ref_dist.get(k, 0))
                                  for k in keys), 6)
        expectations = {}
        for obs in observables or []:
            value = (result.get("expectations") or {}).get(obs["id"])
            exact = obs.get("expectation_exact")
            expectations[obs["id"]] = {
                "name": obs.get("name"), "value": value,
                "exact": exact,
                "error": (round(abs(value - exact), 10)
                          if value is not None and exact is not None
                          else None)}
        rows.append({
            "expectations": expectations,
            "run_id": run.get("id"),
            "engine": run.get("engine") or result.get("engine"),
            "backend": run.get("backend") or result.get("backend"),
            "status": result.get("status") or run.get("status"),
            "reason": result.get("reason"),
            "shots": run.get("shots") or result.get("shots"),
            "seed": run.get("seed") if run.get("seed") is not None
                    else result.get("seed"),
            "runtime_ms": result.get("runtime_ms"),
            "noise": _noise_label(run),
            "fidelity_vs_ideal": fidelity,
            "tvd_vs_ideal": tvd,
            "is_reference": reference is not None and run is reference,
            "created_at": run.get("created_at"),
        })
    rows.sort(key=lambda r: (r["status"] != "ok", r["noise"] != "ideal",
                             r["engine"] or ""))
    return {
        "reference": ({"engine": reference.get("engine"),
                       "backend": reference.get("backend")}
                      if reference else None),
        "metric": "distribution fidelity (Bhattacharyya^2) and TVD "
                  "against the ideal reference run",
        "runs": rows,
    }
