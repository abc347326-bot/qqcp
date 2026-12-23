// POST /api/submissions -- external manual submission (personal token).
// Analysis/ingest happens in the worker (pipeline process-submissions),
// never in the edge function.
import { authorizedLabel, supabase } from "../_lib.js";

export async function onRequestPost({ request, env }) {
  const label = await authorizedLabel(env, request);
  if (label === null) return Response.json({ error: "bad token" }, { status: 401 });
  const payload = await request.json().catch(() => null);
  for (const field of ["arxiv_id", "title", "qasm"]) {
    if (!payload?.[field]) {
      return Response.json({ error: `${field} required` }, { status: 400 });
    }
  }
  if (payload.qasm.length > 500_000) {
    return Response.json({ error: "qasm too large" }, { status: 400 });
  }
  const inserted = await supabase(env, "POST", "submissions", {
    submitter: label, arxiv_id: payload.arxiv_id, title: payload.title,
    qasm: payload.qasm, repo_url: payload.repo_url ?? null,
  }, "return=representation");
  return Response.json({ submission_id: inserted[0]?.id, status: "pending",
                         submitter: label }, { status: 201 });
}
