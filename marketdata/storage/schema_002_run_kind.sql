-- Migration 2: what a run is. 'run' is an update or a backfill (the run check and status report); 'maintenance' is a write by hand
-- (import-tri, clear-refusal), which never becomes "the last run". Older runs are all updates or backfills.
ALTER TABLE runs ADD COLUMN kind VARCHAR DEFAULT 'run';
