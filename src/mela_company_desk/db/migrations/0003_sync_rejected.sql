-- Rows a sync could not read. The reasons are in staging.<connector>_rejected.
ALTER TABLE audit.sync_runs ADD COLUMN rows_rejected integer;
