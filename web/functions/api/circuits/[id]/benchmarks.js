// POST /api/circuits/<id>/benchmarks -- community benchmark contribution.
import { authorizedLabel, supabase, supabaseGet } from "../../../_lib.js";

export async function onRequestPost({ params, request, env }) {
  const label = await authorizedLabel(env, request);
  if (label === null) return Response.json({ error: "bad token" }, { status: 401 });
  const entries = await supabaseGet(env,
    `circuit_entries?id=eq.${encodeURIComponent(params.id)}&select=content_hash`);
  if (!entries.length) return Response.json({ error: "not found" }, { status: 404 });
  const payload = await request.json().catch(() => null);
  const counts = payload?.counts ?? {};
  const validCounts = counts && typeof counts === "object" &&
    Object.keys(counts).length > 0 &&
    Object.entries(counts).every(([k, v]) =>
      /^[01]+$/.test(k) && Number.isInteger(v) && v >= 0 && v <= 1e9);
  if (!validCounts) {
    return Response.json(
      { error: "counts must map bitstrings to non-negative integers" },
      { status: 400 });
  }
  if (payload.bit_order && !["little", "big"].includes(payload.bit_order)) {
    return Response.json({ error: "bit_order little|big" }, { status: 400 });
  }
  const shots = payload?.shots ?? Object.values(counts).reduce((a, b) => a + b, 0);
  if (!payload?.engine ||
      Object.values(counts).reduce((a, b) => a + b, 0) !== shots) {
    return Response.json(
      { error: "engine and counts summing to shots required" }, { status: 400 });
  }
  const result = { engine: payload.engine, backend: payload.backend ?? null,
    status: "ok", shots, counts,
    external_job_id: payload.external_job_id ?? null,
    config: { ...(payload.config ?? {}), community: true,
      ...(payload.bit_order ? { bit_order: payload.bit_order } : {}) },
    expectations: payload.expectations ?? {} };
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder()
    .encode(JSON.stringify([entries[0].content_hash, label, result])));
  const runId = [...new Uint8Array(digest)]
    .map(b => b.toString(16).padStart(2, "0")).join("").slice(0, 32);
  const inserted = await supabase(env, "POST", "benchmark_runs", {
    id: runId, body_hash: entries[0].content_hash, engine: payload.engine,
    backend: payload.backend ?? null, shots, status: "ok",
    config: result.config, external_job_id: payload.external_job_id ?? null,
    contributed_by: label, result,
  }, "resolution=ignore-duplicates,return=representation");
  return Response.json({ run_id: runId, contributed_by: label,
                         created: inserted.length > 0 },
                       { status: inserted.length ? 201 : 200 });
}
