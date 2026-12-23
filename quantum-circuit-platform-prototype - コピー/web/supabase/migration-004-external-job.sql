-- Migration: async hardware jobs (submit cron / poll cron split).
alter table benchmark_runs add column if not exists external_job_id text;
create index if not exists benchmark_runs_pending_idx
  on benchmark_runs (status) where status = 'submitted';
