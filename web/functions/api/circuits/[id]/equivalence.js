// GET /api/circuits/<id>/equivalence -- bodies with the same unitary.
import { supabaseGet } from "../../../_lib.js";

export async function onRequestGet({ params, env }) {
  const entries = await supabaseGet(env,
    `circuit_entries?id=eq.${encodeURIComponent(params.id)}&select=content_hash`);
  if (!entries.length) return Response.json({ error: "not found" }, { status: 404 });
  const bodies = await supabaseGet(env,
    `circuit_bodies?content_hash=eq.${entries[0].content_hash}&select=unitary_hash`);
  const unitaryHash = bodies[0]?.unitary_hash ?? null;
  if (!unitaryHash) {
    return Response.json({ circuit_id: params.id, unitary_hash: null,
      equivalent: [], note: "unitary hash unavailable (>10 qubits, " +
      "non-unitary, or unbound parameters)" });
  }
  const equivalent = await supabaseGet(env,
    `circuit_entries?select=*&order=discovered_at.asc`);
  const hashes = await supabaseGet(env,
    `circuit_bodies?unitary_hash=eq.${unitaryHash}&select=content_hash`);
  const set = new Set(hashes.map(h => h.content_hash));
  const rows = equivalent.filter(r => set.has(r.content_hash));
  return Response.json({ circuit_id: params.id, unitary_hash: unitaryHash,
                         count: rows.length, equivalent: rows });
}
