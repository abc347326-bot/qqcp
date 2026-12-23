"""OpenQASM static analysis, SVG rendering, OpenQASM 3.0 normalisation and
simulation.

Two simulation paths:
  * Qiskit + Aer when installed (the production / GitHub Actions path).
  * A small built-in statevector simulator for a common gate subset, so the
    prototype runs with zero dependencies locally.  It is a fallback, not a
    replacement for Aer: unsupported gates are reported, never silently
    approximated.
"""
from __future__ import annotations

import cmath
import hashlib
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from xml.sax.saxutils import escape

TWO_QUBIT = {"cx", "cz", "swap", "cy", "ch", "crx", "cry", "crz", "cp", "cu", "iswap", "ecr"}
THREE_QUBIT = {"ccx", "cswap"}
SUPPORTED_FALLBACK = {
    "h", "x", "y", "z", "s", "sdg", "t", "tdg", "sx", "rx", "ry", "rz", "p",
    "u", "cx", "cz", "swap", "ccx", "id", "measure", "barrier", "reset",
}

# Gate-name aliases folded at parse time so metrics, simulation, SVG and
# exports all see one name (cnot in a repo must not become a different
# circuit from cx).
GATE_ALIASES = {"cnot": "cx", "ccnot": "ccx", "tof": "ccx", "phase": "p"}

_STMT = re.compile(r"([a-zA-Z_][\w]*)\s*(?:\(([^)]*)\))?\s*(.*?)\s*$")
_QUBIT_REF = re.compile(r"([a-zA-Z_]\w*)\s*(?:\[\s*(\d+)\s*\])?")


@dataclass
class Gate:
    name: str
    qubits: list[int]
    params: list[str] = field(default_factory=list)
    clbits: list[int] = field(default_factory=list)


@dataclass
class Circuit:
    num_qubits: int
    num_clbits: int
    gates: list[Gate]
    source_version: str
    unsupported: list[str] = field(default_factory=list)
    aliases_folded: int = 0
    parameter_names: list[str] = field(default_factory=list)


def _strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"//[^\n]*", "", text)


def parse_qasm(text: str) -> Circuit:
    """Parse the common OpenQASM 2.0 / 3.0 subset found in paper repos.

    Deliberately conservative: custom gate definitions, control flow
    (if/for/while), and unknown statements are recorded in ``unsupported``
    instead of being guessed at.
    """
    version = "3.0" if re.search(r"OPENQASM\s+3", text) else "2.0"
    body = _strip_comments(text)
    # Drop custom gate definitions: gate name(...) q { ... }
    unsupported: list[str] = []
    def _drop_gate(m: re.Match) -> str:
        unsupported.append(f"custom gate definition: {m.group(1)}")
        return ""
    body = re.sub(r"\bgate\s+(\w+)[^{]*\{[^}]*\}", _drop_gate, body)

    qregs: dict[str, tuple[int, int]] = {}  # name -> (offset, size)
    cregs: dict[str, tuple[int, int]] = {}
    gates: list[Gate] = []
    aliases_folded = 0
    parameter_names: list[str] = []

    def resolve(ref: str, regs: dict) -> list[int]:
        m = _QUBIT_REF.fullmatch(ref.strip())
        if not m or m.group(1) not in regs:
            raise ValueError(f"unknown register reference: {ref!r}")
        offset, size = regs[m.group(1)]
        if m.group(2) is None:
            return list(range(offset, offset + size))
        idx = int(m.group(2))
        if idx >= size:
            raise ValueError(f"index out of range: {ref!r}")
        return [offset + idx]

    for raw in body.split(";"):
        stmt = raw.strip()
        if not stmt:
            continue
        low = stmt.lower()
        if low.startswith(("openqasm", "include")):
            continue
        m = re.match(r"(?:qreg|qubit)\s*(?:\[\s*(\d+)\s*\])?\s+(\w+)(?:\s*\[\s*(\d+)\s*\])?$", stmt)
        if m:
            size = int(m.group(1) or m.group(3) or 1)
            qregs[m.group(2)] = (sum(s for _, s in qregs.values()), size)
            continue
        m = re.match(r"(?:creg|bit)\s*(?:\[\s*(\d+)\s*\])?\s+(\w+)(?:\s*\[\s*(\d+)\s*\])?$", stmt)
        if m:
            size = int(m.group(1) or m.group(3) or 1)
            cregs[m.group(2)] = (sum(s for _, s in cregs.values()), size)
            continue
        m = re.match(r"input\s+(?:float|angle)(?:\[\s*(\d+)\s*\])?\s+(\w+)$", stmt)
        if m:
            size = int(m.group(1) or 1)
            if size == 1:
                parameter_names.append(m.group(2))
            else:
                parameter_names.extend(f"{m.group(2)}[{i}]" for i in range(size))
            continue
        if re.match(r"(if|for|while|else|def|let|const|input|output)\b", low):
            unsupported.append(f"control-flow/declaration: {stmt[:60]}")
            continue
        # measure q[0] -> c[0]  /  c[0] = measure q[0]
        m = re.match(r"measure\s+(.+?)\s*->\s*(.+)$", stmt)
        if m:
            qs, cs = resolve(m.group(1), qregs), resolve(m.group(2), cregs)
            for q, c in zip(qs, cs):
                gates.append(Gate("measure", [q], clbits=[c]))
            continue
        m = re.match(r"(.+?)\s*=\s*measure\s+(.+)$", stmt)
        if m:
            qs, cs = resolve(m.group(2), qregs), resolve(m.group(1), cregs)
            for q, c in zip(qs, cs):
                gates.append(Gate("measure", [q], clbits=[c]))
            continue
        m = _STMT.match(stmt)
        if not m:
            unsupported.append(f"unparsed: {stmt[:60]}")
            continue
        raw_name = m.group(1).lower()
        name = GATE_ALIASES.get(raw_name, raw_name)
        if name != raw_name:
            aliases_folded += 1
        params = [p.strip() for p in (m.group(2) or "").split(",") if p.strip()]
        args = [a.strip() for a in m.group(3).split(",") if a.strip()]
        try:
            qubits: list[int] = []
            for a in args:
                qubits.extend(resolve(a, qregs))
        except ValueError:
            unsupported.append(f"unresolved operands: {stmt[:60]}")
            continue
        if name == "barrier":
            gates.append(Gate("barrier", qubits or list(range(sum(s for _, s in qregs.values())))))
        else:
            gates.append(Gate(name, qubits, params))

    nq = sum(s for _, s in qregs.values())
    nc = sum(s for _, s in cregs.values())
    if nq == 0:
        raise ValueError("no qubit register found")
    # Undeclared symbols in gate parameters are parameters too
    # (QASM2-style / generated files often omit input declarations).
    for g in gates:
        for param in g.params:
            for ident in re.findall(r"[A-Za-z_]\w*(?:\[\d+\])?", param):
                if ident not in ("pi", "e") and ident not in parameter_names:
                    parameter_names.append(ident)
    return Circuit(nq, nc, gates, version, unsupported, aliases_folded,
                   parameter_names)


def metrics(c: Circuit) -> dict:
    real = [g for g in c.gates if g.name not in ("barrier",)]
    counts = Counter(g.name for g in real)
    # Greedy layering depth: a gate sits one layer after the last gate
    # touching any of its qubits.
    layer_of_qubit = [0] * c.num_qubits
    depth = 0
    for g in real:
        if not g.qubits:
            continue
        layer = max(layer_of_qubit[q] for q in g.qubits) + 1
        for q in g.qubits:
            layer_of_qubit[q] = layer
        depth = max(depth, layer)
    two = sum(v for k, v in counts.items() if k in TWO_QUBIT)
    warnings = []
    if c.unsupported:
        warnings.append(f"{len(c.unsupported)} unsupported construct(s) recorded")
    if "measure" not in counts:
        warnings.append("no measurement in source; simulator adds measure-all")
    if c.num_qubits > 20:
        warnings.append("statevector simulation skipped above 20 qubits")
    return {
        "num_qubits": c.num_qubits,
        "num_clbits": c.num_clbits,
        "gate_count": len(real),
        "depth": depth,
        "two_qubit_gates": two,
        "two_qubit_ratio": round(two / len(real), 4) if real else 0.0,
        "gate_counts": dict(sorted(counts.items())),
        "source_qasm_version": c.source_version,
        "unsupported": c.unsupported,
        "warnings": warnings,
    }


def to_openqasm3(c: Circuit) -> str:
    lines = ["OPENQASM 3.0;", 'include "stdgates.inc";']
    for name in c.parameter_names:
        if "[" not in name:
            lines.append(f"input float {name};")
    lines.append(f"qubit[{c.num_qubits}] q;")
    if c.num_clbits:
        lines.append(f"bit[{c.num_clbits}] c;")
    for g in c.gates:
        qs = ", ".join(f"q[{q}]" for q in g.qubits)
        if g.name == "measure":
            lines.append(f"c[{g.clbits[0]}] = measure q[{g.qubits[0]}];")
        elif g.name == "barrier":
            lines.append(f"barrier {qs};")
        elif g.params:
            lines.append(f"{g.name}({', '.join(g.params)}) {qs};")
        else:
            lines.append(f"{g.name} {qs};")
    return "\n".join(lines) + "\n"


def to_openqasm2(c: Circuit) -> str:
    """OpenQASM 2.0 export for frameworks whose importer is QASM2-based
    (PennyLane's from_qasm via pennylane-qiskit; Cirq accepts both)."""
    lines = ["OPENQASM 2.0;", 'include "qelib1.inc";',
             f"qreg q[{c.num_qubits}];"]
    if c.num_clbits:
        lines.append(f"creg c[{c.num_clbits}];")
    for g in c.gates:
        qs = ", ".join(f"q[{q}]" for q in g.qubits)
        if g.name == "measure":
            lines.append(f"measure q[{g.qubits[0]}] -> c[{g.clbits[0]}];")
        elif g.name == "barrier":
            lines.append(f"barrier {qs};")
        elif g.params:
            lines.append(f"{g.name}({', '.join(g.params)}) {qs};")
        else:
            lines.append(f"{g.name} {qs};")
    return "\n".join(lines) + "\n"



# ---------------------------------------------------------- canonical form
# Identity (content_hash) is computed on a canonical form, not the raw
# file text, so the same circuit written differently in two repos is one
# body: comments/whitespace vanish in parsing, register names are
# normalised to q/c by construction (the parser resolves them to qubit
# indices), gate aliases fold (cnot->cx), parameter expressions evaluate
# (pi/2 == 1.5707963268), barriers and identity gates drop out, and
# adjacent gates are reordered only where they provably commute.
# What this does NOT do: general unitary equivalence (h;h vs id,
# transpiled forms, qubit relabelling) -- that needs ZX-calculus /
# canonicalisation research and is out of scope; see README.
_DIAGONAL = {"z", "rz", "s", "sdg", "t", "tdg", "p", "cz", "cp", "crz"}
_ROTATION_AXIS = {"rx": "x", "ry": "y", "rz": "z"}


def _canonical_param(expr: str) -> str:
    try:
        value = _eval_param(expr)
    except Exception:
        return re.sub(r"\s+", "", expr)
    if value == 0:
        value = 0.0  # fold -0.0
    return repr(round(value, 10))


def _commutes(a: Gate, b: Gate) -> bool:
    if a.name == "measure" or b.name == "measure":
        return (not set(a.qubits) & set(b.qubits)
                and not set(a.clbits) & set(b.clbits))
    if not set(a.qubits) & set(b.qubits):
        return True
    if a.name in _DIAGONAL and b.name in _DIAGONAL:
        return True
    # Same-axis rotations on the same qubit(s) commute.
    return (_ROTATION_AXIS.get(a.name) is not None
            and _ROTATION_AXIS.get(a.name) == _ROTATION_AXIS.get(b.name)
            and a.qubits == b.qubits)


def _gate_key(g: Gate) -> tuple:
    return (tuple(g.qubits), g.name, tuple(g.params), tuple(g.clbits))


def canonicalise(c: Circuit) -> tuple[Circuit, dict]:
    """Return (canonical circuit, stats).  Meaning-preserving only."""
    stats = {"aliases_folded": c.aliases_folded, "barriers_removed": 0,
             "identities_removed": 0, "commuting_swaps": 0}
    gates: list[Gate] = []
    for g in c.gates:
        name = g.name  # aliases already folded by the parser
        if name == "barrier":
            stats["barriers_removed"] += 1
            continue
        if name == "id":
            stats["identities_removed"] += 1
            continue
        gates.append(Gate(name, list(g.qubits),
                          [_canonical_param(p) for p in g.params],
                          list(g.clbits)))
    # Bubble-sort adjacent commuting gates into a deterministic order.
    # Non-commuting neighbours never swap, so the unitary is unchanged.
    changed = True
    while changed:
        changed = False
        for i in range(len(gates) - 1):
            a, b = gates[i], gates[i + 1]
            if _gate_key(b) < _gate_key(a) and _commutes(a, b):
                gates[i], gates[i + 1] = b, a
                stats["commuting_swaps"] += 1
                changed = True
    return Circuit(c.num_qubits, c.num_clbits, gates, "3.0", []), stats


def canonical_hash(qasm_text: str, c: Circuit) -> tuple[str, str, dict]:
    """(content_hash, canonical_qasm3, stats).

    With unsupported constructs the parser's view is incomplete, so
    identity falls back to comment/whitespace-normalised raw text --
    still better than byte identity, and flagged in the stats.
    """
    if c.unsupported:
        normalised = re.sub(r"\s+", " ", _strip_comments(qasm_text)).strip()
        return (hashlib.sha256(normalised.encode()).hexdigest(),
                to_openqasm3(c),
                {"hash_basis": "text-fallback",
                 "unsupported": len(c.unsupported)})
    canon, stats = canonicalise(c)
    canonical_qasm = to_openqasm3(canon)
    stats["hash_basis"] = "canonical-qasm3"
    return (hashlib.sha256(canonical_qasm.encode()).hexdigest(),
            canonical_qasm, stats)


def structure_hash(c: Circuit) -> tuple[str, str, list[str]]:
    """Ansatz identity: canonical circuit with numeric parameters
    replaced by placeholders theta_0, theta_1, ...

    Placeholders are assigned per distinct parameter value, so tied
    angles (same value reused) stay tied in the structure, while
    VQE/QAOA runs with different optimised angles group together.
    Returns (hash, structure_qasm, parameter_values_in_placeholder_order).
    """
    canon, _ = canonicalise(c)
    placeholders: dict[str, str] = {}
    values: list[str] = []
    gates = []
    for g in canon.gates:
        params = []
        for param in g.params:
            if param not in placeholders:
                placeholders[param] = f"theta_{len(values)}"
                values.append(param)
            params.append(placeholders[param])
        gates.append(Gate(g.name, list(g.qubits), params, list(g.clbits)))
    structure_qasm = to_openqasm3(
        Circuit(canon.num_qubits, canon.num_clbits, gates, "3.0", []))
    return (hashlib.sha256(structure_qasm.encode()).hexdigest(),
            structure_qasm, values)


def render_svg(c: Circuit, title: str = "circuit") -> str:
    gates = [g for g in c.gates if g.name != "barrier"]
    col_w, row_h, left, top = 54, 44, 56, 34
    width = left + max(len(gates), 1) * col_w + 24
    height = top + c.num_qubits * row_h + 16
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
           f'viewBox="0 0 {width} {height}" font-family="monospace">',
           f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
           f'<text x="12" y="20" font-size="13" fill="#111">{escape(title)}</text>']
    for q in range(c.num_qubits):
        y = top + q * row_h + row_h // 2
        out.append(f'<line x1="{left - 14}" y1="{y}" x2="{width - 16}" y2="{y}" stroke="#999"/>')
        out.append(f'<text x="10" y="{y + 4}" font-size="12" fill="#333">q[{q}]</text>')
    for i, g in enumerate(gates):
        x = left + i * col_w + col_w // 2
        ys = [top + q * row_h + row_h // 2 for q in g.qubits]
        if len(ys) > 1:
            out.append(f'<line x1="{x}" y1="{min(ys)}" x2="{x}" y2="{max(ys)}" stroke="#111"/>')
        for j, (q, y) in enumerate(zip(g.qubits, ys)):
            if g.name in TWO_QUBIT | THREE_QUBIT and j < len(ys) - 1:
                out.append(f'<circle cx="{x}" cy="{y}" r="4" fill="#111"/>')
            elif g.name == "cx" and j == len(ys) - 1:
                out.append(f'<circle cx="{x}" cy="{y}" r="10" fill="none" stroke="#111"/>'
                           f'<line x1="{x - 10}" y1="{y}" x2="{x + 10}" y2="{y}" stroke="#111"/>'
                           f'<line x1="{x}" y1="{y - 10}" x2="{x}" y2="{y + 10}" stroke="#111"/>')
            elif g.name == "swap":
                out.append(f'<path d="M{x-7},{y-7} L{x+7},{y+7} M{x+7},{y-7} L{x-7},{y+7}" stroke="#111"/>')
            else:
                label = "M" if g.name == "measure" else g.name.upper()
                fill = "#eef4ff" if g.name != "measure" else "#fff3e0"
                out.append(f'<rect x="{x - 17}" y="{y - 14}" width="34" height="28" rx="4" '
                           f'fill="{fill}" stroke="#111"/>'
                           f'<text x="{x}" y="{y + 4}" font-size="11" text-anchor="middle" '
                           f'fill="#111">{escape(label)}</text>')
    out.append("</svg>")
    return "\n".join(out)


# ---------------------------------------------------------------- simulation
def _eval_param(expr: str) -> float:
    expr = expr.replace("pi", "math.pi").replace("^", "**")
    if not re.fullmatch(r"[0-9eE\.\+\-\*/\(\) mathpi]+", expr):
        raise ValueError(f"unsafe parameter expression: {expr!r}")
    return float(eval(expr, {"__builtins__": {}}, {"math": math}))  # noqa: S307 - charset-checked


def bind_parameters(c: Circuit, values: dict) -> Circuit:
    """Substitute optimal parameter values, returning a numeric circuit.

    values maps parameter name -> float, or name -> list for indexed
    parameters (theta[0]...).  Raises KeyError for unbound parameters.
    """
    def lookup(ident: str) -> float:
        m = re.fullmatch(r"(\w+)\[(\d+)\]", ident)
        if m:
            return float(values[m.group(1)][int(m.group(2))])
        return float(values[ident])

    gates = []
    for g in c.gates:
        params = []
        for param in g.params:
            expr = param
            for ident in sorted(set(re.findall(
                    r"[A-Za-z_]\w*(?:\[\d+\])?", param)), key=len,
                    reverse=True):
                if ident in ("pi", "e"):
                    continue
                expr = expr.replace(ident, repr(lookup(ident)))
            params.append(repr(_eval_param(expr)))
        gates.append(Gate(g.name, list(g.qubits), params, list(g.clbits)))
    return Circuit(c.num_qubits, c.num_clbits, gates, c.source_version,
                   list(c.unsupported), c.aliases_folded, [])


def statevector(c: Circuit, initial: int = 0) -> list[complex]:
    """Exact statevector via the built-in simulator (<=20 qubits)."""
    result = _fallback_simulate(c, shots=0, return_state=True,
                                initial=initial)
    if result["status"] != "ok":
        raise ValueError(result.get("reason", "simulation failed"))
    return result["_state"]


def _fallback_simulate(c: Circuit, shots: int,
                       return_state: bool = False,
                       initial: int = 0) -> dict:
    bad = sorted({g.name for g in c.gates} - SUPPORTED_FALLBACK)
    if bad:
        return {"engine": "builtin-statevector", "backend": "statevector", "status": "skipped",
                "reason": f"unsupported gates for fallback: {bad}"}
    n = c.num_qubits
    state = [0j] * (1 << n)
    state[initial] = 1 + 0j
    s2 = 1 / math.sqrt(2)
    single = {
        "h": ((s2, s2), (s2, -s2)), "x": ((0, 1), (1, 0)),
        "y": ((0, -1j), (1j, 0)), "z": ((1, 0), (0, -1)),
        "s": ((1, 0), (0, 1j)), "sdg": ((1, 0), (0, -1j)),
        "t": ((1, 0), (0, cmath.exp(1j * math.pi / 4))),
        "tdg": ((1, 0), (0, cmath.exp(-1j * math.pi / 4))),
        "id": ((1, 0), (0, 1)),
        "sx": (((1 + 1j) / 2, (1 - 1j) / 2), ((1 - 1j) / 2, (1 + 1j) / 2)),
    }

    def apply1(mat, q):
        step = 1 << q
        for base in range(0, 1 << n, step << 1):
            for i in range(base, base + step):
                a, b = state[i], state[i + step]
                state[i] = mat[0][0] * a + mat[0][1] * b
                state[i + step] = mat[1][0] * a + mat[1][1] * b

    for g in c.gates:
        if g.name in ("measure", "barrier"):
            continue
        if g.name == "reset":
            return {"engine": "builtin-statevector", "backend": "statevector", "status": "skipped",
                    "reason": "reset needs Aer / density-matrix path"}
        if g.name in single:
            apply1(single[g.name], g.qubits[0])
        elif g.name in ("rx", "ry", "rz", "p", "u"):
            th = _eval_param(g.params[0])
            if g.name == "rx":
                mat = ((math.cos(th / 2), -1j * math.sin(th / 2)),
                       (-1j * math.sin(th / 2), math.cos(th / 2)))
            elif g.name == "ry":
                mat = ((math.cos(th / 2), -math.sin(th / 2)),
                       (math.sin(th / 2), math.cos(th / 2)))
            elif g.name in ("rz", "p"):
                mat = ((cmath.exp(-1j * th / 2), 0), (0, cmath.exp(1j * th / 2))) \
                    if g.name == "rz" else ((1, 0), (0, cmath.exp(1j * th)))
            else:  # u(theta, phi, lambda)
                phi = _eval_param(g.params[1]) if len(g.params) > 1 else 0.0
                lam = _eval_param(g.params[2]) if len(g.params) > 2 else 0.0
                mat = ((math.cos(th / 2), -cmath.exp(1j * lam) * math.sin(th / 2)),
                       (cmath.exp(1j * phi) * math.sin(th / 2),
                        cmath.exp(1j * (phi + lam)) * math.cos(th / 2)))
            apply1(mat, g.qubits[0])
        elif g.name in ("cx", "cz", "swap", "ccx"):
            ctrls, target = g.qubits[:-1], g.qubits[-1]
            if g.name == "swap":
                a, b = g.qubits
                for i in range(1 << n):
                    if not (i >> a) & 1 and (i >> b) & 1:
                        j = i ^ (1 << a) ^ (1 << b)
                        state[i], state[j] = state[j], state[i]
            else:
                for i in range(1 << n):
                    if all((i >> q) & 1 for q in ctrls):
                        if g.name == "cz":
                            if (i >> target) & 1:
                                state[i] = -state[i]
                        elif not (i >> target) & 1:
                            j = i | (1 << target)
                            state[i], state[j] = state[j], state[i]
    probs = {format(i, f"0{n}b"): round(abs(a) ** 2, 6)
             for i, a in enumerate(state) if abs(a) ** 2 > 1e-9}
    counts = {k: round(v * shots) for k, v in probs.items()}
    if return_state:
        return {"status": "ok", "_state": state}
    return {"engine": "builtin-statevector", "backend": "statevector", "status": "ok", "shots": shots,
            "probabilities": dict(sorted(probs.items())),
            "counts_idealised": counts,
            "note": "exact probabilities; counts are probability x shots, not sampled"}


def simulate(qasm_text: str, c: Circuit, shots: int = 1024, seed: int = 42) -> dict:
    if c.num_qubits > 20:
        return {"engine": "none", "backend": None, "status": "skipped",
                "reason": f"{c.num_qubits} qubits exceeds 20-qubit prototype cap"}
    try:
        import qiskit
        from qiskit import QuantumCircuit
        from qiskit_aer import AerSimulator
    except ImportError:
        return _fallback_simulate(c, shots)
    try:
        if c.source_version.startswith("3"):
            from qiskit import qasm3
            qc = qasm3.loads(qasm_text)
        else:
            qc = QuantumCircuit.from_qasm_str(qasm_text)
        measured = qc.copy()
        if not any(inst.operation.name == "measure" for inst in measured.data):
            measured.measure_all()
        result = AerSimulator(seed_simulator=seed).run(measured, shots=shots).result()
        return {"engine": f"qiskit-aer {qiskit.__version__}", "backend": "aer-simulator", "status": "ok",
                "shots": shots, "seed": seed,
                "counts": dict(sorted(result.get_counts().items()))}
    except Exception as exc:  # Aer rejected it: report, then try fallback
        fb = _fallback_simulate(c, shots)
        fb["aer_error"] = f"{type(exc).__name__}: {exc}"
        return fb


def analyse(qasm_text: str, title: str = "circuit", shots: int = 1024,
            parameters: dict | None = None) -> dict:
    c = parse_qasm(qasm_text)
    content_hash, canonical_qasm, canon_stats = canonical_hash(qasm_text, c)
    struct_hash, structure_qasm, param_values = structure_hash(c)
    m = metrics(c)
    m["canonicalisation"] = canon_stats
    m["parameter_values"] = param_values
    m["is_parameterized"] = bool(c.parameter_names)
    m["parameter_names"] = c.parameter_names
    if c.parameter_names and parameters:
        sim_circuit = bind_parameters(c, parameters)
        simulation = simulate(to_openqasm3(sim_circuit), sim_circuit,
                              shots=shots)
        simulation["bound_parameters"] = parameters
    elif c.parameter_names:
        simulation = {"engine": "none", "backend": None, "status": "skipped",
                      "reason": "parameterized circuit; supply optimal "
                                "parameters to simulate"}
    else:
        simulation = simulate(qasm_text, c, shots=shots)
    return {
        "analysis_version": "2",
        "is_parameterized": bool(c.parameter_names),
        "parameter_names": c.parameter_names,
        "content_hash": content_hash,
        "structure_hash": struct_hash,
        "canonical_qasm3": canonical_qasm,
        "structure_qasm3": structure_qasm,
        "metrics": m,
        "openqasm3": to_openqasm3(c),
        "openqasm2": to_openqasm2(c),
        "svg": render_svg(c, title),
        "simulation": simulation,
    }


_BRAKET_ALIASES = {"cx": "cnot", "ccx": "ccnot"}


def to_braket_qasm(openqasm3_text: str) -> str:
    """Amazon Braket dialect of our normalized OpenQASM 3.

    Measured against amazon-braket-sdk: Braket's interpreter rejects
    `include "stdgates.inc";` (tries to open it as a file) and does not
    define `cx` -- it wants `cnot`.  Other common gates (h/x/y/z/s/t/
    rx/ry/rz/cz/swap) are accepted as-is.
    """
    out = []
    for line in openqasm3_text.splitlines():
        if line.strip().startswith("include"):
            continue
        for src, dst in _BRAKET_ALIASES.items():
            line = re.sub(rf"^\s*{src}(?=\s|\()", dst, line)
        out.append(line)
    return "\n".join(out) + "\n"
