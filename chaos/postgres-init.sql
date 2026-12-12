-- Runs once, when the lab's Postgres volume is created (as lab_admin, the superuser).
-- Reelplane's login role is an ordinary role here, as on Supabase: it owns the database and
-- creates its own group roles, but it is not a superuser, so it cannot use the slots kept for
-- lab_admin (the injector) or oncall_reader (the agent).
create role reelplane login password 'reelplane' createrole;
grant pg_read_all_stats to reelplane;
create database reelplane owner reelplane;
