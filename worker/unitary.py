"""Unitary-equivalence linking between circuit bodies.

Two circuits are the same computation if their unitaries agree up to
global phase -- regardless of gate decomposition, transpilation, or
how the author wrote them.  We compute the full unitary by applying
the circuit to every basis state (2^n statevectors), canonicalise
global phase (divide by the phase of the largest-magnitude entry),
round, and hash.  Equal hash => mathematically identical unitary
(within rounding), so bodies sharing a unitary_hash are linked as
equivalent even when content_hash/structure_hash differ.

Cost is exponential: capped at 10 qubits (1024x1024 matrix).  Above
that, equivalence needs ZX-calculus / decision diagrams -- the hash
is simply absent and no equivalence is claimed.  Measurements and
reset make a circuit non-unitary; those are excluded (measure gates
are ignored, reset/unsupported gates disqualify).
"""
from __future__ import annotations

import cmath
import hashlib
import json

try:
    import qasm_tools
except ImportError:
    from . import qasm_tools  # type: ignore

MAX_QUBITS = 10


def unitary_matrix(circuit, parameters: dict | None = None):
    c = circuit
    if c.parameter_names:
        if not parameters:
            return None
        c = qasm_tools.bind_parameters(c, parameters)
    if c.num_qubits > MAX_QUBITS or c.unsupported:
        return None
    if any(g.name == "reset" for g in c.gates):
        return None
    n = c.num_qubits
    columns = []
    try:
        for basis in range(1 << n):
            columns.append(qasm_tools.statevector(c, initial=basis))
    except ValueError:
        return None
    # matrix[row][col]
    return [[columns[col][row] for col in range(1 << n)]
            for row in range(1 << n)]


def unitary_hash(circuit, parameters: dict | None = None) -> str | None:
    matrix = unitary_matrix(circuit, parameters)
    if matrix is None:
        return None
    flat = [z for row in matrix for z in row]
    pivot = max(flat, key=abs)
    if abs(pivot) < 1e-12:
        return None
    phase = pivot / abs(pivot)
    canonical = []
    for z in flat:
        w = z / phase
        re = round(w.real, 8) + 0.0
        im = round(w.imag, 8) + 0.0
        canonical.append([re, im])
    payload = json.dumps({"n": circuit.num_qubits, "u": canonical},
                         separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def equivalent(circuit_a, circuit_b,
               parameters_a: dict | None = None,
               parameters_b: dict | None = None) -> bool | None:
    """True/False when both hashes computable, None when undecidable
    by this method (too large / non-unitary / unbound parameters)."""
    ha = unitary_hash(circuit_a, parameters_a)
    hb = unitary_hash(circuit_b, parameters_b)
    if ha is None or hb is None:
        return None
    return ha == hb
