// GET /api/circuits/<id>/qasm?format=3|2 -- raw OpenQASM for snippets.
import { supabaseGet, getObject } from "../../../_lib.js";

export async function onRequestGet({ params, request, env }) {
  const format = new URL(request.url).searchParams.get("format") ?? "3";
  const rows = await supabaseGet(env,
    `circuit_entries?id=eq.${encodeURIComponent(params.id)}&select=qasm_key,qasm2_key`);
  if (!rows.length) return Response.json({ error: "not found" }, { status: 404 });
  const key = format === "2" ? rows[0].qasm2_key : rows[0].qasm_key;
  if (!key) {
    return Response.json({ error: `no OpenQASM ${format} export` }, { status: 404 });
  }
  const object = await getObject(env, key);
  if (!object) return Response.json({ error: "object missing" }, { status: 404 });
  let body = object.body;
  if (format === "braket") {
    // Braket dialect: no stdgates include, cnot/ccnot not cx/ccx
    // (mirror of worker/qasm_tools.to_braket_qasm).
    const text = await object.text();
    body = text.split("\n")
      .filter(line => !line.trim().startsWith("include"))
      .map(line => line.replace(/^\s*cx(?=\s|\()/, "cnot")
                       .replace(/^\s*ccx(?=\s|\()/, "ccnot"))
      .join("\n");
  }
  return new Response(body, {
    headers: { "Content-Type": "text/plain; charset=utf-8",
               "Cache-Control": "public, max-age=86400",
               "X-Content-Type-Options": "nosniff" },
  });
}
