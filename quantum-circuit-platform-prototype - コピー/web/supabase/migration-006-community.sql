-- Migration: unitary equivalence, weights hosting, claims, contributions.
alter table circuit_bodies add column if not exists unitary_hash text;
alter table circuit_bodies add column if not exists weights_key text;
alter table circuit_bodies add column if not exists weights_meta jsonb;
create index if not exists circuit_bodies_unitary_idx
  on circuit_bodies (unitary_hash);
create table if not exists claims (
  id bigint generated always as identity primary key,
  source_id text not null references circuit_sources (id),
  claimant text not null,
  status text not null default 'pending',
  note text, correction_qasm text,
  created_at timestamptz not null default now(), decided_at timestamptz
);
create index if not exists claims_source_idx on claims (source_id);
alter table claims enable row level security;
create policy "public read" on claims for select using (true);
alter table benchmark_runs add column if not exists contributed_by text;
