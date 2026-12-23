// GET /api/submissions/pending -- worker queue.
import { hasRole, supabase } from "../../_lib.js";

export async function onRequestGet({ request, env }) {
  if (!(await hasRole(env, request, "worker"))) {
    return Response.json({ error: "worker role required" }, { status: 403 });
  }
  const submissions = await supabase(env, "GET",
    "submissions?status=eq.pending&select=*&order=id.asc");
  return Response.json({ submissions });
}
