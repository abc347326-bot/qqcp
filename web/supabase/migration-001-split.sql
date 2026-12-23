-- Migration v1 -> v2: split the single `circuits` table into
-- papers / circuit_bodies / circuit_sources / benchmark_runs.
-- Run schema.sql first (it creates the new tables), then this file,
-- verify row counts, and only then drop the old table (last line,
-- commented out on purpose).  Benchmark run ids are recomputed with the
-- same rule the ingest API uses; md5 is used here only as a stable
-- fingerprint for migrated rows, new runs get sha256 ids from the API.

insert into papers (arxiv_id, title, authors, published, categories)
select distinct on (arxiv_id) arxiv_id, title, authors, published, categories
from circuits
on conflict (arxiv_id) do nothing;

insert into circuit_bodies (content_hash, num_qubits, depth, gate_count,
                            two_qubit_gates, metrics, svg_key, qasm_key, created_at)
select distinct on (content_hash) content_hash, num_qubits, depth, gate_count,
       two_qubit_gates, metrics, svg_key, qasm_key, created_at
from circuits
on conflict (content_hash) do nothing;

insert into circuit_sources (id, arxiv_id, body_hash, repo_url, commit_sha,
                             path, license_file, discovered_at)
select id, arxiv_id, content_hash, repo_url, commit_sha, path, license_file,
       created_at
from circuits
on conflict (id) do nothing;

insert into benchmark_runs (id, body_hash, engine, backend, shots, seed,
                            status, config, result, created_at)
select md5(content_hash || '|' || coalesce(simulation->>'engine', '') || '|' ||
           coalesce(simulation->>'backend', '') || '|' ||
           coalesce(simulation->>'shots', '') || '|' ||
           coalesce(simulation->>'seed', '')),
       content_hash,
       coalesce(simulation->>'engine', 'unknown'),
       simulation->>'backend',
       nullif(simulation->>'shots', '')::int,
       nullif(simulation->>'seed', '')::bigint,
       coalesce(simulation->>'status', 'ok'),
       '{}'::jsonb,
       simulation,
       created_at
from circuits
on conflict (id) do nothing;

-- Verification (run manually):
--   select (select count(*) from circuits) as v1_rows,
--          (select count(*) from circuit_sources) as sources,
--          (select count(*) from circuit_bodies) as bodies,
--          (select count(*) from benchmark_runs) as runs;
-- After verifying, and after deploying the v2 ingest function:
-- drop table circuits;
