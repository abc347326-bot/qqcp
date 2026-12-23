-- Supabase (PostgreSQL) schema v2: circuit body / provenance / benchmark
-- results are separate tables.  Run once in the Supabase SQL editor
-- (enable the pg_trgm extension first for the trigram index).
-- Existing v1 installs: run migration-001-split.sql instead.
--
-- Why split:
--   * The same circuit body (identical QASM) can appear in several papers
--     and repos.  Storing metrics/SVG keys once per body avoids divergence.
--   * A body can be benchmarked many times (Aer vs real hardware, shots,
--     seed, transpilation).  Results are append-only rows keyed by their
--     run configuration, never an overwrite of the circuit row.
--   * Provenance (which paper/repo/commit/path) is a fact about an
--     occurrence, not about the circuit itself.
-- QASM text and circuit SVGs live in Cloudflare R2 under content-hash
-- keys, so the 500 MB free database is not spent on file bodies.

create table if not exists papers (
  arxiv_id   text primary key,
  title      text not null,
  authors    jsonb not null default '[]',
  published  timestamptz,
  categories text[] not null default '{}'
);

create table if not exists circuit_bodies (
  content_hash    text primary key,        -- sha256 of canonical OpenQASM 3
  structure_hash  text,                    -- ansatz identity (params -> theta_i)
  num_qubits      int not null,
  num_clbits      int not null default 0,
  depth           int not null,
  gate_count      int not null,
  two_qubit_gates int not null,
  metrics         jsonb not null,          -- gate_counts, warnings, qasm version...
  analysis_version text not null default '1',  -- parser/metrics version that produced the above
  svg_key         text not null,           -- R2 object key (sanitized SVG)
  qasm_key        text not null,           -- R2 object key (OpenQASM 3.0)
  qasm2_key       text,                    -- R2 object key (OpenQASM 2.0 export)
  og_key          text,                    -- R2 object key (1200x630 OGP PNG)
  is_parameterized boolean not null default false,
  parameters_key  text,                    -- R2 object key (optimal parameters.json)
  unitary_hash    text,                    -- global-phase-canonical unitary hash (<=10q)
  weights_key     text,                    -- R2 object key (trained weights .json/.npz)
  weights_meta    jsonb,
  created_at      timestamptz not null default now()
);

-- One row per place a circuit body was found.  `id` is the public
-- identifier used by the API and badges.
create table if not exists circuit_sources (
  id           text primary key,           -- hash of arxiv+repo+commit+path+content
  arxiv_id     text not null references papers (arxiv_id),
  body_hash    text not null references circuit_bodies (content_hash),
  repo_url     text,
  commit_sha   text,                       -- pinned, never a floating HEAD
  path         text not null,
  license_file text,
  license_spdx text,
  commercial_use text,
  discovered_at timestamptz not null default now()
);
create unique index if not exists circuit_sources_identity_idx
  on circuit_sources (arxiv_id, coalesce(repo_url, ''), coalesce(commit_sha, ''),
                      path, body_hash);
create index if not exists circuit_sources_body_idx on circuit_sources (body_hash);

-- Append-only benchmark/simulation runs against a body.  `id` is the hash
-- of body + engine + backend + shots + seed + config, so re-running the
-- identical configuration is idempotent while a new seed/backend/shots
-- adds a row instead of overwriting history.
create table if not exists benchmark_runs (
  id         text primary key,             -- run-configuration hash
  body_hash  text not null references circuit_bodies (content_hash),
  engine     text not null,                -- e.g. 'qiskit-aer 2.6.3', 'builtin-statevector'
  backend    text,                         -- e.g. 'aer-simulator', a real device name
  shots      int,
  seed       bigint,
  status     text not null,                -- ok / skipped / failed / submitted
  external_job_id text,                    -- hardware provider job id (async)
  config     jsonb not null default '{}',  -- transpilation, optimisation level, ...
  result     jsonb not null,               -- counts / probabilities / reason
  created_at timestamptz not null default now()
);
create index if not exists benchmark_runs_body_idx
  on benchmark_runs (body_hash, created_at desc);
create index if not exists benchmark_runs_pending_idx
  on benchmark_runs (status) where status = 'submitted';

create index if not exists circuit_bodies_qubits_idx on circuit_bodies (num_qubits);
create index if not exists papers_title_trgm_idx
  on papers using gin (title gin_trgm_ops);  -- needs pg_trgm extension

-- Read model for the search API / badges: one row per source occurrence
-- joined with its paper, body, and latest benchmark run.
create or replace view circuit_entries as
select s.id, s.arxiv_id, p.title, p.authors, p.published, p.categories,
       s.repo_url, s.commit_sha, s.path, s.license_file,
       s.license_spdx, s.commercial_use, s.discovered_at,
       b.content_hash, b.structure_hash, b.num_qubits, b.num_clbits, b.depth, b.gate_count,
       b.two_qubit_gates, b.metrics, b.svg_key, b.qasm_key, b.qasm2_key,
       b.og_key,
       latest.id as latest_benchmark_id, latest.engine as latest_engine,
       latest.backend as latest_backend, latest.status as latest_status,
       latest.result as latest_result, latest.created_at as latest_run_at
from circuit_sources s
join papers p on p.arxiv_id = s.arxiv_id
join circuit_bodies b on b.content_hash = s.body_hash
left join lateral (
  select * from benchmark_runs r
  where r.body_hash = b.content_hash
  order by r.created_at desc limit 1
) latest on true;

-- Row Level Security: public read, writes only via the service role key
-- held by the Pages Function (never shipped to the browser).
alter table papers enable row level security;
alter table circuit_bodies enable row level security;
alter table circuit_sources enable row level security;
alter table benchmark_runs enable row level security;
create policy "public read" on papers for select using (true);
create policy "public read" on circuit_bodies for select using (true);
create policy "public read" on circuit_sources for select using (true);
create policy "public read" on benchmark_runs for select using (true);

-- Hamiltonian observables attached to a circuit body.  Identity is the
-- canonical Pauli-sum hash; expectation values live on benchmark runs
-- (result.expectations) and are compared against the exact reference.
create table if not exists observables (
  id          text primary key,            -- canonical Hamiltonian hash
  body_hash   text not null references circuit_bodies (content_hash),
  name        text,
  terms       jsonb not null,              -- [{pauli, coeff}, ...] canonical
  expectation_exact double precision,      -- <psi|H|psi> exact, if computed
  created_at  timestamptz not null default now(),
  unique (body_hash, id)
);
create index if not exists observables_body_idx on observables (body_hash);
alter table observables enable row level security;
create policy "public read" on observables for select using (true);

-- Personal API tokens for the qcp CLI.  Only the SHA-256 hash is stored;
-- the token itself is shown once at issue time.
create table if not exists api_tokens (
  token_hash  text primary key,
  user_label  text not null,
  created_at  timestamptz not null default now(),
  revoked_at  timestamptz
);
alter table api_tokens enable row level security;
-- No public policies: service-role only.

create index if not exists circuit_bodies_unitary_idx
  on circuit_bodies (unitary_hash);

-- Author claim / correction requests (PR-like): a researcher claims a
-- circuit source, optionally proposing a correction; an admin verifies.
create table if not exists claims (
  id          bigint generated always as identity primary key,
  source_id   text not null references circuit_sources (id),
  claimant    text not null,               -- api_tokens.user_label
  status      text not null default 'pending',  -- pending/verified/rejected
  note        text,
  correction_qasm text,                    -- proposed corrected QASM
  created_at  timestamptz not null default now(),
  decided_at  timestamptz
);
create index if not exists claims_source_idx on claims (source_id);
alter table claims enable row level security;
create policy "public read" on claims for select using (true);

alter table benchmark_runs add column if not exists contributed_by text;

-- External manual submissions: anyone with a personal token can submit
-- QASM (web form / qcp submit); a worker analyses and ingests it, so
-- the edge API never runs analysis code.
create table if not exists submissions (
  id          bigint generated always as identity primary key,
  submitter   text not null,
  arxiv_id    text not null,
  title       text not null,
  qasm        text not null,
  repo_url    text,
  status      text not null default 'pending',  -- pending/done/rejected
  circuit_id  text,
  note        text,
  created_at  timestamptz not null default now(),
  processed_at timestamptz
);
create index if not exists submissions_status_idx on submissions (status);
alter table submissions enable row level security;

-- Denormalised best (lowest) reported energy for VQE/QAOA leaderboards.
alter table circuit_bodies add column if not exists best_energy double precision;

alter table api_tokens add column if not exists role text not null default 'user';
alter table circuit_bodies add column if not exists energy_verified boolean not null default false;
alter table circuit_bodies add column if not exists verified_energy double precision;

-- Grants for the anon/authenticated roles used by Pages Functions reads
-- (RLS policies above still apply).  Without these, PostgREST returns
-- 42501 permission denied for view circuit_entries (measured 2026-12-24).
grant select on circuit_entries to anon, authenticated;
grant select on papers, circuit_bodies, circuit_sources, benchmark_runs,
  observables, claims to anon, authenticated;
