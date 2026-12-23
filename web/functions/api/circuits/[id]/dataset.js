// GET /api/circuits/<id>/dataset -- one JSON reproducibility bundle:
// QASM + optimal parameters + weights + benchmark runs + citation.
import { downloadAllowed, supabaseGet, getObject } from "../../../_lib.js";

export async function onRequestGet({ params, env, request }) {
  if (!(await downloadAllowed(env, request))) {
    return Response.json({ error: "signed url or token required" },
                         { status: 403 });
  }
  const entries = await supabaseGet(env,
    `circuit_entries?id=eq.${encodeURIComponent(params.id)}&select=*`);
  if (!entries.length) return Response.json({ error: "not found" }, { status: 404 });
  const entry = entries[0];
  const bodies = await supabaseGet(env,
    `circuit_bodies?content_hash=eq.${entry.content_hash}` +
    `&select=qasm_key,parameters_key,weights_key,weights_meta,unitary_hash,best_energy`);
  const body = bodies[0] ?? {};
  const readText = async key => {
    if (!key) return null;
    const obj = await getObject(env, key);
    return obj ? await obj.text() : null;
  };
  const parametersText = await readText(body.parameters_key);
  let weights = null;
  if (body.weights_key) {
    const obj = await getObject(env, body.weights_key);
    if (obj) {
      const bytes = new Uint8Array(await obj.arrayBuffer());
      let binary = "";
      for (const byte of bytes) binary += String.fromCharCode(byte);
      weights = { meta: body.weights_meta, data_base64: btoa(binary) };
    }
  }
  const benchmarks = await supabaseGet(env,
    `benchmark_runs?body_hash=eq.${entry.content_hash}&select=*&order=created_at.asc`);
  const base = new URL(request.url).origin;
  return Response.json({
    circuit_id: params.id, title: entry.title, arxiv_id: entry.arxiv_id,
    content_hash: entry.content_hash, structure_hash: entry.structure_hash,
    unitary_hash: body.unitary_hash ?? null,
    best_energy: body.best_energy ?? null,
    openqasm3: await readText(body.qasm_key),
    parameters: parametersText ? JSON.parse(parametersText) : null,
    weights, benchmarks,
    citation: `@misc{qcp_${params.id},\n  title = {${entry.title}},\n` +
      `  howpublished = {Quantum Circuit Platform, circuit ${params.id}},\n` +
      `  note = {arXiv:${entry.arxiv_id}; parameters/weights/benchmark ` +
      `data via qcp.load("${params.id}", with_data=True)},\n` +
      `  url = {${base}/c/${params.id}}\n}`,
    load_snippet: `import qcp\nqc = qcp.load("${params.id}", ` +
                  `framework="qiskit", with_data=True)`,
  });
}
