-- Migration v2 -> v3: OGP image + OpenQASM 2.0 export keys on circuit_bodies.
-- Existing bodies keep working with null keys; the next weekly ingest of
-- the same body fills them in (merge-duplicates upsert).
alter table circuit_bodies add column if not exists qasm2_key text;
alter table circuit_bodies add column if not exists og_key text;
-- circuit_entries view must be recreated to expose the new columns:
-- re-run the `create or replace view circuit_entries` block from schema.sql.
