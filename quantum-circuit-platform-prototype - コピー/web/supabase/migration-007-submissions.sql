create table if not exists submissions (
  id bigint generated always as identity primary key,
  submitter text not null, arxiv_id text not null, title text not null,
  qasm text not null, repo_url text,
  status text not null default 'pending',
  circuit_id text, note text,
  created_at timestamptz not null default now(), processed_at timestamptz
);
create index if not exists submissions_status_idx on submissions (status);
alter table submissions enable row level security;
