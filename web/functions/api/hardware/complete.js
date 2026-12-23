// POST /api/hardware/complete -- transition submitted -> ok/error.
// Idempotent: completing an already-completed run is a no-op.
import {supabase, supabaseGet, hasRole } from "../../_lib.js";

export async function onRequestPost({ request, env }) {
  if (!(await hasRole(env, request, "worker"))) {
    return Response.json({ error: "worker role required" }, { status: 403 });
  }
  const payload = await request.json().catch(() => null);
  if (!payload?.run_id) {
    return Response.json({ error: "run_id required" }, { status: 400 });
  }
  const rows = await supabaseGet(env,
    `benchmark_runs?id=eq.${encodeURIComponent(payload.run_id)}&select=id,status,result`);
  if (!rows.length) return Response.json({ error: "run not found" },
                                         { status: 404 });
  const row = rows[0];
  if (row.status !== "submitted") {
    return Response.json({ run_id: row.id, status: row.status,
                           already_completed: true });
  }
  const status = payload.status ?? "ok";
  const result = { ...row.result, status, counts: payload.counts ?? null,
                   reason: payload.reason ?? null,
                   runtime_ms: payload.runtime_ms ?? null };
  await supabase(env, "PATCH",
    `benchmark_runs?id=eq.${encodeURIComponent(row.id)}&status=eq.submitted`,
    { status, result });
  return Response.json({ run_id: row.id, status });
}
