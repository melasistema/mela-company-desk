-- A sync that reads only what changed has to start over when the settings of its connector change:
-- rows that were read before would keep the old mapping.
ALTER TABLE audit.sync_runs ADD COLUMN settings_hash text;
