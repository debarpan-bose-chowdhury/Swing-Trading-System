-- Migration 3: a run in progress. An update or backfill marks its runs row running from its start (Store.start_run) until finish_run,
-- so a reader can tell the store is still being written (each step commits on its own). Older runs have all ended.
ALTER TABLE runs ADD COLUMN running BOOLEAN DEFAULT false;
