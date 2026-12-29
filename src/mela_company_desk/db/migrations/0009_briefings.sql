-- The weekly briefing, as it was written. It is only added to, so earlier ones stay readable.
CREATE TABLE reports.briefings (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id      bigint NOT NULL,         -- of audit.job_runs; one briefing has a row per language
    created_at  timestamptz NOT NULL DEFAULT now(),
    as_of       date NOT NULL,
    language    text NOT NULL,
    tools       text[] NOT NULL CHECK (cardinality(tools) > 0),  -- who may not use all, may not read it
    model       text,                    -- who wrote the summary; null: the fixed text
    content     jsonb NOT NULL,
    UNIQUE (run_id, language)
);
