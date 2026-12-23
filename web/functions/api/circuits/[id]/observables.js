// GET/POST /api/circuits/<id>/observables
import { authorizedLabel, supabase, supabaseGet } from "../../../_lib.js";

async function bodyHash(env, id) {
  const entries = await supabaseGet(env,
    `circuit_entries?id=eq.${encodeURIComponent(id)}&select=content_hash`);
  return entries.length ? entries[0].content_hash : null;
}

export async function onRequestGet({ params, env }) {
  const hash = await bodyHash(env, params.id);
  if (!hash) return Response.json({ error: "not found" }, { status: 404 });
  const observables = await supabaseGet(env,
    `observables?body_hash=eq.${hash}&select=id,name,terms,expectation_exact`);
  return Response.json({ circuit_id: params.id, body_hash: hash, observables });
}

export async function onRequestPost({ params, request, env }) {
  if ((await authorizedLabel(env, request)) === null) {
    return Response.json({ error: "bad token" }, { status: 401 });
  }
  const hash = await bodyHash(env, params.id);
  if (!hash) return Response.json({ error: "not found" }, { status: 404 });
  const obs = await request.json().catch(() => null);
  if (!obs?.id || !obs?.terms) {
    return Response.json({ error: "observable id and terms required" },
                         { status: 400 });
  }
  await supabase(env, "POST", "observables?on_conflict=body_hash,id", {
    id: obs.id, body_hash: hash, name: obs.name ?? null, terms: obs.terms,
    expectation_exact: obs.expectation_exact ?? null,
  }, "resolution=merge-duplicates,return=minimal");
  return Response.json({ circuit_id: params.id, observable_id: obs.id },
                       { status: 201 });
}
