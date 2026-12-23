alter table api_tokens add column if not exists role text not null default 'user';
alter table circuit_bodies add column if not exists energy_verified boolean not null default false;
alter table circuit_bodies add column if not exists verified_energy double precision;
