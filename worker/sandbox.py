"""Host side of the isolated candidate-execution sandbox.

Untrusted paper-repo Python runs only here, never in the collect job
that holds network access, and never anywhere near platform secrets.
Isolation layers, strongest available first:

  1. Container runtime (GitHub Actions / self-hosted): Docker with
     --network none, --memory, --cpus, --read-only, --cap-drop ALL,
     --security-opt no-new-privileges, candidate mounted read-only.
     Set SANDBOX_DOCKER_IMAGE.  For a stronger boundary set
     SANDBOX_RUNTIME=runsc (gVisor: user-space kernel intercepts
     syscalls) or a Firecracker-backed runtime (e.g. kata-fc /
     firecracker-containerd: each candidate in its own microVM).
     The runtime is passed as `docker run --runtime=<name>` and the
     isolation label records it, so results state which boundary
     actually contained the code.  GitHub-hosted runners do not
     provide runsc/Firecracker; those need a self-hosted runner.
  2. Linux network namespace (unshare -n): no network at all, plus
     rlimits (CPU seconds, address space, file size, open files),
     cleared environment (no tokens can leak -- they are not present),
     temp working directory, hard wall-clock timeout, process-group kill.
  3. Plain subprocess with rlimits + cleared env + timeout, and the
     runner's socket block.  Weaker; reported in the result so callers
     can refuse it in production.

The result always names the isolation actually used.
"""
from __future__ import annotations

import json
import os
try:
    import resource
except ImportError:  # Windows: no rlimits, sandbox is Linux-only
    resource = None
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).parent
RUNNER = HERE / "sandbox_runner.py"


def _limits(cpu_seconds: int, memory_mb: int):
    def apply():
        if resource is None:
            return
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds + 1))
        resource.setrlimit(resource.RLIMIT_AS,
                           (memory_mb * 1024 * 1024, memory_mb * 1024 * 1024))
        resource.setrlimit(resource.RLIMIT_FSIZE, (10 * 1024 * 1024,) * 2)
        resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
        resource.setrlimit(resource.RLIMIT_NPROC, (64, 64))
    return apply


def run_candidate(text: str, filename: str = "candidate.py",
                  timeout: float = 30.0, cpu_seconds: int = 20,
                  memory_mb: int = 1024) -> dict:
    """Execute candidate source in isolation; return recovered circuits."""
    with tempfile.TemporaryDirectory(prefix="qcp-sandbox-") as tmp:
        candidate = Path(tmp) / filename
        candidate.write_text(text)
        result_file = Path(tmp) / "result.json"
        env = {"PATH": "/usr/bin:/bin", "HOME": tmp, "TMPDIR": tmp,
               "PYTHONDONTWRITEBYTECODE": "1", "OMP_NUM_THREADS": "1"}
        image = os.environ.get("SANDBOX_DOCKER_IMAGE")
        runtime = os.environ.get("SANDBOX_RUNTIME")  # runsc | kata-fc | ...
        if image and shutil.which("docker"):
            cmd = ["docker", "run", "--rm", "--network", "none"] + (
                [f"--runtime={runtime}"] if runtime else []) + [
                   "--memory", f"{memory_mb}m", "--cpus", "1",
                   "--read-only", "--cap-drop", "ALL",
                   "--security-opt", "no-new-privileges",
                   "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m",
                   # Candidate and runner read-only; only the result
                   # directory is writable, and the candidate cannot
                   # reach it before the runner writes (separate mount,
                   # runner holds the path).
                   "-v", f"{candidate}:/work/{filename}:ro",
                   "-v", f"{RUNNER}:/work/sandbox_runner.py:ro",
                   "-v", f"{tmp}/out:/out:rw", "-w", "/tmp",
                   image, "python", "/work/sandbox_runner.py",
                   f"/work/{filename}", "/out/result.json"]
            Path(tmp, "out").mkdir(exist_ok=True)
            result_file = Path(tmp) / "out" / "result.json"
            isolation = (f"docker[{runtime}]:{image}" if runtime
                         else f"docker:{image}")
            use_limits = False
        elif shutil.which("unshare"):
            cmd = ["unshare", "-n", sys.executable, str(RUNNER),
                   str(candidate), str(result_file)]
            isolation = "unshare-netns+rlimits"
            use_limits = True
        else:
            cmd = [sys.executable, str(RUNNER), str(candidate),
                   str(result_file)]
            isolation = "subprocess+rlimits (weak)"
            use_limits = True
        try:
            proc = subprocess.Popen(
                cmd, cwd=tmp, env=env, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True,
                preexec_fn=_limits(cpu_seconds, memory_mb) if use_limits else None,
                start_new_session=True)
            try:
                stdout, stderr = proc.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.communicate()
                return {"status": "timeout", "isolation": isolation,
                        "circuits": [],
                        "error": f"exceeded {timeout}s wall clock"}
        except Exception as exc:
            return {"status": "sandbox-error", "isolation": isolation,
                    "circuits": [], "error": f"{type(exc).__name__}: {exc}"}
        result = None
        if result_file.exists():
            try:
                result = json.loads(result_file.read_text())
            except json.JSONDecodeError:
                result = None
        if result is None:
            killed = proc.returncode in (-signal.SIGXCPU, -signal.SIGKILL)
            return {"status": "cpu-limit" if killed else "no-output",
                    "isolation": isolation, "circuits": [],
                    "error": (f"process killed (rc={proc.returncode}); "
                              f"CPU/memory limit" if killed
                              else (stderr or "")[-500:])}
        result["isolation"] = isolation
        return result
