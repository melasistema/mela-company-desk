-- The connectors' own tables, created by each sync as it needs them.
CREATE SCHEMA staging;

-- Documents. The tables come with the indexer.
CREATE EXTENSION IF NOT EXISTS vector;
CREATE SCHEMA docs;

CREATE SCHEMA audit;

-- One row per tool call, whether a model, the briefing or a person made it.
CREATE TABLE audit.tool_calls (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    created_at   timestamptz NOT NULL DEFAULT now(),
    request_id   text NOT NULL,
    caller       text,                   -- a key id, never the key
    provider     text,
    model        text,
    tool_name    text NOT NULL,
    arguments    jsonb NOT NULL,
    ok           boolean NOT NULL,
    error        text,
    duration_ms  integer NOT NULL
);
CREATE INDEX tool_calls_request ON audit.tool_calls (request_id);
CREATE INDEX tool_calls_created ON audit.tool_calls (created_at);

-- One row per entity of a connector run. It is written when the run starts, so that a run that
-- crashed is still on record.
CREATE TABLE audit.sync_runs (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id        text NOT NULL,         -- shared by the entities of one run
    connector     text NOT NULL,
    entity        text NOT NULL,
    full_sync     boolean NOT NULL,
    started_at    timestamptz NOT NULL DEFAULT now(),
    finished_at   timestamptz,
    status        text NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'ok', 'failed')),
    rows_read     integer,
    rows_changed  integer,
    watermark     text,                  -- where the next run continues
    error         text,
    CHECK ((status = 'running') = (finished_at IS NULL))
);
CREATE INDEX sync_runs_latest ON audit.sync_runs (connector, entity, started_at DESC);

CREATE FUNCTION audit.keep_finished_runs() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'a finished sync run cannot be changed';
END $$;

CREATE TRIGGER keep_finished_runs BEFORE UPDATE ON audit.sync_runs
    FOR EACH ROW WHEN (OLD.finished_at IS NOT NULL)
    EXECUTE FUNCTION audit.keep_finished_runs();
