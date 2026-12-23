"""Hamiltonian observables: canonical form, hash, expectation values.

A Hamiltonian is a Pauli sum: [{"pauli": "ZZ", "coeff": 1.0}, ...].
Pauli string position i acts on qubit i (left to right, q0 first) --
stated explicitly because conventions differ across frameworks.

Canonical form: terms merged by Pauli string, zero coefficients
dropped, coefficients rounded to 10 decimals, sorted by Pauli string.
The hash is over that canonical JSON, so term order and split
coefficients (0.5 ZZ + 0.5 ZZ) do not create distinct observables.
"""
from __future__ import annotations

import hashlib
import json
import re

try:
    import qasm_tools
except ImportError:  # package import
    from . import qasm_tools  # type: ignore


def canonical_terms(terms: list[dict]) -> list[dict]:
    merged: dict[str, float] = {}
    width = None
    for term in terms:
        pauli = str(term["pauli"]).upper().strip()
        if not re.fullmatch(r"[IXYZ]+", pauli):
            raise ValueError(f"invalid Pauli string: {pauli!r}")
        if width is None:
            width = len(pauli)
        elif len(pauli) != width:
            raise ValueError("Pauli strings must all have the same width")
        merged[pauli] = merged.get(pauli, 0.0) + float(term["coeff"])
    out = [{"pauli": p, "coeff": round(c, 10)}
           for p, c in sorted(merged.items()) if abs(round(c, 10)) > 0]
    if not out:
        raise ValueError("Hamiltonian has no non-zero terms")
    return out


def observable_hash(terms: list[dict]) -> str:
    canonical = json.dumps(canonical_terms(terms), separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def parse_terms(text: str) -> list[dict]:
    """Parse 'ZZ:1.0,ZI:-0.5,IX:0.25' CLI shorthand."""
    terms = []
    for part in text.split(","):
        pauli, coeff = part.rsplit(":", 1)
        terms.append({"pauli": pauli.strip(), "coeff": float(coeff)})
    return canonical_terms(terms)


def _pauli_expectation(state: list[complex], pauli: str) -> float:
    n = len(pauli)
    total = 0j
    for i, amp in enumerate(state):
        if amp == 0:
            continue
        j, phase = i, 1 + 0j
        for q, p in enumerate(pauli):
            bit = (i >> q) & 1
            if p == "Z" and bit:
                phase = -phase
            elif p == "X":
                j ^= (1 << q)
            elif p == "Y":
                j ^= (1 << q)
                phase *= 1j if bit == 0 else -1j
        total += amp.conjugate() * phase * state[j]
    return total.real


def expectation_exact(circuit, terms: list[dict],
                      parameters: dict | None = None) -> float:
    """Exact <psi|H|psi> from the built-in statevector."""
    c = circuit
    if c.parameter_names:
        if not parameters:
            raise ValueError("parameterized circuit needs parameter values")
        c = qasm_tools.bind_parameters(c, parameters)
    terms = canonical_terms(terms)
    if len(terms[0]["pauli"]) != c.num_qubits:
        raise ValueError(
            f"observable width {len(terms[0]['pauli'])} != "
            f"{c.num_qubits} qubits")
    state = qasm_tools.statevector(c)
    return round(sum(t["coeff"] * _pauli_expectation(state, t["pauli"])
                     for t in terms), 10)


def expectation_from_counts(counts: dict, terms: list[dict]) -> float | None:
    """Expectation from sampled counts; only diagonal (I/Z) terms are
    estimable from computational-basis counts.  Returns None if the
    Hamiltonian has X/Y terms (needs basis-change measurements)."""
    terms = canonical_terms(terms)
    if any(set(t["pauli"]) - {"I", "Z"} for t in terms):
        return None
    total_shots = sum(counts.values())
    if not total_shots:
        return None
    n = len(terms[0]["pauli"])
    value = 0.0
    for bitstring, count in counts.items():
        # counts keys: leftmost char is the highest qubit in our
        # simulator's format(i, '0nb'); qubit q is bit q of i.
        bits = bitstring.zfill(n)
        for t in terms:
            sign = 1
            for q, p in enumerate(t["pauli"]):
                if p == "Z" and bits[n - 1 - q] == "1":
                    sign = -sign
            value += t["coeff"] * sign * count / total_shots
    return round(value, 10)
