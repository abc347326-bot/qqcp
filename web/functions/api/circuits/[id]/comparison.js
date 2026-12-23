// GET /api/circuits/<id>/comparison -- multi-engine runs for the body,
// with fidelity/TVD against the ideal reference computed at read time.
import { compareRuns, supabaseGet } from "../../../_lib.js";

export async function onRequestGet({ params, env }) {
  const entries = await supabaseGet(env,
    `circuit_entries?id=eq.${encodeURIComponent(params.id)}&select=content_hash`);
  if (!entries.length) return Response.json({ error: "not found" }, { status: 404 });
  const bodyHash = entries[0].content_hash;
  const runs = await supabaseGet(env,
    `benchmark_runs?body_hash=eq.${bodyHash}` +
    `&select=id,engine,backend,shots,seed,status,config,result,created_at` +
    `&order=created_at.asc`);
  const observables = await supabaseGet(env,
    `observables?body_hash=eq.${bodyHash}&select=id,name,terms,expectation_exact`);
  const out = compareRuns(runs, observables);
  out.observables = observables;
  out.circuit_id = params.id;
  out.body_hash = bodyHash;
  return Response.json(out, { headers: { "Cache-Control": "public, max-age=60" } });
}
