// Cloudflare Pages Function: POST /api/ingest
// Bindings/secrets (Pages project settings): R2 bucket binding CIRCUITS,
// secrets INGEST_TOKEN, SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY.
// NOTE: not yet run against a real Supabase/R2 account -- the local server
// implements the identical HTTP contract and is what the tests exercise.
//
// Schema v2: one ingest writes to four tables -- papers, circuit_bodies
// (one row per distinct QASM), circuit_sources (one row per occurrence),
// benchmark_runs (append-only, one row per run configuration).  The calls
// are sequential PostgREST upserts rather than one transaction; every
// write is idempotent, so a partial failure is healed by re-running the
// weekly job.  (A single RPC function would make it atomic if needed.)
//
// The SVG is sanitized here, before it reaches R2, with the same allowlist
// policy as svg_sanitize.py -- keep the two in sync.

const ALLOWED_ELEMENTS = new Set(["svg", "g", "defs", "rect", "circle",
  "ellipse", "line", "polyline", "polygon", "path", "text", "tspan",
  "clippath", "title", "desc"]);
const ALLOWED_ATTRS = new Set(["x", "y", "x1", "y1", "x2", "y2", "cx", "cy",
  "r", "rx", "ry", "width", "height", "viewBox", "points", "d", "transform",
  "fill", "stroke", "stroke-width", "stroke-linecap", "stroke-linejoin",
  "stroke-dasharray", "opacity", "fill-opacity", "stroke-opacity",
  "font-family", "font-size", "font-weight", "text-anchor",
  "dominant-baseline", "letter-spacing", "dx", "dy", "rotate",
  "textLength", "lengthAdjust", "clipPathUnits", "id", "clip-path"]);
const SAFE_VALUE = /^[A-Za-z0-9\s\.\,\-\+\#\(\)%\/:;']*$/;
const FORBIDDEN_VALUE = /javascript:|expression\s*\(|@import|&#/i;
const FRAGMENT_URL = /^url\(#[A-Za-z0-9_-]+\)$/;

function escapeText(s) {
  return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}
function escapeAttr(s) {
  return escapeText(s).replace(/"/g, "&quot;");
}
function decodeEntities(s) {
  return s.replace(/&(lt|gt|amp|quot|apos);/g,
    (_, e) => ({ lt: "<", gt: ">", amp: "&", quot: '"', apos: "'" }[e]));
}

export function sanitizeSvg(svg) {
  if (typeof svg !== "string" || svg.length > 512_000) {
    throw new Error("svg missing or too large");
  }
  if (/<!DOCTYPE|<!ENTITY/i.test(svg)) {
    throw new Error("DOCTYPE/ENTITY declarations are not allowed");
  }
  const removed = [];
  const out = [];
  const stack = [];       // allowed elements currently open
  let skipDepth = 0;      // >0 while inside a dropped element's subtree
  let sawRoot = false;
  let textBudget = 20_000;  // total text chars; 2,000 per node
  const tokenRe = /<!--[\s\S]*?-->|<\?[\s\S]*?\?>|<!\[CDATA\[[\s\S]*?\]\]>|<(\/?)([A-Za-z][\w:.-]*)((?:\s+[^<>]*?)?)(\/?)>|([^<]+)/g;
  let m;
  while ((m = tokenRe.exec(svg)) !== null) {
    const [whole, closing, rawName, rawAttrs, selfClosing, text] = m;
    if (text !== undefined) {
      if (!skipDepth && stack.length) {
        let decoded = decodeEntities(text);
        const allowed = Math.max(0, Math.min(2_000, textBudget));
        if (decoded.length > allowed) {
          removed.push("text-truncated");
          decoded = decoded.slice(0, allowed);
        }
        textBudget -= decoded.length;
        out.push(escapeText(decoded));
      }
      continue;
    }
    if (rawName === undefined) {  // comment / PI / CDATA: dropped
      removed.push(whole.slice(0, 12));
      continue;
    }
    const name = rawName.split(":").pop().toLowerCase();
    if (skipDepth) {
      if (!closing && !selfClosing) skipDepth++;
      else if (closing) skipDepth--;
      continue;
    }
    if (!ALLOWED_ELEMENTS.has(name)) {
      removed.push(`<${name}>`);
      if (!closing && !selfClosing) skipDepth = 1;
      continue;
    }
    if (closing) {
      if (stack.pop() !== name) throw new Error(`mismatched closing tag </${name}>`);
      out.push(`</${name === "clippath" ? "clipPath" : name}>`);
      continue;
    }
    if (!sawRoot) {
      if (name !== "svg") throw new Error("root element is not <svg>");
      sawRoot = true;
    }
    const attrs = [];
    const attrRe = /([\w:.-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')/g;
    let a;
    while ((a = attrRe.exec(rawAttrs || "")) !== null) {
      const attrName = a[1].split(":").pop();
      const value = decodeEntities(a[2] ?? a[3] ?? "");
      if (ALLOWED_ATTRS.has(attrName) && SAFE_VALUE.test(value) &&
          !FORBIDDEN_VALUE.test(value) &&
          (!value.toLowerCase().includes("url(") ||
           FRAGMENT_URL.test(value.trim()))) {
        attrs.push(`${attrName}="${escapeAttr(value)}"`);
      } else {
        removed.push(`@${attrName}`);
      }
    }
    if (name === "svg" && stack.length === 0) {
      attrs.push('xmlns="http://www.w3.org/2000/svg"');
    }
    const outName = name === "clippath" ? "clipPath" : name;
    out.push(`<${outName}${attrs.length ? " " + attrs.join(" ") : ""}${selfClosing ? "/>" : ">"}`);
    if (!selfClosing) stack.push(name);
  }
  if (!sawRoot) throw new Error("root element is not <svg>");
  if (stack.length) throw new Error(`unclosed elements: ${stack.join(",")}`);
  return { svg: out.join(""), removed };
}

function canonical(value) {
  if (Array.isArray(value)) return `[${value.map(canonical).join(",")}]`;
  if (value && typeof value === "object") {
    return `{${Object.keys(value).sort()
      .map(k => `${JSON.stringify(k)}:${canonical(value[k])}`).join(",")}}`;
  }
  return JSON.stringify(value);
}

async function sha256Hex(text) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return [...new Uint8Array(digest)].map(b => b.toString(16).padStart(2, "0")).join("");
}

// Same run-identity rule as local_server.benchmark_run_id.
export async function benchmarkRunId(contentHash, simulation) {
  const config = Object.fromEntries(Object.entries(simulation)
    .filter(([k]) => !["counts", "probabilities", "counts_idealised", "runtime_ms"].includes(k)));
  const identity = [contentHash, simulation.engine, simulation.backend,
    simulation.shots, simulation.seed, canonical(config)];
  if (simulation.seed == null) {
    identity.push(canonical(simulation.counts ?? simulation.probabilities ?? {}));
  }
  return (await sha256Hex(identity.map(String).join("|"))).slice(0, 32);
}


import { hasRole, supabase } from "../_lib.js";

export async function onRequestPost({ request, env }) {
  if (!(await hasRole(env, request, "worker"))) {
    return Response.json({ error: "worker role required" }, { status: 403 });
  }
  const rec = await request.json().catch(() => null);
  if (!rec?.metrics || !rec?.paper || !rec?.source || !rec?.content_hash ||
      !(rec?.simulation || rec?.simulations?.length)) {
    return Response.json({ error: "invalid record" }, { status: 400 });
  }
  let clean;
  try {
    clean = sanitizeSvg(rec.svg);
  } catch (err) {
    return Response.json({ error: `svg rejected: ${err.message}` }, { status: 400 });
  }
  // Content-addressed R2 objects: re-uploading the same circuit overwrites
  // identical (sanitized) bytes, so the weekly job is idempotent.
  const pendingObjects = [];
  const svgKey = `${rec.content_hash}.svg`;
  const qasmKey = `${rec.content_hash}.qasm`;
  const qasm2Key = rec.openqasm2 ? `${rec.content_hash}.qasm2` : null;
  let ogKey = null;
  if (rec.og_png_base64) {
    const bytes = Uint8Array.from(atob(rec.og_png_base64), c => c.charCodeAt(0));
    const isPng = bytes.length > 8 && bytes[0] === 0x89 && bytes[1] === 0x50 &&
                  bytes[2] === 0x4e && bytes[3] === 0x47;
    if (!isPng || bytes.length > 1_000_000) {
      return Response.json({ error: "og image is not a PNG <= 1MB" }, { status: 400 });
    }
    ogKey = `${rec.content_hash}.og.png`;
    pendingObjects.push([ogKey, bytes, "image/png"]);
  }
  // R2 writes are deferred until after the DB writes succeed: a DB
  // failure must not leave orphan objects in the bucket.
  pendingObjects.push([svgKey, clean.svg, "image/svg+xml"]);
  pendingObjects.push([qasmKey, rec.openqasm3, "text/plain"]);
  let parametersKey = null;
  if (rec.parameters != null) {
    // Content-addressed: a later submission for the same body must not
    // overwrite the parameters the stored energy refers to.
    const paramsJson = JSON.stringify(rec.parameters, null, 2);
    const digest = (await sha256Hex(paramsJson)).slice(0, 16);
    parametersKey = `${rec.content_hash}.parameters.${digest}.json`;
    pendingObjects.push([parametersKey, paramsJson, "application/json"]);
  }
  if (qasm2Key) {
    pendingObjects.push([qasm2Key, rec.openqasm2, "text/plain"]);
  }

  const sourceId = (await sha256Hex(
    [rec.paper.arxiv_id, rec.source.repo_url, rec.source.commit_sha,
     rec.source.path, rec.content_hash].join("|"))).slice(0, 16);
  const simulations = rec.simulations?.length ? rec.simulations : [rec.simulation];

  try {
    await supabase(env, "POST", "papers?on_conflict=arxiv_id", {
      arxiv_id: rec.paper.arxiv_id, title: rec.paper.title,
      authors: rec.paper.authors ?? [], published: rec.paper.published ?? null,
      categories: rec.paper.categories ?? [],
    }, "resolution=merge-duplicates,return=minimal");

    const existingBody = await supabase(env, "GET",
      `circuit_bodies?content_hash=eq.${rec.content_hash}` +
      `&select=content_hash,parameters_key,best_energy,energy_verified,` +
      `verified_energy`);
    // Energy fields merge atomically (mirror of BODY_UPSERT_SQL in
    // local_server.py): claimed best_energy, the verified flag, the
    // recomputed verified_energy and parameters_key describe ONE
    // submission.  An unverified claim must never displace or inherit
    // a verified set, in either arrival order.
    const prev = existingBody[0] ?? null;
    const incoming = {
      parameters_key: parametersKey,
      best_energy: rec.parameters?.energy ?? null,
      energy_verified: Boolean(rec.energy_verified),
      verified_energy: rec.verified_energy ?? null,
    };
    const takeIncoming = !prev ||
      (incoming.energy_verified && incoming.verified_energy != null &&
        (!prev.energy_verified || prev.verified_energy == null ||
         incoming.verified_energy < prev.verified_energy)) ||
      (!prev.energy_verified && !incoming.energy_verified &&
        incoming.best_energy != null &&
        (prev.best_energy == null ||
         incoming.best_energy < prev.best_energy)) ||
      (!prev.parameters_key && incoming.parameters_key &&
        prev.best_energy == null && incoming.best_energy == null);
    const energy = takeIncoming ? incoming : {
      parameters_key: prev.parameters_key,
      best_energy: prev.best_energy,
      energy_verified: prev.energy_verified,
      verified_energy: prev.verified_energy,
    };
    await supabase(env, "POST", "circuit_bodies?on_conflict=content_hash", {
      content_hash: rec.content_hash,
      structure_hash: rec.structure_hash ?? null,
      num_qubits: rec.metrics.num_qubits,
      num_clbits: rec.metrics.num_clbits ?? 0,
      depth: rec.metrics.depth, gate_count: rec.metrics.gate_count,
      two_qubit_gates: rec.metrics.two_qubit_gates,
      metrics: rec.metrics, analysis_version: rec.analysis_version ?? "1",
      svg_key: svgKey, qasm_key: qasmKey, qasm2_key: qasm2Key, og_key: ogKey,
      is_parameterized: Boolean(rec.is_parameterized),
      parameters_key: energy.parameters_key,
      unitary_hash: rec.unitary_hash ?? null,
      best_energy: energy.best_energy,
      energy_verified: energy.energy_verified,
      verified_energy: energy.verified_energy,
    }, "resolution=merge-duplicates,return=minimal");

    for (const obs of rec.observables ?? []) {
      await supabase(env, "POST", "observables?on_conflict=body_hash,id", {
        id: obs.id, body_hash: rec.content_hash, name: obs.name ?? null,
        terms: obs.terms, expectation_exact: obs.expectation_exact ?? null,
      }, "resolution=merge-duplicates,return=minimal");
    }

    const insertedSource = await supabase(env, "POST", "circuit_sources", {
      id: sourceId, arxiv_id: rec.paper.arxiv_id, body_hash: rec.content_hash,
      repo_url: rec.source.repo_url, commit_sha: rec.source.commit_sha,
      path: rec.source.path, license_file: rec.source.license_file,
      license_spdx: rec.source.license_spdx ?? null,
      commercial_use: rec.source.commercial_use ?? "unknown",
    }, "resolution=ignore-duplicates,return=representation");

    const runIds = [];
    let runsCreated = 0;
    for (const simulation of simulations) {
      const runId = await benchmarkRunId(rec.content_hash, simulation);
      runIds.push(runId);
      const inserted = await supabase(env, "POST", "benchmark_runs", {
        id: runId, body_hash: rec.content_hash,
        engine: simulation.engine ?? "unknown",
        backend: simulation.backend ?? null,
        shots: simulation.shots ?? null, seed: simulation.seed ?? null,
        status: simulation.status ?? "ok",
        config: simulation.config ?? {}, result: simulation,
      }, "resolution=ignore-duplicates,return=representation");
      runsCreated += inserted.length > 0 ? 1 : 0;
    }

    for (const [key, body, contentType] of pendingObjects) {
      await env.CIRCUITS.put(key, body, {
        httpMetadata: { contentType,
          cacheControl: "public, max-age=31536000, immutable" },
      });
    }
    const created = insertedSource.length > 0;
    return Response.json({
      id: sourceId, created,
      body_created: existingBody.length === 0,
      benchmark_created: runsCreated > 0,
      benchmark_runs_created: runsCreated,
      benchmark_run_id: runIds[0] ?? null, benchmark_run_ids: runIds,
      svg_removed: clean.removed,
      badge_url: `/api/badge/${sourceId}.svg`,
    }, { status: created ? 201 : 200 });
  } catch (err) {
    return Response.json({ error: String(err.message ?? err) }, { status: 502 });
  }
}
