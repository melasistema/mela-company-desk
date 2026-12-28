-- One row per question put to a model. Its tool calls are in audit.tool_calls, by request_id.
-- The question and the answer are not kept: what people ask can be personal data.
CREATE TABLE audit.questions (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    created_at   timestamptz NOT NULL DEFAULT now(),
    request_id   text NOT NULL,
    caller       text,                   -- a key id, never the key
    provider     text NOT NULL,          -- its name in llm.yaml
    model        text NOT NULL,          -- the one that answered
    steps        integer NOT NULL,
    stop         text NOT NULL,          -- answered, or why not
    tokens_in    integer NOT NULL,
    tokens_out   integer NOT NULL,
    duration_ms  integer NOT NULL,
    checked      integer NOT NULL,       -- figures and dates in the answer
    corrected    integer NOT NULL,       -- wrong at first, gone after the model was told
    flagged      integer NOT NULL        -- still not found in any result
);
CREATE INDEX questions_request ON audit.questions (request_id);
CREATE INDEX questions_created ON audit.questions (created_at);
