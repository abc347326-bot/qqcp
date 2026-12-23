// GET /api/circuits/<id>/leaderboard -- VQE energy ranking within the
// same Ansatz structure (structure_hash), lowest verified energy first.
// Ranking uses verified_energy (simulator recomputation), never the
// claimed best_energy.
import { supabaseGet } from "../../../_lib.js";

export async function onRequestGet({ params, env }) {
  const entries = await supabaseGet(env,
    `circuit_entries?id=eq.${encodeURIComponent(params.id)}&select=structure_hash`);
  if (!entries.length) return Response.json({ error: "not found" }, { status: 404 });
  const structureHash = entries[0].structure_hash;
  const bodies = await supabaseGet(env,
    `circuit_bodies?structure_hash=eq.${structureHash}` +
    `&select=content_hash,best_energy,verified_energy,parameters_key,` +
    `weights_key,energy_verified` +
    `&verified_energy=not.is.null&energy_verified=is.true` +
    `&order=verified_energy.asc`);
  const claimed = await supabaseGet(env,
    `circuit_bodies?structure_hash=eq.${structureHash}` +
    `&select=content_hash&best_energy=not.is.null` +
    `&or=(energy_verified.is.false,verified_energy.is.null)`);
  const all = await supabaseGet(env, "circuit_entries?select=*");
  const byHash = new Map(all.map(r => [r.content_hash, r]));
  const ranking = bodies.map((b, i) => ({
    rank: i + 1, ...byHash.get(b.content_hash),
    best_energy: b.best_energy,
    verified_energy: b.verified_energy,
    has_parameters: Boolean(b.parameters_key),
    has_weights: Boolean(b.weights_key),
  })).filter(r => r.id);
  return Response.json({
    circuit_id: params.id, task: "vqe-energy",
    structure_hash: structureHash, ranking,
    unverified_excluded: claimed.length,
    note: "only energies verified by simulator recomputation from " +
          "observable+parameters are ranked, by verified_energy; " +
          "load a winner with qcp.load(id, with_data=True)",
  });
}
