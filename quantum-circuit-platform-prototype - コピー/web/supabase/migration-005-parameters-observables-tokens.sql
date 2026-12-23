-- Migration: parameterized circuits, observables, personal API tokens.
alter table circuit_bodies add column if not exists is_parameterized
  boolean not null default false;
alter table circuit_bodies add column if not exists parameters_key text;
create table if not exists observables (
  id text primary key,
  body_hash text not null references circuit_bodies (content_hash),
  name text, terms jsonb not null,
  expectation_exact double precision,
  created_at timestamptz not null default now(),
  unique (body_hash, id)
);
create index if not exists observables_body_idx on observables (body_hash);
alter table observables enable row level security;
create policy "public read" on observables for select using (true);
create table if not exists api_tokens (
  token_hash text primary key, user_label text not null,
  created_at timestamptz not null default now(), revoked_at timestamptz
);
alter table api_tokens enable row level security;
