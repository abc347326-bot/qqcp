"""Parameterized QASM, observables, expectation comparison tests.

Run: python3 tests/test_cli_params_observables.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "worker"))
import compare  # noqa: E402
import observables  # noqa: E402
import qasm_tools as qt  # noqa: E402

PARAM_QASM = """OPENQASM 3.0; include "stdgates.inc";
input float theta; input float phi;
qubit[2] q; bit[2] c;
ry(theta) q[0]; ry(phi) q[1]; cx q[0], q[1];
c[0] = measure q[0]; c[1] = measure q[1];"""


def test_parameterized_detection_and_binding():
    r = qt.analyse(PARAM_QASM)
    assert r["is_parameterized"] and r["parameter_names"] == ["theta", "phi"]
    assert r["simulation"]["status"] == "skipped"
    assert "input float theta;" in r["openqasm3"]
    bound = qt.analyse(PARAM_QASM, parameters={"theta": 0.7, "phi": -0.2})
    assert bound["simulation"]["status"] == "ok"
    # Same ansatz as the numeric version: structure hash agrees.
    numeric = qt.analyse(
        "OPENQASM 3.0; qubit[2] q; bit[2] c; ry(0.7) q[0]; ry(-0.2) q[1];"
        " cx q[0],q[1]; c[0]=measure q[0]; c[1]=measure q[1];")
    assert r["structure_hash"] == numeric["structure_hash"]
    assert r["content_hash"] != numeric["content_hash"]


def test_observable_canonical_hash():
    a = observables.observable_hash(
        [{"pauli": "ZZ", "coeff": 0.5}, {"pauli": "ZI", "coeff": -0.5},
         {"pauli": "ZZ", "coeff": 0.5}])
    b = observables.observable_hash(
        [{"pauli": "ZI", "coeff": -0.5}, {"pauli": "ZZ", "coeff": 1.0}])
    assert a == b
    assert observables.parse_terms("ZZ:1.0,ZI:-0.5")[0]["pauli"] == "ZI"


def test_expectation_exact_and_counts():
    bell = qt.parse_qasm(
        "OPENQASM 3.0; qubit[2] q; h q[0]; cx q[0],q[1];")
    assert observables.expectation_exact(
        bell, [{"pauli": "ZZ", "coeff": 1}]) == 1.0
    assert observables.expectation_exact(
        bell, [{"pauli": "XX", "coeff": 1}]) == 1.0
    assert observables.expectation_exact(
        bell, [{"pauli": "YY", "coeff": 1}]) == -1.0
    noisy = observables.expectation_from_counts(
        {"00": 491, "01": 24, "10": 33, "11": 476},
        [{"pauli": "ZZ", "coeff": 1}])
    assert abs(noisy - 0.888671875) < 1e-9
    # X/Y terms are not estimable from computational-basis counts.
    assert observables.expectation_from_counts(
        {"00": 512, "11": 512}, [{"pauli": "XX", "coeff": 1}]) is None


def test_compare_expectation_error():
    obs = [{"id": "obs1", "name": "ZZ", "terms": [{"pauli": "ZZ", "coeff": 1}],
            "expectation_exact": 1.0}]
    runs = [
        {"id": "a", "engine": "builtin", "backend": "statevector",
         "shots": 1024, "config": {"noise": None},
         "result": {"status": "ok", "probabilities": {"00": 0.5, "11": 0.5},
                    "expectations": {"obs1": 1.0}}},
        {"id": "b", "engine": "aer", "backend": "noise", "shots": 1024,
         "config": {"noise": {"model": "depolarizing"}},
         "result": {"status": "ok",
                    "counts": {"00": 491, "01": 24, "10": 33, "11": 476},
                    "expectations": {"obs1": 0.888671875}}},
    ]
    out = compare.compare_runs(runs, obs)
    by_id = {r["run_id"]: r for r in out["runs"]}
    assert by_id["a"]["expectations"]["obs1"]["error"] == 0.0
    assert abs(by_id["b"]["expectations"]["obs1"]["error"]
               - 0.111328125) < 1e-9


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
