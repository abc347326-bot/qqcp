// GET /api/circuits/<id>/structure -- same ansatz (structure_hash),
// different parameter values: bodies grouped with their sources.
import { supabaseGet } from "../../../_lib.js";

const SELECT = "id,arxiv_id,title,repo_url,path,license_spdx,commercial_use," +
  "content_hash,structure_hash,num_qubits,depth,gate_count";

export async function onRequestGet({ params, env }) {
  const entries = await supabaseGet(env,
    `circuit_entries?id=eq.${encodeURIComponent(params.id)}&select=structure_hash`);
  if (!entries.length) return Response.json({ error: "not found" }, { status: 404 });
  const structureHash = entries[0].structure_hash;
  if (!structureHash) {
    return Response.json({ circuit_id: params.id, structure_hash: null,
                           body_count: 0, source_count: 0, bodies: [] });
  }
  const rows = await supabaseGet(env,
    `circuit_entries?structure_hash=eq.${structureHash}&select=${SELECT}` +
    `&order=discovered_at.asc`);
  const bodies = {};
  for (const row of rows) {
    (bodies[row.content_hash] ??= []).push(row);
  }
  return Response.json({
    circuit_id: params.id, structure_hash: structureHash,
    body_count: Object.keys(bodies).length, source_count: rows.length,
    bodies: Object.entries(bodies).map(([content_hash, sources]) =>
      ({ content_hash, sources })),
  }, { headers: { "Cache-Control": "public, max-age=60" } });
}
