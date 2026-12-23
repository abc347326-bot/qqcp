// GET /api/circuits/<id>/snippets -- Qiskit/Cirq/PennyLane/Braket code.
import { frameworkSnippets, supabaseGet } from "../../../_lib.js";

export async function onRequestGet({ params, request, env }) {
  const rows = await supabaseGet(env,
    `circuit_entries?id=eq.${encodeURIComponent(params.id)}&select=num_qubits`);
  if (!rows.length) return Response.json({ error: "not found" }, { status: 404 });
  const origin = new URL(request.url).origin;
  return Response.json(
    frameworkSnippets(origin, params.id, rows[0].num_qubits),
    { headers: { "Cache-Control": "public, max-age=300" } });
}
