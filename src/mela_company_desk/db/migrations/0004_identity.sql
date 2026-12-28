-- Identity resolution: which records are one company or one invoice, why, and who said so.

-- The rule that joined a record to the others of its company, or `person`. Empty for a company
-- that only one record knows.
ALTER TABLE core.company_source_ids
    ADD COLUMN matched_by text,
    ADD COLUMN confidence numeric(4,3);

-- Which record of which system is which invoice. core.invoices has one row per real invoice, and
-- its own `source` and `source_id` are those of the record that its amounts come from.
CREATE TABLE core.invoice_source_ids (
    source      text NOT NULL,
    source_id   text NOT NULL,
    invoice_id  bigint NOT NULL REFERENCES core.invoices (id) ON DELETE CASCADE,
    matched_by  text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (source, source_id)
);
CREATE INDEX invoice_source_ids_invoice ON core.invoice_source_ids (invoice_id);
INSERT INTO core.invoice_source_ids (source, source_id, invoice_id)
    SELECT source, source_id, id FROM core.invoices;

-- A load may hand the leading record of one invoice to another one.
ALTER TABLE core.invoices
    DROP CONSTRAINT invoices_source_source_id_key,
    ADD CONSTRAINT invoices_source_source_id_key UNIQUE (source, source_id)
        DEFERRABLE INITIALLY IMMEDIATE;

-- Matches that nobody has confirmed. The id is the number a person accepts or rejects. It stays
-- the same for as long as the match is waiting.
CREATE TABLE core.match_suggestions (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_a     text NOT NULL,
    entity_a     text NOT NULL CHECK (entity_a IN ('companies', 'accounts', 'invoices')),
    source_id_a  text NOT NULL,
    source_b     text NOT NULL,
    entity_b     text NOT NULL CHECK (entity_b IN ('companies', 'accounts', 'invoices')),
    source_id_b  text NOT NULL,
    reason       text NOT NULL,
    confidence   numeric(4,3),
    created_at   timestamptz NOT NULL DEFAULT now(),
    CHECK ((entity_a = 'invoices') = (entity_b = 'invoices')),
    UNIQUE (source_a, entity_a, source_id_a, source_b, entity_b, source_id_b)
);

-- The invoices that would no longer count if the match were accepted. One can be at stake in
-- several matches.
CREATE TABLE core.match_suggestion_invoices (
    suggestion_id  bigint NOT NULL REFERENCES core.match_suggestions (id) ON DELETE CASCADE,
    invoice_id     bigint NOT NULL REFERENCES core.invoices (id) ON DELETE CASCADE,
    PRIMARY KEY (suggestion_id, invoice_id)
);
CREATE INDEX match_suggestion_invoices_invoice ON core.match_suggestion_invoices (invoice_id);

-- What people decided about two records. The latest decision on a pair counts.
CREATE TABLE core.match_decisions (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_a     text NOT NULL,
    entity_a     text NOT NULL CHECK (entity_a IN ('companies', 'accounts', 'invoices')),
    source_id_a  text NOT NULL,
    source_b     text NOT NULL,
    entity_b     text NOT NULL CHECK (entity_b IN ('companies', 'accounts', 'invoices')),
    source_id_b  text NOT NULL,
    same         boolean NOT NULL,
    decided_by   text,
    decided_at   timestamptz NOT NULL DEFAULT now(),
    CHECK ((entity_a = 'invoices') = (entity_b = 'invoices'))
);

-- One row per load from staging into core, written when it starts.
CREATE TABLE audit.load_runs (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    started_at   timestamptz NOT NULL DEFAULT now(),
    finished_at  timestamptz,
    status       text NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'ok', 'failed')),
    counts       jsonb,
    problems     jsonb,                  -- records by their ids, never other values
    error        text,
    CHECK ((status = 'running') = (finished_at IS NULL))
);

CREATE OR REPLACE FUNCTION audit.keep_finished_runs() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'a finished run cannot be changed';
END $$;

CREATE TRIGGER keep_finished_runs BEFORE UPDATE ON audit.load_runs
    FOR EACH ROW WHEN (OLD.finished_at IS NOT NULL)
    EXECUTE FUNCTION audit.keep_finished_runs();
