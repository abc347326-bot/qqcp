"""Compare hardening: poisoned counts, reference hijack, endianness,
SVG tspan/clipPath.

Run: python3 tests/test_compare_hardening.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
from compare import compare_runs  # noqa: E402
from svg_sanitize import sanitize_svg  # noqa: E402


def _run(engine, counts=None, probs=None, community=False, shots=1024,
         config=None):
    result = {"engine": engine, "status": "ok", "shots": shots,
              "config": config or {}}
    if counts is not None:
        result["counts"] = counts
    if probs is not None:
        result["probabilities"] = probs
    run = {"id": engine, "engine": engine, "shots": shots,
           "config": config or {}, "result": result}
    if community:
        run["contributed_by"] = "mallory"
        run["config"] = {**(config or {}), "community": True}
        result["config"] = run["config"]
    return run


def test_negative_counts_do_not_crash():
    runs = [_run("builtin-statevector", probs={"00": 0.5, "11": 0.5}),
            _run("evil", counts={"00": -5, "11": 100}, community=True),
            _run("nan", counts={"00": float("nan"), "11": 1},
                 community=True)]
    out = compare_runs(runs)
    by_engine = {r["engine"]: r for r in out["runs"]}
    assert by_engine["evil"]["fidelity_vs_ideal"] is None
    assert by_engine["nan"]["fidelity_vs_ideal"] is None


def test_community_cannot_hijack_reference():
    runs = [_run("builtin-statevector", probs={"00": 0.5, "11": 0.5}),
            _run("fake-ideal", counts={"00": 1_000_000},
                 community=True, shots=1_000_000)]
    out = compare_runs(runs)
    assert out["reference"]["engine"] == "builtin-statevector"
    fake = [r for r in out["runs"] if r["engine"] == "fake-ideal"][0]
    assert fake["is_reference"] is False
    assert fake["fidelity_vs_ideal"] == 0.5


def test_little_endian_keys_reversed():
    # Reference (big-endian): |10> with prob 1 (q1=1, q0=0).
    # Cirq-style little-endian key for the same state is "01".
    runs = [_run("builtin-statevector", probs={"10": 1.0}),
            _run("cirq", counts={"01": 1024}, community=True)]
    out = compare_runs(runs)
    cirq = [r for r in out["runs"] if r["engine"] == "cirq"][0]
    assert cirq["fidelity_vs_ideal"] == 1.0
    # Explicit bit_order overrides the engine-name default.
    runs[1] = _run("cirq", counts={"10": 1024}, community=True,
                   config={"bit_order": "big"})
    out = compare_runs(runs)
    cirq = [r for r in out["runs"] if r["engine"] == "cirq"][0]
    assert cirq["fidelity_vs_ideal"] == 1.0


def test_svg_tspan_and_clippath_survive():
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 50">'
           '<defs><clipPath id="c1"><rect x="0" y="0" width="50" '
           'height="50"/></clipPath></defs>'
           '<g clip-path="url(#c1)"><text x="5" y="20">'
           '<tspan dx="2">H</tspan></text></g>'
           '<rect fill="url(http://evil.example/x)"/></svg>')
    clean, removed = sanitize_svg(svg)
    assert "<tspan" in clean and "<clipPath" in clean
    assert 'clip-path="url(#c1)"' in clean
    assert "evil.example" not in clean


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
