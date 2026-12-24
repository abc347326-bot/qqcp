// Shared helpers for Pages Functions (files starting with _ are not routed).

export async function supabaseGet(env, path) {
  const resp = await fetch(`${env.SUPABASE_URL}/rest/v1/${path}`, {
    headers: { apikey: env.SUPABASE_ANON_KEY,
               Authorization: `Bearer ${env.SUPABASE_ANON_KEY}` },
  });
  if (!resp.ok) throw new Error(`supabase GET ${path}: ${resp.status}`);
  return resp.json();
}

export async function supabase(env, method, path, body, prefer) {
  const resp = await fetch(`${env.SUPABASE_URL}/rest/v1/${path}`, {
    method,
    headers: {
      apikey: env.SUPABASE_SERVICE_ROLE_KEY,
      Authorization: `Bearer ${env.SUPABASE_SERVICE_ROLE_KEY}`,
      "Content-Type": "application/json",
      ...(prefer ? { Prefer: prefer } : {}),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!resp.ok) throw new Error(`supabase ${method} ${path}: ${await resp.text()}`);
  return resp.json().catch(() => []);
}


// Object storage: R2 binding if present, else Supabase Storage bucket
// "circuits" (free tier, no card required).  Returns {body, text()}.
export async function putObject(env, key, body, contentType) {
  if (env.CIRCUITS) {
    await env.CIRCUITS.put(key, body, { httpMetadata: { contentType } });
    return;
  }
  const resp = await fetch(
    `${env.SUPABASE_URL}/storage/v1/object/circuits/${key}`, {
      method: "POST",
      headers: { apikey: env.SUPABASE_SERVICE_ROLE_KEY,
                 Authorization: "Bearer " + env.SUPABASE_SERVICE_ROLE_KEY,
                 "Content-Type": contentType, "x-upsert": "true" },
      body });
  if (!resp.ok) throw new Error(`storage put ${key}: ${resp.status}`);
}
export async function getObject(env, key) {
  if (env.CIRCUITS) return env.CIRCUITS.get(key);
  const resp = await fetch(
    `${env.SUPABASE_URL}/storage/v1/object/circuits/${key}`, {
      headers: { apikey: env.SUPABASE_SERVICE_ROLE_KEY,
                 Authorization: "Bearer " + env.SUPABASE_SERVICE_ROLE_KEY } });
  if (!resp.ok) return null;
  const buf = await resp.arrayBuffer();
  return { body: buf, text: async () => new TextDecoder().decode(buf),
           arrayBuffer: async () => buf };
}

export function escapeHtml(s) {
  return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;")
    .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

// Server-rendered share landing page with OGP/Twitter tags.  Crawlers
// (X, Slack) do not run JS, so tags must be in the initial HTML and
// og:image must be an absolute URL to a PNG (SVG previews are unreliable).
export function sharePage({ title, description, ogImage, canonical, bodyHtml }) {
  const e = escapeHtml;
  const tags = [
    `<meta property="og:type" content="article">`,
    `<meta property="og:title" content="${e(title)}">`,
    `<meta property="og:description" content="${e(description)}">`,
    `<meta property="og:url" content="${e(canonical)}">`,
    `<meta name="twitter:card" content="summary_large_image">`,
    `<meta name="twitter:title" content="${e(title)}">`,
    `<meta name="twitter:description" content="${e(description)}">`,
  ];
  if (ogImage) {
    tags.push(`<meta property="og:image" content="${e(ogImage)}">`,
              `<meta property="og:image:width" content="1200">`,
              `<meta property="og:image:height" content="630">`,
              `<meta name="twitter:image" content="${e(ogImage)}">`);
  }
  const page = `<!doctype html><html lang="ja"><head><meta charset="utf-8">` +
    `<title>${e(title)}</title>${tags.join("")}</head>` +
    `<body style="font-family:system-ui,sans-serif;max-width:900px;` +
    `margin:2rem auto;padding:0 1rem">${bodyHtml}</body></html>`;
  return new Response(page, {
    headers: { "Content-Type": "text/html; charset=utf-8",
               "Cache-Control": "public, max-age=300",
               // Defence in depth on top of escaping.
               "Content-Security-Policy":
                 "default-src 'none'; img-src 'self'; " +
                 "style-src 'unsafe-inline'; base-uri 'none'; " +
                 "form-action 'none'",
               "X-Content-Type-Options": "nosniff",
               "Referrer-Policy": "no-referrer" },
  });
}

// Templates generated from snippets.json (single source of truth).
import { SNIPPET_TEMPLATES } from "./_snippets.js";
export function frameworkSnippets(baseUrl, circuitId, numQubits = 0) {
  const base = baseUrl.replace(/\/$/, "");
  const values = {
    qasm3: `${base}/api/circuits/${circuitId}/qasm?format=3`,
    qasm2: `${base}/api/circuits/${circuitId}/qasm?format=2`,
    braket: `${base}/api/circuits/${circuitId}/qasm?format=braket`,
    wires: Math.max(numQubits, 1),
  };
  return Object.fromEntries(Object.entries(SNIPPET_TEMPLATES).map(
    ([key, tpl]) => [key, { ...tpl, code: tpl.code
      .replaceAll("{qasm3}", values.qasm3)
      .replaceAll("{qasm2}", values.qasm2)
      .replaceAll("{braket}", values.braket)
      .replaceAll("{wires}", String(values.wires)) }]));
}

// Mirror of compare.py -- keep metric definitions in sync.
function validDistribution(raw) {
  if (!raw || typeof raw !== "object") return null;
  const probs = {};
  for (const [key, value] of Object.entries(raw)) {
    if (!/^[01]+$/.test(key)) return null;
    const v = Number(value);
    if (!Number.isFinite(v) || v < 0) return null;
    probs[key] = (probs[key] ?? 0) + v;
  }
  const total = Object.values(probs).reduce((a, b) => a + b, 0);
  if (!total || !Number.isFinite(total)) return null;
  return Object.fromEntries(
    Object.entries(probs).map(([k, v]) => [k, v / total]));
}
const LITTLE_ENDIAN_ENGINES = ["cirq", "braket", "pennylane"];
function bitOrder(run) {
  const order = run.config?.bit_order ?? run.result?.config?.bit_order;
  if (order === "little" || order === "big") return order;
  const engine = String(run.engine ?? run.result?.engine ?? "").toLowerCase();
  return LITTLE_ENDIAN_ENGINES.some(e => engine.includes(e))
    ? "little" : "big";
}
function distribution(result, run = null) {
  const probs = validDistribution(result?.probabilities ?? result?.counts);
  if (!probs) return null;
  if (run && bitOrder(run) === "little") {
    return Object.fromEntries(Object.entries(probs)
      .map(([k, v]) => [[...k].reverse().join(""), v]));
  }
  return probs;
}
function isPlatformRun(run) {
  // Community runs must never become the ideal reference baseline.
  return !run.contributed_by && !run.config?.community &&
    !run.result?.config?.community;
}
function noiseOf(run) {
  return run.config?.noise ?? run.result?.config?.noise ?? null;
}
function noiseLabel(run) {
  const noise = noiseOf(run);
  if (noise === null) return "ideal";
  if (typeof noise === "string") return noise;
  const parts = [noise.model ?? "noise"];
  for (const key of ["p", "p1", "p2", "readout"]) {
    if (key in noise) parts.push(`${key}=${noise[key]}`);
  }
  return parts.join(" ");
}
export function compareRuns(runs, observables = []) {
  let reference = runs.find(r => isPlatformRun(r) &&
    r.result?.status === "ok" && noiseOf(r) === null &&
    r.result?.probabilities && distribution(r.result, r)) ?? null;
  if (!reference) {
    const candidates = runs.filter(r => isPlatformRun(r) &&
      r.result?.status === "ok" && noiseOf(r) === null &&
      distribution(r.result, r));
    reference = candidates.sort((a, b) => (b.shots ?? 0) - (a.shots ?? 0))[0] ?? null;
  }
  const refDist = reference ? distribution(reference.result, reference) : null;
  const rows = runs.map(run => {
    const result = run.result ?? {};
    const dist = distribution(result, run);
    let fidelity = null, tvd = null;
    if (dist && refDist) {
      const keys = new Set([...Object.keys(dist), ...Object.keys(refDist)]);
      let bc = 0, tv = 0;
      for (const k of keys) {
        bc += Math.sqrt((dist[k] ?? 0) * (refDist[k] ?? 0));
        tv += Math.abs((dist[k] ?? 0) - (refDist[k] ?? 0));
      }
      fidelity = Math.round(bc * bc * 1e6) / 1e6;
      tvd = Math.round(0.5 * tv * 1e6) / 1e6;
    }
    const expectations = {};
    for (const obs of observables) {
      const value = result.expectations?.[obs.id] ?? null;
      const exact = obs.expectation_exact ?? null;
      expectations[obs.id] = {
        name: obs.name ?? null, value, exact,
        error: value !== null && exact !== null
          ? Math.round(Math.abs(value - exact) * 1e10) / 1e10 : null,
      };
    }
    return {
      expectations,
      run_id: run.id, engine: run.engine ?? result.engine,
      backend: run.backend ?? result.backend,
      status: result.status ?? run.status, reason: result.reason ?? null,
      shots: run.shots ?? result.shots,
      seed: run.seed ?? result.seed ?? null,
      runtime_ms: result.runtime_ms ?? null,
      noise: noiseLabel(run), fidelity_vs_ideal: fidelity, tvd_vs_ideal: tvd,
      is_reference: reference !== null && run === reference,
      created_at: run.created_at,
    };
  });
  rows.sort((a, b) =>
    (a.status !== "ok") - (b.status !== "ok") ||
    (a.noise !== "ideal") - (b.noise !== "ideal") ||
    String(a.engine).localeCompare(String(b.engine)));
  return {
    reference: reference ? { engine: reference.engine, backend: reference.backend } : null,
    metric: "distribution fidelity (Bhattacharyya^2) and TVD against the ideal reference run",
    runs: rows,
  };
}

// Scopes: user (submissions/claims/benchmarks) < worker (+ ingest,
// hardware, queue processing) < admin (+ token issue, claim decisions).
// Master token is admin; personal tokens carry a role.
export const ROLE_RANK = { user: 1, worker: 2, admin: 3 };

export async function authorizedIdentity(env, request) {
  const auth = (request.headers.get("Authorization") ?? "").trim();
  if (env.INGEST_TOKEN && auth === `Bearer ${env.INGEST_TOKEN.trim()}`) {
    return { label: "master", role: "admin" };
  }
  if (auth.startsWith("Bearer qcp_")) {
    const digest = await crypto.subtle.digest("SHA-256",
      new TextEncoder().encode(auth.slice(7)));
    const hash = [...new Uint8Array(digest)]
      .map(b => b.toString(16).padStart(2, "0")).join("");
    const rows = await supabase(env, "GET",
      `api_tokens?token_hash=eq.${hash}&revoked_at=is.null` +
      `&select=user_label,role`);
    if (rows.length) {
      return { label: rows[0].user_label, role: rows[0].role ?? "user" };
    }
  }
  return null;
}

export async function authorizedLabel(env, request) {
  const identity = await authorizedIdentity(env, request);
  return identity?.label ?? null;
}

export async function hasRole(env, request, minimum) {
  const identity = await authorizedIdentity(env, request);
  return Boolean(identity) &&
    ROLE_RANK[identity.role] >= ROLE_RANK[minimum];
}

// HMAC-signed expiring download URLs (mirror of signed_url.py).
async function hmacHex(secret, message) {
  const key = await crypto.subtle.importKey(
    "raw", new TextEncoder().encode(secret),
    { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const sig = await crypto.subtle.sign(
    "HMAC", key, new TextEncoder().encode(message));
  return [...new Uint8Array(sig)]
    .map(b => b.toString(16).padStart(2, "0")).join("");
}
export async function signUrl(env, path, ttlSeconds = 900) {
  const expires = Math.floor(Date.now() / 1000) + ttlSeconds;
  const sig = await hmacHex(env.SIGNING_SECRET, `${path}|${expires}`);
  return { expires, sig };
}
export async function downloadAllowed(env, request) {
  if (!env.REQUIRE_SIGNED_DOWNLOADS) return true;
  if (await authorizedLabel(env, request)) return true;
  const url = new URL(request.url);
  const expires = url.searchParams.get("expires");
  const sig = url.searchParams.get("sig");
  if (!env.SIGNING_SECRET || !expires || !sig) return false;
  if (Number(expires) < Date.now() / 1000) return false;
  const expected = await hmacHex(
    env.SIGNING_SECRET, `${url.pathname}|${expires}`);
  return expected === sig;
}
