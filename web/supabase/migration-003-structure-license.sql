-- Migration: structure_hash (ansatz grouping) + license classification.
alter table circuit_bodies add column if not exists structure_hash text;
create index if not exists circuit_bodies_structure_idx
  on circuit_bodies (structure_hash);
alter table circuit_sources add column if not exists license_spdx text;
alter table circuit_sources add column if not exists commercial_use
  text not null default 'unknown';
-- Recreate circuit_entries view from schema.sql to expose new columns.
-- Existing bodies get structure_hash on next ingest (merge-duplicates).
