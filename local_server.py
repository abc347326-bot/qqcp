#!/usr/bin/env python3
"""Local stand-in for the production Web/API + data layers.

Production mapping (same HTTP contract, see web/functions/ and
web/supabase/schema.sql):
  SQLite papers/circuit_bodies/circuit_sources/benchmark_runs
                                  -> the same four Supabase tables
  data/objects/<hash>.svg/.qasm   -> Cloudflare R2 objects (content-addressed)
  POST /api/ingest (bearer token) -> Cloudflare Pages Function
  GET  /api/badge/<id>.svg        -> Pages Function + edge cache

Schema v2 separates the circuit body (one row per distinct QASM, with its
metrics and object keys), provenance (one row per paper/repo occurrence),
and benchmark results (append-only runs per body).  A v1 database with a
single `circuits` table is migrated in place on startup.

SVGs are sanitized at ingest (svg_sanitize.py) and served with a sandbox
CSP; the frontend shows them via <img>, never innerHTML.

Run:  PLATFORM_API_TOKEN=dev-token python3 local_server.py   # port 8787
Then: python3 worker/pipeline.py demo
"""
from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import secrets
import sqlite3
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).parent
sys.path.insert(0, str(ROOT))
from compare import compare_runs
from leaderboard import citation_bibtex, rank_vqe_energy  # noqa: E402
from snippets import framework_snippets  # noqa: E402
from rate_limit import RateLimiter  # noqa: E402
import signed_url  # noqa: E402

RATE_LIMITER = RateLimiter()
SIGNING_SECRET = os.environ.get("SIGNING_SECRET", "")
sys.path.insert(0, str(ROOT / "worker"))
from qasm_tools import to_braket_qasm  # noqa: E402
import weights as weights_mod  # noqa: E402
from svg_sanitize import SvgRejected, sanitize_svg  # noqa: E402

DATA = ROOT / "data"
OBJECTS = DATA / "objects"
TOKEN = os.environ.get("PLATFORM_API_TOKEN", "dev-token")
MAX_BODY = 2_000_000  # production: larger payloads go direct-to-R2, see README
SVG_HEADERS = {
    "Cache-Control": "public, max-age=31536000, immutable",
    # Even a sanitized SVG must not script in our origin if opened directly.
    "Content-Security-Policy": "default-src 'none'; sandbox",
    "X-Content-Type-Options": "nosniff",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS papers (
    arxiv_id TEXT PRIMARY KEY, title TEXT NOT NULL,
    authors_json TEXT NOT NULL DEFAULT '[]', published TEXT,
    categories_json TEXT NOT NULL DEFAULT '[]');
CREATE TABLE IF NOT EXISTS circuit_bodies (
    content_hash TEXT PRIMARY KEY, structure_hash TEXT,
    num_qubits INT NOT NULL, num_clbits INT NOT NULL DEFAULT 0,
    depth INT NOT NULL, gate_count INT NOT NULL, two_qubit_gates INT NOT NULL,
    metrics_json TEXT NOT NULL, analysis_version TEXT NOT NULL DEFAULT '1',
    svg_key TEXT NOT NULL, qasm_key TEXT NOT NULL,
    qasm2_key TEXT, og_key TEXT,
    is_parameterized INT NOT NULL DEFAULT 0, parameters_key TEXT,
    unitary_hash TEXT, weights_key TEXT, weights_meta_json TEXT,
    best_energy REAL, energy_verified INT NOT NULL DEFAULT 0,
    verified_energy REAL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS circuit_sources (
    id TEXT PRIMARY KEY,
    arxiv_id TEXT NOT NULL REFERENCES papers(arxiv_id),
    body_hash TEXT NOT NULL REFERENCES circuit_bodies(content_hash),
    repo_url TEXT, commit_sha TEXT, path TEXT NOT NULL, license_file TEXT,
    license_spdx TEXT, commercial_use TEXT NOT NULL DEFAULT 'unknown',
    discovered_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE UNIQUE INDEX IF NOT EXISTS circuit_sources_identity_idx
    ON circuit_sources (arxiv_id, coalesce(repo_url,''), coalesce(commit_sha,''),
                        path, body_hash);
CREATE TABLE IF NOT EXISTS benchmark_runs (
    id TEXT PRIMARY KEY,
    body_hash TEXT NOT NULL REFERENCES circuit_bodies(content_hash),
    engine TEXT NOT NULL, backend TEXT, shots INT, seed INT,
    status TEXT NOT NULL, config_json TEXT NOT NULL DEFAULT '{}',
    external_job_id TEXT,
    result_json TEXT NOT NULL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS circuit_bodies_structure_idx
    ON circuit_bodies(structure_hash);
CREATE INDEX IF NOT EXISTS benchmark_runs_body_status_idx
    ON benchmark_runs(body_hash, status);
CREATE INDEX IF NOT EXISTS benchmark_runs_body_idx
    ON benchmark_runs (body_hash, created_at DESC);
CREATE TABLE IF NOT EXISTS observables (
    id TEXT NOT NULL, body_hash TEXT NOT NULL
        REFERENCES circuit_bodies(content_hash),
    name TEXT, terms_json TEXT NOT NULL, expectation_exact REAL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (body_hash, id));
CREATE TABLE IF NOT EXISTS claims (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id TEXT NOT NULL REFERENCES circuit_sources(id),
    claimant TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
    note TEXT, correction_qasm TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP, decided_at TEXT);
CREATE TABLE IF NOT EXISTS submissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    submitter TEXT NOT NULL, arxiv_id TEXT NOT NULL, title TEXT NOT NULL,
    qasm TEXT NOT NULL, repo_url TEXT,
    status TEXT NOT NULL DEFAULT 'pending', circuit_id TEXT, note TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP, processed_at TEXT);
CREATE TABLE IF NOT EXISTS api_tokens (
    token_hash TEXT PRIMARY KEY, user_label TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'user',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP, revoked_at TEXT);
"""


# Energy fields merge atomically.  best_energy (claimed), energy_verified,
# verified_energy (recomputed) and parameters_key describe ONE submission;
# merging them independently (min claimed + max verified flag) let an
# unverified -99 claim inherit an earlier honest submission's verified
# flag and top the leaderboard.  The incoming set wins only when it is
# verified and lower than the stored verified energy, or when neither
# side is verified and its claim is lower.  A verified set is never
# displaced by an unverified one, in either arrival order.
_TAKE_INCOMING_ENERGY = """(
    (excluded.energy_verified = 1
     AND excluded.verified_energy IS NOT NULL
     AND (energy_verified = 0 OR verified_energy IS NULL
          OR excluded.verified_energy < verified_energy))
    OR (energy_verified = 0 AND excluded.energy_verified = 0
        AND excluded.best_energy IS NOT NULL
        AND (best_energy IS NULL
             OR excluded.best_energy < best_energy))
    OR (parameters_key IS NULL AND excluded.parameters_key IS NOT NULL
        AND best_energy IS NULL AND excluded.best_energy IS NULL)
  )"""

BODY_UPSERT_SQL = f"""INSERT INTO circuit_bodies
   (content_hash, structure_hash, num_qubits, num_clbits, depth,
    gate_count, two_qubit_gates, metrics_json, analysis_version,
    svg_key, qasm_key, qasm2_key, og_key,
    is_parameterized, parameters_key, unitary_hash, best_energy,
    energy_verified, verified_energy)
   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
   ON CONFLICT(content_hash) DO UPDATE SET
     structure_hash = coalesce(excluded.structure_hash, structure_hash),
     qasm2_key = coalesce(excluded.qasm2_key, qasm2_key),
     og_key = coalesce(excluded.og_key, og_key),
     is_parameterized = excluded.is_parameterized,
     parameters_key = CASE WHEN {_TAKE_INCOMING_ENERGY}
       THEN excluded.parameters_key ELSE parameters_key END,
     unitary_hash = coalesce(excluded.unitary_hash, unitary_hash),
     best_energy = CASE WHEN {_TAKE_INCOMING_ENERGY}
       THEN excluded.best_energy ELSE best_energy END,
     energy_verified = CASE WHEN {_TAKE_INCOMING_ENERGY}
       THEN excluded.energy_verified ELSE energy_verified END,
     verified_energy = CASE WHEN {_TAKE_INCOMING_ENERGY}
       THEN excluded.verified_energy ELSE verified_energy END"""


def benchmark_run_id(content_hash: str, simulation: dict) -> str:
    """Idempotency key for one benchmark configuration.

    Same body + engine + backend + shots + seed + config = same run.
    Without a seed the result itself is part of the identity, so repeated
    unseeded runs accumulate instead of colliding.
    """
    config = {k: v for k, v in simulation.items()
              if k not in ("counts", "probabilities", "counts_idealised",
                           "runtime_ms")}
    identity = [content_hash, simulation.get("engine"), simulation.get("backend"),
                simulation.get("shots"), simulation.get("seed"),
                json.dumps(config, sort_keys=True, separators=(",", ":"))]
    if simulation.get("seed") is None:
        identity.append(json.dumps(
            simulation.get("counts") or simulation.get("probabilities") or {},
            sort_keys=True, separators=(",", ":")))
    return hashlib.sha256("|".join(str(x) for x in identity).encode()).hexdigest()[:32]


def migrate_legacy(conn: sqlite3.Connection) -> bool:
    """Split a v1 single-table database into the v2 tables, in place."""
    tables = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    if "circuits" not in tables:
        return False
    rows = conn.execute("SELECT * FROM circuits").fetchall()
    for row in rows:
        paper = json.loads(row["paper_json"])
        simulation = json.loads(row["simulation_json"])
        conn.execute(
            "INSERT OR IGNORE INTO papers VALUES (?,?,?,?,?)",
            (paper["arxiv_id"], paper["title"],
             json.dumps(paper.get("authors", []), ensure_ascii=False),
             paper.get("published"),
             json.dumps(paper.get("categories", []))))
        conn.execute(
            """INSERT OR IGNORE INTO circuit_bodies
               (content_hash, num_qubits, depth, gate_count, two_qubit_gates,
                metrics_json, svg_key, qasm_key, created_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (row["content_hash"], row["num_qubits"], row["depth"],
             row["gate_count"], row["two_qubit_gates"], row["metrics_json"],
             row["svg_key"], row["qasm_key"], row["created_at"]))
        conn.execute(
            """INSERT OR IGNORE INTO circuit_sources
               (id, arxiv_id, body_hash, repo_url, commit_sha, path, discovered_at)
               VALUES (?,?,?,?,?,?,?)""",
            (row["id"], row["arxiv_id"], row["content_hash"], row["repo_url"],
             row["commit_sha"], row["path"], row["created_at"]))
        conn.execute(
            """INSERT OR IGNORE INTO benchmark_runs
               (id, body_hash, engine, backend, shots, seed, status,
                result_json, created_at) VALUES (?,?,?,?,?,?,?,?,?)""",
            (benchmark_run_id(row["content_hash"], simulation),
             row["content_hash"], simulation.get("engine", "unknown"),
             simulation.get("backend"), simulation.get("shots"),
             simulation.get("seed"), simulation.get("status", "ok"),
             row["simulation_json"], row["created_at"]))
    conn.execute("ALTER TABLE circuits RENAME TO circuits_legacy_v1")
    conn.commit()
    return True


def db() -> sqlite3.Connection:
    DATA.mkdir(exist_ok=True)
    OBJECTS.mkdir(exist_ok=True)
    conn = sqlite3.connect(DATA / "platform.sqlite3", timeout=30)
    conn.row_factory = sqlite3.Row
    # WAL lets readers proceed during a write; busy_timeout turns
    # transient contention into a wait instead of "database is locked".
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(circuit_bodies)")}
    for col in ("qasm2_key", "og_key", "structure_hash", "parameters_key",
                "unitary_hash", "weights_key", "weights_meta_json", "best_energy",
                "energy_verified", "verified_energy"):
        if col not in cols:
            conn.execute(f"ALTER TABLE circuit_bodies ADD COLUMN {col} TEXT")
    if "is_parameterized" not in cols:
        conn.execute("ALTER TABLE circuit_bodies ADD COLUMN "
                     "is_parameterized INT NOT NULL DEFAULT 0")
    for col in ():
        if col not in cols:
            conn.execute(f"ALTER TABLE circuit_bodies ADD COLUMN {col} TEXT")
    rcols = {r[1] for r in conn.execute("PRAGMA table_info(benchmark_runs)")}
    if "external_job_id" not in rcols:
        conn.execute("ALTER TABLE benchmark_runs ADD COLUMN external_job_id TEXT")
    tcols = {r[1] for r in conn.execute("PRAGMA table_info(api_tokens)")}
    if tcols and "role" not in tcols:
        conn.execute("ALTER TABLE api_tokens ADD COLUMN role TEXT "
                     "NOT NULL DEFAULT 'user'")
    if "contributed_by" not in rcols:
        conn.execute("ALTER TABLE benchmark_runs ADD COLUMN contributed_by TEXT")
    scols = {r[1] for r in conn.execute("PRAGMA table_info(circuit_sources)")}
    if "license_spdx" not in scols:
        conn.execute("ALTER TABLE circuit_sources ADD COLUMN license_spdx TEXT")
    if "commercial_use" not in scols:
        conn.execute("ALTER TABLE circuit_sources ADD COLUMN commercial_use "
                     "TEXT NOT NULL DEFAULT 'unknown'")
    migrate_legacy(conn)
    return conn


def badge_svg(row: sqlite3.Row) -> str:
    left, right = "quantum circuit", f"{row['num_qubits']}q · depth {row['depth']}"
    lw, rw = 7 * len(left) + 14, 7 * len(right) + 14
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{lw + rw}" height="20" '
            f'font-family="Verdana,sans-serif" font-size="11">'
            f'<rect width="{lw}" height="20" fill="#555"/>'
            f'<rect x="{lw}" width="{rw}" height="20" fill="#4c6ef5"/>'
            f'<text x="{lw // 2}" y="14" fill="#fff" text-anchor="middle">{left}</text>'
            f'<text x="{lw + rw // 2}" y="14" fill="#fff" text-anchor="middle">{right}</text></svg>')


ENTRY_SELECT = """
SELECT s.id, s.arxiv_id, p.title, s.repo_url, s.commit_sha, s.path,
       s.license_file, s.license_spdx, s.commercial_use,
       b.content_hash, b.structure_hash, b.num_qubits, b.num_clbits, b.depth,
       b.gate_count, b.two_qubit_gates, b.svg_key, b.qasm_key,
       b.qasm2_key, b.og_key, b.is_parameterized, b.parameters_key,
       b.unitary_hash, b.weights_key, b.weights_meta_json, b.best_energy, b.energy_verified, b.verified_energy,
       (SELECT COUNT(*) FROM benchmark_runs r WHERE r.body_hash = b.content_hash)
           AS benchmark_count
FROM circuit_sources s
JOIN papers p ON p.arxiv_id = s.arxiv_id
JOIN circuit_bodies b ON b.content_hash = s.body_hash
"""


ROLE_RANK = {"user": 1, "worker": 2, "admin": 3}


def authorized_identity(headers) -> tuple[str, str] | None:
    """(label, role). Master token is admin; personal tokens carry a
    role: user (submissions/claims/benchmarks), worker (+ ingest,
    hardware, submission processing), admin (+ token issue, claim
    decisions)."""
    auth = headers.get("Authorization", "")
    if auth == f"Bearer {TOKEN}":
        return ("master", "admin")
    if auth.startswith("Bearer qcp_"):
        digest = hashlib.sha256(auth[7:].encode()).hexdigest()
        row = db().execute(
            "SELECT user_label, role FROM api_tokens WHERE token_hash = ? "
            "AND revoked_at IS NULL", (digest,)).fetchone()
        if row:
            return (row["user_label"], row["role"] or "user")
    return None


def authorized_label(headers) -> str | None:
    identity = authorized_identity(headers)
    return identity[0] if identity else None


def has_role(headers, minimum: str) -> bool:
    identity = authorized_identity(headers)
    return bool(identity) and ROLE_RANK[identity[1]] >= ROLE_RANK[minimum]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # keep demo output readable
        print(f"{self.command} {self.path} -> {args[1] if len(args) > 1 else ''}")

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code: int, obj) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode(),
                   "application/json; charset=utf-8")

    def _base_url(self) -> str:
        # PUBLIC_BASE_URL wins in production; otherwise honour the
        # proxy's forwarded proto so citations are https behind TLS.
        public = os.environ.get("PUBLIC_BASE_URL")
        if public:
            return public.rstrip("/")
        proto = self.headers.get("X-Forwarded-Proto", "http")
        if proto not in ("http", "https"):
            proto = "http"
        return f"{proto}://{self.headers.get('Host', '127.0.0.1:8787')}"

    def _share_page(self, title: str, description: str, og_image: str | None,
                    canonical: str, body_html: str):
        """Server-rendered share landing page with OGP/Twitter tags.

        Crawlers (X, Slack) do not run JS, so the tags must be in the
        initial HTML; og:image is an absolute URL to the PNG card.
        """
        e = html.escape
        tags = [
            f'<meta property="og:type" content="article">',
            f'<meta property="og:title" content="{e(title, quote=True)}">',
            f'<meta property="og:description" content="{e(description, quote=True)}">',
            f'<meta property="og:url" content="{e(canonical, quote=True)}">',
            f'<meta name="twitter:card" content="summary_large_image">',
            f'<meta name="twitter:title" content="{e(title, quote=True)}">',
            f'<meta name="twitter:description" content="{e(description, quote=True)}">',
        ]
        if og_image:
            tags.append(f'<meta property="og:image" content="{e(og_image, quote=True)}">')
            tags.append(f'<meta property="og:image:width" content="1200">')
            tags.append(f'<meta property="og:image:height" content="630">')
            tags.append(f'<meta name="twitter:image" content="{e(og_image, quote=True)}">')
        page = ("<!doctype html><html lang=\"ja\"><head><meta charset=\"utf-8\">"
                f"<title>{e(title)}</title>" + "".join(tags) +
                "</head><body style=\"font-family:system-ui,sans-serif;"
                "max-width:900px;margin:2rem auto;padding:0 1rem\">"
                + body_html + "</body></html>")
        return self._send(200, page.encode(), "text/html; charset=utf-8", {
            # Defence in depth: titles/paths are escaped, and the CSP
            # means even a missed escape cannot script in our origin.
            "Content-Security-Policy":
                "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; "
                "base-uri 'none'; form-action 'none'",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
        })

    def _download_allowed(self, url) -> bool:
        """Large payloads: open by default; with
        REQUIRE_SIGNED_DOWNLOADS=1 they need a bearer token or a
        valid HMAC-signed expiring URL."""
        if not os.environ.get("REQUIRE_SIGNED_DOWNLOADS"):
            return True
        if authorized_label(self.headers):
            return True
        qs = parse_qs(url.query)
        return signed_url.verify(
            SIGNING_SECRET, url.path,
            (qs.get("expires") or [None])[0],
            (qs.get("sig") or [None])[0])

    def _rate_limited(self, method: str, path: str) -> bool:
        if os.environ.get("RATE_LIMIT_DISABLED"):
            return False
        client = (self.headers.get("CF-Connecting-IP")
                  or self.client_address[0])
        allowed, retry = RATE_LIMITER.check(client, method, path)
        if allowed:
            return False
        self._send(429, json.dumps(
            {"error": "rate limit exceeded", "retry_after": retry}).encode(),
            "application/json", {"Retry-After": str(retry)})
        return True

    def do_POST(self):
        path = urlparse(self.path).path
        if path.startswith("/api/") and self._rate_limited("POST", path):
            return
        if path in ("/api/hardware/submit", "/api/hardware/complete"):
            return self._hardware_post(path)
        if path in ("/api/tokens", "/api/submissions") or (
                path.startswith("/api/submissions/")
                and path.endswith("/complete")) or (
                path.startswith("/api/circuits/") and path.rsplit("/", 1)[-1]
                in ("observables", "weights", "claims", "benchmarks",
                    "signed-url")) or (
                path.startswith("/api/claims/") and path.endswith("/decide")):
            return self._misc_post(path)
        if path != "/api/ingest":
            return self._json(404, {"error": "not found"})
        if not has_role(self.headers, "worker"):
            return self._json(403, {"error": "worker role required"})
        length = int(self.headers.get("Content-Length", 0))
        if length > MAX_BODY:
            return self._json(413, {"error": "payload too large; use direct-to-R2 upload"})
        try:
            rec = json.loads(self.rfile.read(length))
            m, paper, src = rec["metrics"], rec["paper"], rec["source"]
            content_hash = rec["content_hash"]
            simulations = rec.get("simulations") or [rec["simulation"]]
        except Exception as exc:
            return self._json(400, {"error": f"invalid record: {exc}"})
        # Sanitize before storage: nothing scriptable reaches the object
        # store, whatever the worker (or a compromised token) sent.
        try:
            clean_svg, removed = sanitize_svg(rec["svg"])
        except SvgRejected as exc:
            return self._json(400, {"error": f"svg rejected: {exc}"})
        OBJECTS.mkdir(parents=True, exist_ok=True)
        svg_key, qasm_key = f"{content_hash}.svg", f"{content_hash}.qasm"
        qasm2_key = f"{content_hash}.qasm2"
        # Object writes are deferred until after the DB commit: a DB
        # failure must not leave orphan files in the object store.
        # (Content-addressed keys make the flush itself idempotent.)
        pending_objects: list[tuple[str, bytes]] = [
            (svg_key, clean_svg.encode()),
            (qasm_key, rec["openqasm3"].encode())]
        if rec.get("openqasm2"):
            pending_objects.append((qasm2_key, rec["openqasm2"].encode()))
        og_key = None
        if rec.get("og_png_base64"):
            try:
                og_png = base64.b64decode(rec["og_png_base64"], validate=True)
            except Exception:
                return self._json(400, {"error": "og_png_base64 is not base64"})
            if not og_png.startswith(b"\x89PNG\r\n\x1a\n") or len(og_png) > 1_000_000:
                return self._json(400, {"error": "og image is not a PNG <= 1MB"})
            og_key = f"{content_hash}.og.png"
            pending_objects.append((og_key, og_png))

        parameters_key = None
        if rec.get("parameters") is not None:
            # Content-addressed: a later submission for the same body must
            # not overwrite the parameters the stored energy refers to.
            params_json = json.dumps(rec["parameters"],
                                     ensure_ascii=False, indent=2,
                                     sort_keys=True)
            digest = hashlib.sha256(params_json.encode()).hexdigest()[:16]
            parameters_key = f"{content_hash}.parameters.{digest}.json"
            pending_objects.append((parameters_key, params_json.encode()))
        source_id = hashlib.sha256(
            f"{paper['arxiv_id']}|{src.get('repo_url')}|{src.get('commit_sha')}|"
            f"{src['path']}|{content_hash}".encode()).hexdigest()[:16]
        conn = db()
        conn.execute(
            "INSERT OR IGNORE INTO papers VALUES (?,?,?,?,?)",
            (paper["arxiv_id"], paper["title"],
             json.dumps(paper.get("authors", []), ensure_ascii=False),
             paper.get("published"),
             json.dumps(paper.get("categories", []))))
        body_existed = conn.execute(
            "SELECT 1 FROM circuit_bodies WHERE content_hash = ?",
            (content_hash,)).fetchone() is not None
        body_cur = conn.execute(
            BODY_UPSERT_SQL,
            (content_hash, rec.get("structure_hash"),
             m["num_qubits"], m.get("num_clbits", 0), m["depth"],
             m["gate_count"], m["two_qubit_gates"], json.dumps(m),
             rec.get("analysis_version", "1"), svg_key, qasm_key,
             qasm2_key if rec.get("openqasm2") else None, og_key,
             1 if rec.get("is_parameterized") else 0, parameters_key,
             rec.get("unitary_hash"),
             (rec.get("parameters") or {}).get("energy"),
             1 if rec.get("energy_verified") else 0,
             rec.get("verified_energy")))
        source_cur = conn.execute(
            """INSERT OR IGNORE INTO circuit_sources
               (id, arxiv_id, body_hash, repo_url, commit_sha, path,
                license_file, license_spdx, commercial_use)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (source_id, paper["arxiv_id"], content_hash, src.get("repo_url"),
             src.get("commit_sha"), src["path"], src.get("license_file"),
             src.get("license_spdx"), src.get("commercial_use", "unknown")))
        run_ids, runs_created = [], 0
        for simulation in simulations:
            run_id = benchmark_run_id(content_hash, simulation)
            run_ids.append(run_id)
            run_cur = conn.execute(
                """INSERT OR IGNORE INTO benchmark_runs
                   (id, body_hash, engine, backend, shots, seed, status,
                    config_json, result_json) VALUES (?,?,?,?,?,?,?,?,?)""",
                (run_id, content_hash, simulation.get("engine", "unknown"),
                 simulation.get("backend"), simulation.get("shots"),
                 simulation.get("seed"), simulation.get("status", "ok"),
                 json.dumps(simulation.get("config", {})),
                 json.dumps(simulation, ensure_ascii=False)))
            runs_created += bool(run_cur.rowcount)
        for obs in rec.get("observables") or []:
            conn.execute(
                """INSERT OR REPLACE INTO observables
                   (id, body_hash, name, terms_json, expectation_exact)
                   VALUES (?,?,?,?,?)""",
                (obs["id"], content_hash, obs.get("name"),
                 json.dumps(obs["terms"]), obs.get("expectation_exact")))
        conn.commit()
        for key, data in pending_objects:
            (OBJECTS / key).write_bytes(data)
        created = bool(source_cur.rowcount)
        self._json(201 if created else 200, {
            "id": source_id, "created": created,
            "body_created": not body_existed,
            "benchmark_created": runs_created > 0,
            "benchmark_runs_created": runs_created,
            "benchmark_run_id": run_ids[0] if run_ids else None,
            "benchmark_run_ids": run_ids,
            "svg_removed": removed,
            "badge_url": f"/api/badge/{source_id}.svg"})

    def _hardware_post(self, path):
        """Async hardware job state machine:
        submit -> benchmark_runs row status='submitted' + external_job_id
        complete -> same row updated to status='ok'/'error' with counts.
        Duplicate pending job for same body+engine is refused, and
        completing twice is idempotent."""
        if not has_role(self.headers, "worker"):
            return self._json(403, {"error": "worker role required"})
        length = int(self.headers.get("Content-Length", 0))
        try:
            payload = json.loads(self.rfile.read(length))
        except Exception as exc:
            return self._json(400, {"error": f"invalid json: {exc}"})
        conn = db()
        if path == "/api/hardware/submit":
            row = conn.execute(ENTRY_SELECT + "WHERE s.id = ?",
                               (payload.get("circuit_id"),)).fetchone()
            if not row:
                return self._json(404, {"error": "circuit not found"})
            pending = conn.execute(
                "SELECT id FROM benchmark_runs WHERE body_hash = ? "
                "AND engine = ? AND status = 'submitted'",
                (row["content_hash"], payload.get("engine"))).fetchone()
            if pending:
                return self._json(409, {
                    "error": "pending job already exists for this body+engine",
                    "run_id": pending["id"]})
            run_id = hashlib.sha256(
                f"hw|{row['content_hash']}|{payload.get('external_job_id')}"
                .encode()).hexdigest()[:32]
            result = {"engine": payload.get("engine"),
                      "backend": payload.get("backend"),
                      "status": "submitted",
                      "shots": payload.get("shots"),
                      "external_job_id": payload.get("external_job_id"),
                      "config": payload.get("config", {})}
            conn.execute(
                """INSERT OR IGNORE INTO benchmark_runs
                   (id, body_hash, engine, backend, shots, seed, status,
                    config_json, external_job_id, result_json)
                   VALUES (?,?,?,?,?,NULL,'submitted',?,?,?)""",
                (run_id, row["content_hash"], payload.get("engine"),
                 payload.get("backend"), payload.get("shots"),
                 json.dumps(payload.get("config", {})),
                 payload.get("external_job_id"), json.dumps(result)))
            conn.commit()
            return self._json(201, {"run_id": run_id, "status": "submitted",
                                    "external_job_id":
                                        payload.get("external_job_id")})
        # complete
        row = conn.execute("SELECT * FROM benchmark_runs WHERE id = ?",
                           (payload.get("run_id"),)).fetchone()
        if not row:
            return self._json(404, {"error": "run not found"})
        if row["status"] != "submitted":
            return self._json(200, {"run_id": row["id"],
                                    "status": row["status"],
                                    "already_completed": True})
        result = json.loads(row["result_json"])
        result.update({"status": payload.get("status", "ok"),
                       "counts": payload.get("counts"),
                       "reason": payload.get("reason"),
                       "runtime_ms": payload.get("runtime_ms")})
        conn.execute(
            "UPDATE benchmark_runs SET status = ?, result_json = ? WHERE id = ?",
            (result["status"], json.dumps(result), row["id"]))
        conn.commit()
        return self._json(200, {"run_id": row["id"], "status": result["status"]})

    def _misc_post(self, path):
        identity = authorized_identity(self.headers)
        if identity is None:
            return self._json(401, {"error": "bad token"})
        label, role = identity
        # Scope separation: general users may only submit/claim/
        # contribute; queue processing is worker, decisions admin.
        if path.startswith("/api/submissions/") and \
                ROLE_RANK[role] < ROLE_RANK["worker"]:
            return self._json(403, {"error": "worker role required"})
        length = int(self.headers.get("Content-Length", 0))
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except Exception as exc:
            return self._json(400, {"error": f"invalid json: {exc}"})
        conn = db()
        if path.endswith("/signed-url"):
            if not SIGNING_SECRET:
                return self._json(503, {"error": "SIGNING_SECRET not set"})
            resource = payload.get("resource", "dataset")
            if resource not in ("dataset", "weights"):
                return self._json(400, {"error": "resource dataset|weights"})
            ttl = min(int(payload.get("ttl_seconds", 900)), 86400)
            cid = path.split("/")[3]
            target = f"/api/circuits/{cid}/{resource}"
            expires, sig = signed_url.sign(SIGNING_SECRET, target, ttl)
            return self._json(200, {
                "url": f"{self._base_url()}{target}"
                       f"?expires={expires}&sig={sig}",
                "expires": expires})
        if path == "/api/tokens":
            if role != "admin":
                return self._json(403, {"error": "admin role required"})
            user_label = payload.get("user_label")
            if not user_label:
                return self._json(400, {"error": "user_label required"})
            token = "qcp_" + secrets.token_urlsafe(32)
            new_role = payload.get("role", "user")
            if new_role not in ROLE_RANK:
                return self._json(400, {"error": "role admin|worker|user"})
            conn.execute(
                "INSERT INTO api_tokens (token_hash, user_label, role) "
                "VALUES (?,?,?)",
                (hashlib.sha256(token.encode()).hexdigest(), user_label,
                 new_role))
            conn.commit()
            return self._json(201, {"user_label": user_label, "role": new_role,
                                    "token": token,
                                    "note": "shown once; store it safely"})
        if path == "/api/submissions":
            for field in ("arxiv_id", "title", "qasm"):
                if not payload.get(field):
                    return self._json(400, {"error": f"{field} required"})
            if len(payload["qasm"]) > 500_000:
                return self._json(400, {"error": "qasm too large"})
            cur = conn.execute(
                "INSERT INTO submissions (submitter, arxiv_id, title, qasm, "
                "repo_url) VALUES (?,?,?,?,?)",
                (label, payload["arxiv_id"], payload["title"],
                 payload["qasm"], payload.get("repo_url")))
            conn.commit()
            return self._json(201, {"submission_id": cur.lastrowid,
                                    "status": "pending",
                                    "submitter": label})
        if path.startswith("/api/submissions/"):
            sub_id = path.split("/")[3]
            status = payload.get("status", "done")
            if status not in ("done", "rejected"):
                return self._json(400, {"error": "status done|rejected"})
            cur = conn.execute(
                "UPDATE submissions SET status = ?, circuit_id = ?, "
                "note = ?, processed_at = CURRENT_TIMESTAMP "
                "WHERE id = ? AND status = 'pending'",
                (status, payload.get("circuit_id"), payload.get("note"),
                 sub_id))
            conn.commit()
            if not cur.rowcount:
                return self._json(404, {"error": "pending submission not found"})
            return self._json(200, {"submission_id": int(sub_id),
                                    "status": status})
        if path.startswith("/api/claims/"):
            if role != "admin":
                return self._json(403, {"error": "admin role required"})
            claim_id = path.split("/")[3]
            status = payload.get("status")
            if status not in ("verified", "rejected"):
                return self._json(400, {"error": "status verified|rejected"})
            cur = conn.execute(
                "UPDATE claims SET status = ?, decided_at = CURRENT_TIMESTAMP "
                "WHERE id = ? AND status = 'pending'", (status, claim_id))
            conn.commit()
            if not cur.rowcount:
                return self._json(404, {"error": "pending claim not found"})
            return self._json(200, {"claim_id": int(claim_id), "status": status})
        cid = path.split("/")[3]
        row = conn.execute(ENTRY_SELECT + "WHERE s.id = ?", (cid,)).fetchone()
        if not row:
            return self._json(404, {"error": "circuit not found"})
        if path.endswith("/weights"):
            try:
                data = base64.b64decode(payload["data_base64"], validate=True)
                meta = weights_mod.inspect_weights(data, payload["filename"])
            except Exception as exc:
                return self._json(400, {"error": f"invalid weights: {exc}"})
            key = f"{row['content_hash']}.weights.{meta['format']}"
            (OBJECTS / key).write_bytes(data)
            meta = {**meta, "filename": payload["filename"],
                    "uploaded_by": label}
            conn.execute(
                "UPDATE circuit_bodies SET weights_key = ?, "
                "weights_meta_json = ? WHERE content_hash = ?",
                (key, json.dumps(meta), row["content_hash"]))
            conn.commit()
            return self._json(201, {"circuit_id": cid, "weights": meta,
                                    "download_url":
                                        f"/api/circuits/{cid}/weights"})
        if path.endswith("/claims"):
            cur = conn.execute(
                "INSERT INTO claims (source_id, claimant, note, "
                "correction_qasm) VALUES (?,?,?,?)",
                (cid, label, payload.get("note"),
                 payload.get("correction_qasm")))
            conn.commit()
            return self._json(201, {"claim_id": cur.lastrowid,
                                    "status": "pending", "claimant": label})
        if path.endswith("/benchmarks"):
            counts = payload.get("counts") or {}
            # Validate before storage: negative/NaN/non-integer counts
            # or non-bitstring keys poison every later comparison.
            def _valid_counts(c):
                return isinstance(c, dict) and bool(c) and all(
                    isinstance(k, str) and k and not set(k) - {"0", "1"}
                    and isinstance(v, int) and not isinstance(v, bool)
                    and 0 <= v <= 10**9 for k, v in c.items())
            if not _valid_counts(counts):
                return self._json(400, {
                    "error": "counts must map bitstrings to "
                             "non-negative integers"})
            shots = payload.get("shots") or sum(counts.values())
            if not payload.get("engine") or \
                    sum(counts.values()) != shots:
                return self._json(400, {
                    "error": "engine and counts summing to shots required"})
            if payload.get("bit_order") not in (None, "little", "big"):
                return self._json(400, {"error": "bit_order little|big"})
            result = {"engine": payload["engine"],
                      "backend": payload.get("backend"), "status": "ok",
                      "shots": shots, "counts": counts,
                      "external_job_id": payload.get("external_job_id"),
                      "config": {**(payload.get("config") or {}),
                                 "community": True,
                                 **({"bit_order": payload["bit_order"]}
                                    if payload.get("bit_order") else {})},
                      "expectations": payload.get("expectations") or {}}
            run_id = hashlib.sha256(json.dumps(
                [row["content_hash"], label, result],
                sort_keys=True).encode()).hexdigest()[:32]
            cur = conn.execute(
                """INSERT OR IGNORE INTO benchmark_runs
                   (id, body_hash, engine, backend, shots, seed, status,
                    config_json, external_job_id, contributed_by, result_json)
                   VALUES (?,?,?,?,?,NULL,'ok',?,?,?,?)""",
                (run_id, row["content_hash"], payload["engine"],
                 payload.get("backend"), shots,
                 json.dumps(result["config"]),
                 payload.get("external_job_id"), label,
                 json.dumps(result)))
            conn.commit()
            return self._json(201 if cur.rowcount else 200,
                              {"run_id": run_id, "contributed_by": label,
                               "created": bool(cur.rowcount)})
        obs = payload
        if not obs.get("id") or not obs.get("terms"):
            return self._json(400, {"error": "observable id and terms required"})
        conn.execute(
            """INSERT OR REPLACE INTO observables
               (id, body_hash, name, terms_json, expectation_exact)
               VALUES (?,?,?,?,?)""",
            (obs["id"], row["content_hash"], obs.get("name"),
             json.dumps(obs["terms"]), obs.get("expectation_exact")))
        conn.commit()
        return self._json(201, {"circuit_id": cid, "observable_id": obs["id"]})

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        url = urlparse(self.path)
        if url.path.startswith("/api/") and \
                self._rate_limited("GET", url.path):
            return
        conn = db()
        if url.path == "/":
            return self._send(200, (ROOT / "web" / "index.html").read_bytes(),
                              "text/html; charset=utf-8")
        if url.path == "/api/submissions/pending":
            if not has_role(self.headers, "worker"):
                return self._json(403, {"error": "worker role required"})
            rows = conn.execute(
                "SELECT * FROM submissions WHERE status = 'pending' "
                "ORDER BY id").fetchall()
            return self._json(200, {"submissions": [dict(r) for r in rows]})
        if url.path == "/api/hardware/pending":
            if not has_role(self.headers, "worker"):
                return self._json(401, {"error": "bad token"})
            rows = conn.execute(
                "SELECT r.*, b.qasm_key FROM benchmark_runs r "
                "JOIN circuit_bodies b ON b.content_hash = r.body_hash "
                "WHERE r.status = 'submitted' ORDER BY r.created_at").fetchall()
            jobs = []
            for r in rows:
                job = dict(r)
                job["config"] = json.loads(job.pop("config_json") or "{}")
                job["result"] = json.loads(job.pop("result_json") or "{}")
                qasm_path = OBJECTS / job.pop("qasm_key")
                job["openqasm3"] = (qasm_path.read_text()
                                    if qasm_path.exists() else None)
                jobs.append(job)
            return self._json(200, {"jobs": jobs})
        if url.path == "/api/circuits":
            params = parse_qs(url.query)
            q = params.get("q", [""])[0]
            where = ["(p.title LIKE ? OR s.path LIKE ?)"]
            args: list = [f"%{q}%", f"%{q}%"]
            if params.get("commercial", [""])[0] in ("1", "yes", "true"):
                where.append("s.commercial_use = 'yes'")
            if params.get("license", [""])[0]:
                where.append("s.license_spdx = ?")
                args.append(params["license"][0])
            if params.get("structure_hash", [""])[0]:
                where.append("b.structure_hash = ?")
                args.append(params["structure_hash"][0])
            rows = conn.execute(
                ENTRY_SELECT + "WHERE " + " AND ".join(where) +
                " ORDER BY s.discovered_at DESC LIMIT 100", args).fetchall()
            return self._json(200, [dict(r) for r in rows])
        if url.path.startswith("/api/circuits/") and len(url.path.split("/")) == 4:
            row = conn.execute(ENTRY_SELECT + "WHERE s.id = ?",
                               (url.path.rsplit("/", 1)[-1],)).fetchone()
            if not row:
                return self._json(404, {"error": "not found"})
            out = dict(row)
            body = conn.execute(
                "SELECT metrics_json FROM circuit_bodies WHERE content_hash = ?",
                (row["content_hash"],)).fetchone()
            out["metrics"] = json.loads(body["metrics_json"])
            paper = conn.execute("SELECT * FROM papers WHERE arxiv_id = ?",
                                 (row["arxiv_id"],)).fetchone()
            out["paper"] = {
                "arxiv_id": paper["arxiv_id"], "title": paper["title"],
                "authors": json.loads(paper["authors_json"]),
                "published": paper["published"],
                "categories": json.loads(paper["categories_json"])}
            runs = conn.execute(
                """SELECT id, engine, backend, shots, seed, status,
                          config_json, result_json, created_at
                   FROM benchmark_runs WHERE body_hash = ?
                   ORDER BY created_at DESC""", (row["content_hash"],)).fetchall()
            # Slim by default: counts/probabilities can be huge, so the
            # detail response carries run summaries only; full results
            # live at /api/circuits/<id>/benchmarks (and the dataset
            # bundle).  ?full=1 restores the old inline shape.
            full = parse_qs(url.query).get("full") == ["1"]
            out["benchmarks"] = [{
                **{k: r[k] for k in ("id", "engine", "backend", "shots",
                                     "seed", "status", "created_at")},
                "config": json.loads(r["config_json"]),
                **({"result": json.loads(r["result_json"])} if full else
                   {"result_url":
                    f"/api/circuits/{row['id']}/benchmarks"})}
                for r in runs]
            out["simulation"] = (out["benchmarks"][0].get("result")
                                 if full and runs else None)
            out["openqasm3"] = (OBJECTS / row["qasm_key"]).read_text()
            out["openqasm2"] = ((OBJECTS / row["qasm2_key"]).read_text()
                                if row["qasm2_key"] else None)
            out["snippets"] = framework_snippets(
                self._base_url(), row["id"], row["num_qubits"])
            out["share_url"] = f"{self._base_url()}/c/{row['id']}"
            out["og_image_url"] = (f"{self._base_url()}/og/{row['id']}.png"
                                   if row["og_key"] else None)
            out["parameters"] = (
                json.loads((OBJECTS / row["parameters_key"]).read_text())
                if row["parameters_key"] else None)
            out["weights"] = (json.loads(row["weights_meta_json"])
                              if row["weights_meta_json"] else None)
            out["observables"] = [{
                "id": o["id"], "name": o["name"],
                "terms": json.loads(o["terms_json"]),
                "expectation_exact": o["expectation_exact"]}
                for o in conn.execute(
                    "SELECT * FROM observables WHERE body_hash = ?",
                    (row["content_hash"],))]
            # SVG body is served from the object store (CDN-cacheable),
            # not inlined; ?full=1 inlines it for legacy clients.
            if full:
                out["svg"] = (OBJECTS / row["svg_key"]).read_text()
            out["svg_url"] = f"/objects/{row['svg_key']}"
            return self._json(200, out)
        if url.path.startswith("/api/circuits/") and url.path.endswith("/benchmarks"):
            cid = url.path.split("/")[3]
            row = conn.execute(ENTRY_SELECT + "WHERE s.id = ?", (cid,)).fetchone()
            if not row:
                return self._json(404, {"error": "not found"})
            runs = conn.execute(
                "SELECT * FROM benchmark_runs WHERE body_hash = ? "
                "ORDER BY created_at DESC", (row["content_hash"],)).fetchall()
            return self._json(200, {"circuit_id": cid, "benchmarks": [
                {**dict(r), "config": json.loads(r["config_json"]),
                 "result": json.loads(r["result_json"])} for r in runs]})
        if url.path.startswith("/api/circuits/") and url.path.endswith("/leaderboard"):
            cid = url.path.split("/")[3]
            row = conn.execute(ENTRY_SELECT + "WHERE s.id = ?", (cid,)).fetchone()
            if not row:
                return self._json(404, {"error": "not found"})
            # One query with a grouped count join -- no per-entry
            # benchmark_runs lookup (N+1) as the catalogue grows.
            rows = conn.execute(
                ENTRY_SELECT.replace(
                    "(SELECT COUNT(*) FROM benchmark_runs r "
                    "WHERE r.body_hash = b.content_hash)",
                    "COALESCE(ok_counts.n, 0)")
                + "LEFT JOIN (SELECT body_hash, count(*) AS n "
                  "FROM benchmark_runs WHERE status = 'ok' "
                  "GROUP BY body_hash) ok_counts "
                  "ON ok_counts.body_hash = b.content_hash "
                  "WHERE b.structure_hash = ?",
                (row["structure_hash"],)).fetchall()
            entries = []
            seen_bodies = set()
            for r in rows:
                if r["content_hash"] in seen_bodies:
                    continue  # same body via another paper: rank once
                seen_bodies.add(r["content_hash"])
                d = dict(r)
                d["has_parameters"] = bool(r["parameters_key"])
                d["has_weights"] = bool(r["weights_key"])
                d["benchmark_runs"] = r["benchmark_count"]
                entries.append(d)
            verified = [e for e in entries if e.get("energy_verified")
                        and e.get("verified_energy") is not None]
            return self._json(200, {
                "circuit_id": cid, "task": "vqe-energy",
                "structure_hash": row["structure_hash"],
                "ranking": rank_vqe_energy(verified),
                "unverified_excluded": sum(
                    1 for e in entries if e.get("best_energy") is not None
                    and e["content_hash"] not in {v["content_hash"] for v in verified}),
                "note": "only energies verified by simulator "
                        "recomputation from observable+parameters are "
                        "ranked; load a winner with "
                        "qcp.load(id, with_data=True)"})
        if url.path.startswith("/api/circuits/") and url.path.endswith("/dataset"):
            if not self._download_allowed(url):
                return self._json(403, {"error": "signed url or token required"})
            cid = url.path.split("/")[3]
            row = conn.execute(ENTRY_SELECT + "WHERE s.id = ?", (cid,)).fetchone()
            if not row:
                return self._json(404, {"error": "not found"})
            runs = conn.execute(
                "SELECT * FROM benchmark_runs WHERE body_hash = ? "
                "ORDER BY created_at", (row["content_hash"],)).fetchall()
            weights_payload = None
            if row["weights_key"]:
                weights_payload = {
                    "meta": json.loads(row["weights_meta_json"] or "{}"),
                    "data_base64": base64.b64encode(
                        (OBJECTS / row["weights_key"]).read_bytes()).decode()}
            base = self._base_url()
            return self._json(200, {
                "circuit_id": cid, "title": row["title"],
                "arxiv_id": row["arxiv_id"],
                "content_hash": row["content_hash"],
                "structure_hash": row["structure_hash"],
                "unitary_hash": row["unitary_hash"],
                "best_energy": row["best_energy"],
                "openqasm3": (OBJECTS / row["qasm_key"]).read_text(),
                "parameters": (json.loads(
                    (OBJECTS / row["parameters_key"]).read_text())
                    if row["parameters_key"] else None),
                "weights": weights_payload,
                "benchmarks": [dict(r) for r in runs],
                "citation": citation_bibtex(dict(row), base),
                "load_snippet": f'import qcp\nqc = qcp.load("{cid}", '
                                'framework="qiskit", with_data=True)'})
        if url.path.startswith("/api/circuits/") and url.path.endswith("/equivalence"):
            cid = url.path.split("/")[3]
            row = conn.execute(ENTRY_SELECT + "WHERE s.id = ?", (cid,)).fetchone()
            if not row:
                return self._json(404, {"error": "not found"})
            if not row["unitary_hash"]:
                return self._json(200, {"circuit_id": cid,
                                        "unitary_hash": None,
                                        "equivalent": [],
                                        "note": "unitary hash unavailable "
                                                "(>10 qubits, non-unitary, "
                                                "or unbound parameters)"})
            rows = conn.execute(
                ENTRY_SELECT + "WHERE b.unitary_hash = ? "
                "ORDER BY s.discovered_at", (row["unitary_hash"],)).fetchall()
            return self._json(200, {
                "circuit_id": cid, "unitary_hash": row["unitary_hash"],
                "count": len(rows),
                "equivalent": [dict(r) for r in rows]})
        if url.path.startswith("/api/circuits/") and url.path.endswith("/weights"):
            if not self._download_allowed(url):
                return self._json(403, {"error": "signed url or token required"})
            cid = url.path.split("/")[3]
            row = conn.execute(ENTRY_SELECT + "WHERE s.id = ?", (cid,)).fetchone()
            if not row or not row["weights_key"]:
                return self._json(404, {"error": "no weights hosted"})
            data = (OBJECTS / row["weights_key"]).read_bytes()
            meta = json.loads(row["weights_meta_json"] or "{}")
            return self._json(200, {
                "circuit_id": cid, "weights": meta,
                "data_base64": base64.b64encode(data).decode()})
        if url.path.startswith("/api/circuits/") and url.path.endswith("/claims"):
            cid = url.path.split("/")[3]
            rows = conn.execute(
                "SELECT * FROM claims WHERE source_id = ? ORDER BY id",
                (cid,)).fetchall()
            return self._json(200, {"circuit_id": cid,
                                    "claims": [dict(r) for r in rows]})
        if url.path.startswith("/api/circuits/") and url.path.endswith("/observables"):
            cid = url.path.split("/")[3]
            row = conn.execute(ENTRY_SELECT + "WHERE s.id = ?", (cid,)).fetchone()
            if not row:
                return self._json(404, {"error": "not found"})
            obs = [{"id": o["id"], "name": o["name"],
                    "terms": json.loads(o["terms_json"]),
                    "expectation_exact": o["expectation_exact"]}
                   for o in conn.execute(
                       "SELECT * FROM observables WHERE body_hash = ?",
                       (row["content_hash"],))]
            return self._json(200, {"circuit_id": cid,
                                    "body_hash": row["content_hash"],
                                    "observables": obs})
        if url.path.startswith("/api/circuits/") and url.path.endswith("/sources"):
            cid = url.path.split("/")[3]
            row = conn.execute(ENTRY_SELECT + "WHERE s.id = ?", (cid,)).fetchone()
            if not row:
                return self._json(404, {"error": "not found"})
            rows = conn.execute(
                ENTRY_SELECT + "WHERE s.body_hash = ? ORDER BY s.discovered_at",
                (row["content_hash"],)).fetchall()
            return self._json(200, {
                "circuit_id": cid, "body_hash": row["content_hash"],
                "count": len(rows), "sources": [dict(r) for r in rows]})
        if url.path.startswith("/api/circuits/") and url.path.endswith("/structure"):
            cid = url.path.split("/")[3]
            row = conn.execute(ENTRY_SELECT + "WHERE s.id = ?", (cid,)).fetchone()
            if not row:
                return self._json(404, {"error": "not found"})
            rows = conn.execute(
                ENTRY_SELECT + "WHERE b.structure_hash = ? "
                "ORDER BY s.discovered_at", (row["structure_hash"],)).fetchall() \
                if row["structure_hash"] else []
            bodies = {}
            for r in rows:
                bodies.setdefault(r["content_hash"], []).append(dict(r))
            return self._json(200, {
                "circuit_id": cid, "structure_hash": row["structure_hash"],
                "body_count": len(bodies), "source_count": len(rows),
                "bodies": [{"content_hash": h, "sources": ss}
                           for h, ss in bodies.items()]})
        if url.path.startswith("/api/circuits/") and url.path.endswith("/comparison"):
            cid = url.path.split("/")[3]
            row = conn.execute(ENTRY_SELECT + "WHERE s.id = ?", (cid,)).fetchone()
            if not row:
                return self._json(404, {"error": "not found"})
            runs = [dict(r) for r in conn.execute(
                "SELECT * FROM benchmark_runs WHERE body_hash = ? "
                "ORDER BY created_at", (row["content_hash"],))]
            for r in runs:
                r["config"] = json.loads(r.pop("config_json") or "{}")
                r["result"] = json.loads(r.pop("result_json") or "{}")
            obs = [{"id": o["id"], "name": o["name"],
                    "terms": json.loads(o["terms_json"]),
                    "expectation_exact": o["expectation_exact"]}
                   for o in conn.execute(
                       "SELECT * FROM observables WHERE body_hash = ?",
                       (row["content_hash"],))]
            out = compare_runs(runs, obs)
            out["observables"] = obs
            out["circuit_id"] = cid
            out["body_hash"] = row["content_hash"]
            return self._json(200, out)
        if url.path.startswith("/api/circuits/") and url.path.endswith("/qasm"):
            cid = url.path.split("/")[3]
            row = conn.execute(ENTRY_SELECT + "WHERE s.id = ?", (cid,)).fetchone()
            if not row:
                return self._json(404, {"error": "not found"})
            fmt = parse_qs(url.query).get("format", ["3"])[0]
            key = row["qasm2_key"] if fmt == "2" else row["qasm_key"]
            if not key or not (OBJECTS / key).exists():
                return self._json(404, {"error": f"no OpenQASM {fmt} export"})
            body = (OBJECTS / key).read_bytes()
            if fmt == "braket":
                body = to_braket_qasm(body.decode()).encode()
            return self._send(200, body,
                              "text/plain; charset=utf-8",
                              {"Cache-Control": "public, max-age=86400",
                               "X-Content-Type-Options": "nosniff"})
        if url.path.startswith("/api/circuits/") and url.path.endswith("/snippets"):
            cid = url.path.split("/")[3]
            row = conn.execute(ENTRY_SELECT + "WHERE s.id = ?", (cid,)).fetchone()
            if not row:
                return self._json(404, {"error": "not found"})
            return self._json(200, framework_snippets(
                self._base_url(), cid, row["num_qubits"]))
        if url.path.startswith("/og/") and url.path.endswith(".png"):
            cid = url.path[len("/og/"):-4]
            row = conn.execute(
                """SELECT b.og_key FROM circuit_sources s
                   JOIN circuit_bodies b ON b.content_hash = s.body_hash
                   WHERE s.id = ?""", (cid,)).fetchone()
            if not row or not row["og_key"] or not (OBJECTS / row["og_key"]).exists():
                return self._json(404, {"error": "no OGP image for this circuit"})
            return self._send(200, (OBJECTS / row["og_key"]).read_bytes(),
                              "image/png",
                              {"Cache-Control": "public, max-age=86400, immutable",
                               "X-Content-Type-Options": "nosniff"})
        if url.path.startswith("/c/"):
            cid = url.path[len("/c/"):]
            row = conn.execute(ENTRY_SELECT + "WHERE s.id = ?", (cid,)).fetchone()
            if not row:
                return self._json(404, {"error": "not found"})
            base = self._base_url()
            desc = (f"{row['num_qubits']} qubits · depth {row['depth']} · "
                    f"{row['gate_count']} gates · arXiv:{row['arxiv_id']} · {row['path']}")
            body = (f"<h1>{html.escape(row['title'])}</h1><p>{html.escape(desc)}</p>"
                    f'<p><img src="/objects/{row["svg_key"]}" alt="circuit diagram" '
                    f'style="max-width:100%"></p>'
                    f'<p><a href="/?circuit={row["id"]}">回路の詳細・変換スニペットを開く</a> · '
                    f'<a href="https://arxiv.org/abs/{row["arxiv_id"]}">arXiv</a></p>')
            return self._share_page(
                row["title"], desc,
                f"{base}/og/{cid}.png" if row["og_key"] else None,
                f"{base}/c/{cid}", body)
        if url.path.startswith("/p/"):
            arxiv_id = url.path[len("/p/"):]
            rows = conn.execute(
                ENTRY_SELECT + "WHERE s.arxiv_id = ? ORDER BY s.discovered_at",
                (arxiv_id,)).fetchall()
            if not rows:
                return self._json(404, {"error": "not found"})
            base = self._base_url()
            first = rows[0]
            desc = f"{len(rows)} circuit(s) extracted · arXiv:{arxiv_id}"
            items = "".join(
                f'<li><a href="/c/{r["id"]}">{html.escape(r["path"])}</a> '
                f'({r["num_qubits"]}q, depth {r["depth"]})</li>' for r in rows)
            body = (f"<h1>{html.escape(first['title'])}</h1><p>{html.escape(desc)}</p>"
                    f"<ul>{items}</ul>"
                    f'<p><a href="https://arxiv.org/abs/{arxiv_id}">arXiv</a></p>')
            return self._share_page(
                first["title"], desc,
                f"{base}/og/{first['id']}.png" if first["og_key"] else None,
                f"{base}/p/{arxiv_id}", body)
        if url.path.startswith("/api/badge/") and url.path.endswith(".svg"):
            cid = url.path[len("/api/badge/"):-4]
            row = conn.execute(
                """SELECT b.num_qubits, b.depth FROM circuit_sources s
                   JOIN circuit_bodies b ON b.content_hash = s.body_hash
                   WHERE s.id = ?""", (cid,)).fetchone()
            if not row:
                return self._json(404, {"error": "not found"})
            headers = {**SVG_HEADERS, "Cache-Control": "public, max-age=86400, immutable"}
            return self._send(200, badge_svg(row).encode(), "image/svg+xml", headers)
        if url.path.startswith("/objects/"):
            name = Path(url.path).name
            f = OBJECTS / name
            if f.exists():
                if name.endswith(".svg"):
                    return self._send(200, f.read_bytes(), "image/svg+xml", SVG_HEADERS)
                return self._send(200, f.read_bytes(), "text/plain; charset=utf-8",
                                  {"Cache-Control": SVG_HEADERS["Cache-Control"],
                                   "X-Content-Type-Options": "nosniff"})
            return self._json(404, {"error": "not found"})
        return self._json(404, {"error": "not found"})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8787"))
    print(f"listening on http://127.0.0.1:{port}  (token: {TOKEN!r})")
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
