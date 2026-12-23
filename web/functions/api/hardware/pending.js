// GET /api/hardware/pending -- submitted jobs awaiting collection.
import {supabaseGet, hasRole, getObject } from "../../_lib.js";

export async function onRequestGet({ request, env }) {
  if (!(await hasRole(env, request, "worker"))) {
    return Response.json({ error: "worker role required" }, { status: 403 });
  }
  const jobs = await supabaseGet(env,
    "benchmark_runs?status=eq.submitted" +
    "&select=id,body_hash,engine,backend,shots,external_job_id,config,result,created_at" +
    "&order=created_at.asc");
  // Attach QASM from R2 so the poll cron can resubmit/inspect if needed.
  for (const job of jobs) {
    const obj = await getObject(env, `${job.body_hash}.qasm`);
    job.openqasm3 = obj ? await obj.text() : null;
  }
  return Response.json({ jobs });
}
