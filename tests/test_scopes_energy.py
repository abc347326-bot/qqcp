"""Scope ranks and energy-verification logic (offline).

Run: python3 tests/test_scopes_energy.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "worker"))


def test_role_rank_order():
    import local_server
    assert local_server.ROLE_RANK["user"] < local_server.ROLE_RANK["worker"]
    assert local_server.ROLE_RANK["worker"] < local_server.ROLE_RANK["admin"]


def test_energy_verification_in_build_record():
    import pipeline
    paper = {"arxiv_id": "2612.1", "title": "t", "authors": [],
             "published": "", "categories": [], "abs_url": ""}
    repo = {"repo_url": None, "commit_sha": None, "license_file": None,
            "license_text": None}
    qasm = {"path": "a.qasm", "text":
            "OPENQASM 3.0; input float theta; qubit[2] q; bit[2] c;"
            " ry(theta) q[0]; cx q[0],q[1];"
            " c[0]=measure q[0]; c[1]=measure q[1];"}
    specs = [{"name": "ZZ", "terms": [{"pauli": "ZZ", "coeff": 1.0}]}]
    # theta=0 -> |00>, <ZZ>=1 exactly.
    honest = pipeline.build_record(
        paper, repo, qasm,
        parameters={"values": {"theta": 0.0}, "energy": 1.0},
        observable_specs=specs)
    assert honest["energy_verified"] is True
    assert honest["verified_energy"] == 1.0
    fake = pipeline.build_record(
        paper, repo, qasm,
        parameters={"values": {"theta": 0.0}, "energy": -99.0},
        observable_specs=specs)
    assert fake["energy_verified"] is False


def _upsert_body(conn, params_key, best, verified, verified_energy):
    import local_server
    conn.execute(local_server.BODY_UPSERT_SQL, (
        "h" * 64, "s" * 64, 2, 2, 3, 4, 1, "{}", "2",
        "h.svg", "h.qasm", None, None, 1, params_key, None,
        best, verified, verified_energy))


def _body(conn):
    return conn.execute(
        "SELECT parameters_key, best_energy, energy_verified,"
        " verified_energy FROM circuit_bodies").fetchone()


def test_energy_merge_is_atomic():
    """An unverified claim must not inherit a verified flag.

    Regression: min(best_energy) + max(energy_verified) merged the
    fields independently, so honest E=1.0 followed by a fake claim of
    -99 for the same body ranked -99 as verified.
    """
    import sqlite3
    import local_server
    for order in ("honest-first", "fake-first"):
        conn = sqlite3.connect(":memory:")
        conn.executescript(local_server.SCHEMA)
        honest = ("honest.parameters.json", 1.0, 1, 1.0)
        fake = ("fake.parameters.json", -99.0, 0, None)
        for row in (honest, fake) if order == "honest-first" \
                else (fake, honest):
            _upsert_body(conn, *row)
        assert _body(conn) == honest, (order, _body(conn))
        # A lower verified energy does displace it, params included.
        better = ("better.parameters.json", 0.5, 1, 0.5)
        _upsert_body(conn, *better)
        assert _body(conn) == better
        # A higher verified energy does not.
        _upsert_body(conn, "worse.parameters.json", 0.9, 1, 0.9)
        assert _body(conn) == better
        conn.close()


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
