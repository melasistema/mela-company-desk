-- What a person has checked, and what was sent to whom.

-- The bank account of each record, normalized. core.companies has only the one of the preferred
-- source, and an account that two companies share can be in any of them.
ALTER TABLE core.company_source_ids ADD COLUMN iban text;
CREATE INDEX company_source_ids_iban ON core.company_source_ids (iban) WHERE iban IS NOT NULL;

CREATE SCHEMA reports;

-- What people said about a finding of the checks, such as invoices:12-34. The latest one counts.
CREATE TABLE reports.decisions (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    finding     text NOT NULL,
    fine        boolean NOT NULL,        -- false: it is to be reported again
    decided_by  text,
    decided_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX decisions_finding ON reports.decisions (finding, id DESC);

-- One row per run of a scheduled job, written when it starts.
CREATE TABLE audit.job_runs (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    job          text NOT NULL CHECK (job IN ('alert', 'briefing')),
    started_at   timestamptz NOT NULL DEFAULT now(),
    finished_at  timestamptz,
    status       text NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'ok', 'failed')),
    counts       jsonb,
    error        text,
    CHECK ((status = 'running') = (finished_at IS NULL))
);
CREATE INDEX job_runs_latest ON audit.job_runs (job, started_at DESC);

CREATE TRIGGER keep_finished_runs BEFORE UPDATE ON audit.job_runs
    FOR EACH ROW WHEN (OLD.finished_at IS NOT NULL)
    EXECUTE FUNCTION audit.keep_finished_runs();

-- One row per finding that a webhook was told about: by ids, without names or amounts.
CREATE TABLE audit.notices (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id      bigint NOT NULL REFERENCES audit.job_runs,
    created_at  timestamptz NOT NULL DEFAULT now(),
    webhook     text NOT NULL,           -- a hash of its address, which is a secret
    event       text NOT NULL,           -- as notify.yaml names it
    finding     text NOT NULL,
    what        text NOT NULL CHECK (what IN ('new', 'reminder', 'gone'))
);
CREATE INDEX notices_finding ON audit.notices (webhook, finding, id DESC);
