"""Real-hardware benchmark jobs: submit and poll are separate crons.

A hardware queue takes hours to days; a GitHub Actions job caps at 6h.
So submission and collection are decoupled through benchmark_runs:

  submit cron:  provider.submit(qasm) -> external_job_id
                POST /api/hardware/submit  (status='submitted')
  poll cron:    GET /api/hardware/pending
                provider.poll(external_job_id)
                POST /api/hardware/complete (status='ok' + counts)

Providers implement submit/poll.  The mock provider exists so the
whole state machine is testable without credentials; its runs are
labelled engine='mock-device' and must never be presented as real
hardware.  IBM/Braket providers activate only with credentials and
their SDKs installed; without them they report skipped, never fake
counts.
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import urllib.error
import urllib.request
import uuid


class MockProvider:
    name = "mock-device"
    backend = "mock"

    def submit(self, qasm: str, shots: int) -> str:
        return f"mock-{uuid.uuid4().hex[:12]}"

    def poll(self, external_job_id: str, qasm: str, shots: int) -> dict:
        # Deterministic pseudo-counts derived from the job id, so a
        # repeated poll returns the same result (idempotent completion).
        rng = random.Random(hashlib.sha256(external_job_id.encode()).hexdigest())
        # Bell-like two-outcome distribution; shape only, clearly mock.
        p = 0.45 + rng.random() * 0.1
        n0 = int(shots * p)
        return {"status": "ok", "counts": {"00": n0, "11": shots - n0},
                "runtime_ms": None}


class IbmProvider:
    name = "ibm-quantum"

    def __init__(self):
        self.token = os.environ.get("IBM_QUANTUM_TOKEN")
        self.backend = os.environ.get("IBM_QUANTUM_BACKEND", "ibm_brisbane")

    def _service(self):
        if not self.token:
            raise RuntimeError("IBM_QUANTUM_TOKEN not configured")
        try:
            from qiskit_ibm_runtime import QiskitRuntimeService
        except ImportError as exc:
            raise RuntimeError("qiskit-ibm-runtime not installed") from exc
        return QiskitRuntimeService(channel="ibm_quantum",
                                    token=self.token)

    def submit(self, qasm: str, shots: int) -> str:
        from qiskit import qasm3
        from qiskit_ibm_runtime import SamplerV2
        service = self._service()
        backend = service.backend(self.backend)
        circuit = qasm3.loads(qasm)
        job = SamplerV2(mode=backend).run([circuit], shots=shots)
        return job.job_id()

    def poll(self, external_job_id: str, qasm: str, shots: int) -> dict:
        service = self._service()
        job = service.job(external_job_id)
        status = str(job.status())
        if status not in ("DONE", "JobStatus.DONE"):
            if "ERROR" in status or "CANCEL" in status:
                return {"status": "error", "reason": f"ibm job {status}"}
            return {"status": "submitted", "reason": f"ibm job {status}"}
        result = job.result()[0]
        counts = result.data.meas.get_counts() \
            if hasattr(result.data, "meas") else {}
        return {"status": "ok", "counts": counts, "runtime_ms": None}


PROVIDERS = {"mock": MockProvider, "ibm": IbmProvider}


def _api(method: str, path: str, payload: dict | None = None) -> dict:
    # An unset GitHub Actions var/secret arrives as "" (not missing),
    # so fall through empty strings to the local default.
    base = (os.environ.get("QCP_API_URL")
            or os.environ.get("PLATFORM_API_URL")
            or "http://127.0.0.1:8787")
    token = os.environ.get("QCP_API_TOKEN") or os.environ.get("PLATFORM_API_TOKEN", "dev-token")
    req = urllib.request.Request(
        base.rstrip("/") + path, method=method,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={"Authorization": f"Bearer {token}",
                 "Content-Type": "application/json",
                 "User-Agent": "quantum-circuits-worker/0.2.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        body = exc.read().decode(errors="replace")
        try:
            return {"http_status": exc.code, **json.loads(body)}
        except json.JSONDecodeError:
            return {"http_status": exc.code, "error": body[:200]}
    except urllib.error.URLError as exc:
        return {"http_status": 0, "error": f"cannot reach {base}: {exc.reason}"}


def submit_job(circuit_id: str, provider_name: str = "mock",
               shots: int = 1024) -> dict:
    """Submit one circuit to a provider; record status='submitted'."""
    provider = PROVIDERS[provider_name]()
    detail = _api("GET", f"/api/circuits/{circuit_id}")
    external_job_id = provider.submit(detail["openqasm3"], shots)
    return _api("POST", "/api/hardware/submit", {
        "circuit_id": circuit_id, "engine": provider.name,
        "backend": getattr(provider, "backend", None),
        "external_job_id": external_job_id, "shots": shots,
        "config": {"noise": "device-native", "provider": provider_name,
                   "mock": provider_name == "mock"}})


def poll_pending(provider_name: str = "mock") -> list[dict]:
    """Poll all submitted jobs; complete the finished ones."""
    provider = PROVIDERS[provider_name]()
    pending = _api("GET", "/api/hardware/pending")
    if "jobs" not in pending:
        # Surface the real cause (401/403 = token mismatch or wrong
        # scope, 0 = PLATFORM_API_URL unreachable) instead of KeyError.
        raise RuntimeError(
            "GET /api/hardware/pending failed: "
            f"HTTP {pending.get('http_status')} {pending.get('error', pending)}")
    outcomes = []
    for job in pending["jobs"]:
        if (job.get("config") or {}).get("provider") != provider_name:
            continue
        result = provider.poll(job["external_job_id"],
                               job.get("openqasm3", ""), job["shots"] or 1024)
        if result["status"] == "submitted":
            outcomes.append({"run_id": job["id"], "status": "still-submitted"})
            continue
        outcomes.append(_api("POST", "/api/hardware/complete", {
            "run_id": job["id"], "status": result["status"],
            "counts": result.get("counts"),
            "reason": result.get("reason"),
            "runtime_ms": result.get("runtime_ms")}))
    return outcomes


def check_auth() -> dict:
    """Preflight: does PLATFORM_API_TOKEN authenticate as worker/admin?

    Hits the same worker-only endpoint the poll cron uses, so a 200
    here means the weekly-collect upload step will authenticate too.
    Returns the raw result dict; never prints the token.
    """
    return _api("GET", "/api/hardware/pending")
