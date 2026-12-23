// POST /api/hardware/submit -- record a submitted hardware job.
// Body: {circuit_id, engine, backend, external_job_id, shots, config}
import {supabase, supabaseGet, hasRole } from "../../_lib.js";

export async function onRequestPost({ request, env }) {
  if (!(await hasRole(env, request, "worker"))) {
    return Response.json({ error: "worker role required" }, { status: 403 });
  }
  const payload = await request.json().catch(() => null);
  if (!payload?.circuit_id || !payload?.external_job_id) {
    return Response.json({ error: "circuit_id and external_job_id required" },
                         { status: 400 });
  }
  const entries = await supabaseGet(env,
    `circuit_entries?id=eq.${encodeURIComponent(payload.circuit_id)}&select=content_hash`);
  if (!entries.length) return Response.json({ error: "circuit not found" },
                                            { status: 404 });
  const bodyHash = entries[0].content_hash;
  const pending = await supabaseGet(env,
    `benchmark_runs?body_hash=eq.${bodyHash}&engine=eq.${encodeURIComponent(payload.engine)}` +
    `&status=eq.submitted&select=id`);
  if (pending.length) {
    return Response.json(
      { error: "pending job already exists for this body+engine",
        run_id: pending[0].id }, { status: 409 });
  }
  const digest = await crypto.subtle.digest("SHA-256",
    new TextEncoder().encode(`hw|${bodyHash}|${payload.external_job_id}`));
  const runId = [...new Uint8Array(digest)]
    .map(b => b.toString(16).padStart(2, "0")).join("").slice(0, 32);
  const result = { engine: payload.engine, backend: payload.backend ?? null,
                   status: "submitted", shots: payload.shots ?? null,
                   external_job_id: payload.external_job_id,
                   config: payload.config ?? {} };
  await supabase(env, "POST", "benchmark_runs", {
    id: runId, body_hash: bodyHash, engine: payload.engine,
    backend: payload.backend ?? null, shots: payload.shots ?? null,
    status: "submitted", external_job_id: payload.external_job_id,
    config: payload.config ?? {}, result,
  }, "resolution=ignore-duplicates");
  return Response.json({ run_id: runId, status: "submitted",
                         external_job_id: payload.external_job_id },
                       { status: 201 });
}
