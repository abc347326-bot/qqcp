"""Schema separation + SVG sanitization tests.

Run: python3 tests/test_schema_and_sanitize.py
(JS sanitizer parity is checked separately with node, see README.)
"""
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "worker"))
import local_server  # noqa: E402
import qasm_tools  # noqa: E402
from svg_sanitize import SvgRejected, sanitize_svg  # noqa: E402

EVIL = """<svg xmlns="http://www.w3.org/2000/svg"
  xmlns:xlink="http://www.w3.org/1999/xlink" onload="alert(1)" width="100">
<script>alert('xss')</script>
<foreignObject><body xmlns="http://www.w3.org/1999/xhtml">
<iframe src="https://evil.example"></iframe></body></foreignObject>
<a xlink:href="javascript:alert(2)"><rect x="0" y="0" width="10" height="10"
  fill="url(https://evil.example/x)" onclick="alert(3)"/></a>
<image href="https://evil.example/track.png"/>
<animate attributeName="href" values="javascript:alert(4)"/>
<text x="5" y="15" style="fill:red">&lt;img src=x onerror=alert(5)&gt;</text>
<circle cx="20" cy="20" r="5" fill="#111"/>
</svg>"""


def test_sanitizer_strips_active_content():
    clean, removed = sanitize_svg(EVIL)
    for bad in ("script", "foreignObject", "iframe", "onload", "onclick",
                "javascript:", "evil.example", "animate", "image", "style="):
        assert bad not in clean, (bad, clean)
    assert "<circle" in clean and "<text" in clean  # drawing survives
    assert "&lt;img" in clean  # text stays text, not markup
    assert removed  # and we can report what was stripped


def test_sanitizer_rejects_doctype_and_non_svg():
    for payload in ('<!DOCTYPE svg [<!ENTITY x "y">]><svg></svg>',
                    "<html><body>hi</body></html>",
                    "<svg><rect></svg>"):
        try:
            sanitize_svg(payload)
        except SvgRejected:
            pass
        else:
            raise AssertionError(f"should have rejected: {payload[:40]}")


def test_generated_circuit_svg_survives_sanitizer():
    result = qasm_tools.analyse(
        (ROOT / "worker/samples/bell.qasm").read_text(), title='bell"><script>')
    clean, removed = sanitize_svg(result["svg"])
    assert "<script" not in clean
    assert clean.count("<rect") >= 3 and "q[1]" in clean


def test_benchmark_run_identity():
    base = {"engine": "qiskit-aer 2.6.3", "backend": "aer-simulator",
            "shots": 1024, "seed": 42, "status": "ok",
            "counts": {"00": 521, "11": 503}}
    same = dict(base, counts={"00": 500, "11": 524})
    other_seed = dict(base, seed=7)
    other_backend = dict(base, backend="ibm_brisbane")
    h = "abc123"
    # Seeded rerun of the same configuration is the same run even if the
    # sampled counts differ; new seed/backend is a new run.
    assert local_server.benchmark_run_id(h, base) == \
        local_server.benchmark_run_id(h, same)
    assert local_server.benchmark_run_id(h, base) != \
        local_server.benchmark_run_id(h, other_seed)
    assert local_server.benchmark_run_id(h, base) != \
        local_server.benchmark_run_id(h, other_backend)


def test_legacy_migration_splits_tables():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(local_server.SCHEMA)
    conn.execute("""CREATE TABLE circuits (
        id TEXT PRIMARY KEY, arxiv_id TEXT, title TEXT, repo_url TEXT,
        commit_sha TEXT, path TEXT, content_hash TEXT,
        num_qubits INT, depth INT, gate_count INT, two_qubit_gates INT,
        metrics_json TEXT, simulation_json TEXT, paper_json TEXT,
        svg_key TEXT, qasm_key TEXT, created_at TEXT)""")
    paper = {"arxiv_id": "2612.00001", "title": "T", "authors": ["A"],
              "published": "2026-12-01", "categories": ["quant-ph"]}
    sim = {"engine": "qiskit-aer 2.6.3", "backend": "aer-simulator",
           "shots": 1024, "seed": 42, "status": "ok", "counts": {"00": 1024}}
    # Same body found in two papers: one body row, two sources, one run.
    for cid, arxiv in (("src1", "2612.00001"), ("src2", "2612.00002")):
        p = dict(paper, arxiv_id=arxiv)
        conn.execute(
            "INSERT INTO circuits VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (cid, arxiv, "T", "https://github.com/x/y", "sha", "c.qasm",
             "hash1", 2, 3, 4, 1, "{}", json.dumps(sim), json.dumps(p),
             "hash1.svg", "hash1.qasm", "2026-12-23 00:00:00"))
    assert local_server.migrate_legacy(conn) is True
    counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
              for t in ("papers", "circuit_bodies", "circuit_sources",
                        "benchmark_runs")}
    assert counts == {"papers": 2, "circuit_bodies": 1,
                      "circuit_sources": 2, "benchmark_runs": 1}, counts
    tables = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    assert "circuits_legacy_v1" in tables and "circuits" not in tables


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
