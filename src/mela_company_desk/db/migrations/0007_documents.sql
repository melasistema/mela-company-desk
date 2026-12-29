-- The documents of the company: what the indexer found in the folders of roles.yaml. Who may read a
-- folder is not here but in roles.yaml, so that a change there counts at once.
CREATE TABLE docs.folders (
    name               text PRIMARY KEY,
    -- Of the companies that its documents were compared with.
    companies_hash     text,
    register_problems  jsonb NOT NULL DEFAULT '[]'
);

CREATE TABLE docs.documents (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    folder        text NOT NULL REFERENCES docs.folders ON DELETE CASCADE,
    path          text NOT NULL,             -- below the folder
    title         text NOT NULL,
    own_title     text NOT NULL,             -- the title without a register
    extension     text NOT NULL,
    size_bytes    bigint NOT NULL,
    modified_at   timestamptz NOT NULL,
    sha256        text NOT NULL,             -- tells a moved file from a new one
    -- read: its text can be searched. name_only: a type that has none. waiting: for a program that
    -- is only in the indexer (`problem` says which), and found by its name until then.
    status        text NOT NULL
        CHECK (status IN ('read', 'name_only', 'no_text', 'unreadable', 'waiting')),
    problem       text,
    from_image    boolean NOT NULL DEFAULT false,   -- some of its text was recognized (OCR)
    pages         integer,
    reader        text NOT NULL,             -- the version of the software that read it
    first_seen_at timestamptz NOT NULL DEFAULT now(),
    read_at       timestamptz NOT NULL DEFAULT now(),

    -- From the register. All empty for a document that it does not list.
    curated       boolean NOT NULL DEFAULT false,
    description   text,
    type          text,
    owner         text,
    version       text,
    draft         boolean NOT NULL DEFAULT false,
    valid_from    date,
    review_by     date,
    used_with     text[] NOT NULL DEFAULT '{}',
    replaced_by   bigint REFERENCES docs.documents ON DELETE SET NULL,
    UNIQUE (folder, path)
);
CREATE INDEX documents_replaced ON docs.documents (replaced_by) WHERE replaced_by IS NOT NULL;
CREATE INDEX documents_used_with ON docs.documents USING gin (used_with) WHERE curated;

CREATE TABLE docs.passages (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    document_id    bigint NOT NULL REFERENCES docs.documents ON DELETE CASCADE,
    -- 0 is not from the text: the title, the path and the description, so that every file is found.
    ordinal        integer NOT NULL,
    page           integer,                  -- of a PDF; also a slide or a sheet
    heading        text,
    text           text NOT NULL,
    from_image     boolean NOT NULL DEFAULT false,
    words          tsvector NOT NULL,
    -- Without a size, so that another model needs no migration. There is no index: a search
    -- compares all passages that the caller may read, and so never misses one.
    embedding      halfvec,
    -- The model it was sent to. With no embedding: the model refused this text.
    embedded_with  text,
    UNIQUE (document_id, ordinal)
);
CREATE INDEX passages_words ON docs.passages USING gin (words);

-- Which companies a document names. Worked out again when the companies change.
CREATE TABLE docs.document_companies (
    document_id  bigint NOT NULL REFERENCES docs.documents ON DELETE CASCADE,
    company_id   bigint NOT NULL,
    PRIMARY KEY (document_id, company_id)
);
CREATE INDEX document_companies_company ON docs.document_companies (company_id);

-- One row per scan of the folders, written when it starts.
CREATE TABLE audit.scan_runs (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    started_at   timestamptz NOT NULL DEFAULT now(),
    finished_at  timestamptz,
    status       text NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'ok', 'failed')),
    counts       jsonb,                      -- per folder
    problems     jsonb,
    error        text,
    CHECK ((status = 'running') = (finished_at IS NULL))
);
CREATE INDEX scan_runs_latest ON audit.scan_runs (started_at DESC);

CREATE TRIGGER keep_finished_runs BEFORE UPDATE ON audit.scan_runs
    FOR EACH ROW WHEN (OLD.finished_at IS NOT NULL)
    EXECUTE FUNCTION audit.keep_finished_runs();
