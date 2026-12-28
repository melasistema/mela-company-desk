-- The canonical model. Every source system is mapped to these tables, and every tool reads them.
-- canonical.py describes the same fields; a test holds the two together.
--
-- `source` is the name of the connector, as free text: a new system never needs a migration.
--
-- What a source gets wrong is stored, not refused: two companies may share a VAT number, and
-- gross may differ from net + VAT (stamp duty, withholding, rounding). A strict constraint would
-- stop a whole sync over one row. The data-quality tools report such rows.
CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE SCHEMA core;

-- One row per real company, whatever number of systems know it. Whether it is a supplier or a
-- customer follows from its documents.
CREATE TABLE core.companies (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name        text NOT NULL,
    vat_id      text,
    tax_id      text,
    iban        text,
    country     text,
    city        text,
    email       text,
    phone       text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX companies_vat_id ON core.companies (vat_id);
CREATE INDEX companies_iban ON core.companies (iban);
CREATE INDEX companies_name ON core.companies USING gin (name gin_trgm_ops);

-- Which record of which system is which company. The entity is part of the key, because one
-- CRM can have a company 5 and an account 5.
CREATE TABLE core.company_source_ids (
    source      text NOT NULL,
    entity      text NOT NULL CHECK (entity IN ('companies', 'accounts')),
    source_id   text NOT NULL,
    company_id  bigint NOT NULL REFERENCES core.companies (id),
    created_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (source, entity, source_id)
);
CREATE INDEX company_source_ids_company ON core.company_source_ids (company_id);

CREATE TABLE core.accounts (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source      text NOT NULL,
    source_id   text NOT NULL,
    company_id  bigint NOT NULL REFERENCES core.companies (id),
    name        text NOT NULL,
    vat_id      text,
    email       text,
    phone       text,
    owner       text,
    segment     text,
    status      text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (source, source_id)
);
CREATE INDEX accounts_company ON core.accounts (company_id);

CREATE TABLE core.contacts (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source      text NOT NULL,
    source_id   text NOT NULL,
    company_id  bigint NOT NULL REFERENCES core.companies (id),
    name        text NOT NULL,
    email       text,
    phone       text,
    job_title   text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (source, source_id)
);
CREATE INDEX contacts_company ON core.contacts (company_id);

CREATE TABLE core.purchase_orders (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source      text NOT NULL,
    source_id   text NOT NULL,
    company_id  bigint NOT NULL REFERENCES core.companies (id),
    number      text,
    order_date  date NOT NULL,
    total_net   numeric(14,2) NOT NULL,
    currency    text NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
    status      text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (source, source_id)
);
CREATE INDEX purchase_orders_company ON core.purchase_orders (company_id, order_date DESC);

CREATE TABLE core.sales_orders (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source      text NOT NULL,
    source_id   text NOT NULL,
    company_id  bigint NOT NULL REFERENCES core.companies (id),
    number      text,
    order_date  date NOT NULL,
    total_net   numeric(14,2) NOT NULL,
    currency    text NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
    status      text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (source, source_id)
);
CREATE INDEX sales_orders_company ON core.sales_orders (company_id, order_date DESC);

-- received: from a supplier. issued: to a customer. The amounts of a credit note are positive;
-- the metric subtracts them.
CREATE TABLE core.invoices (
    id                 bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source             text NOT NULL,
    source_id          text NOT NULL,
    company_id         bigint NOT NULL REFERENCES core.companies (id),
    direction          text NOT NULL CHECK (direction IN ('received', 'issued')),
    doc_type           text NOT NULL CHECK (doc_type IN ('invoice', 'credit_note')),
    number             text NOT NULL,
    invoice_date       date NOT NULL,
    due_date           date,
    net                numeric(14,2) NOT NULL,
    vat                numeric(14,2) NOT NULL,
    gross              numeric(14,2) NOT NULL,
    currency           text NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
    cost_center        text,
    purchase_order_id  bigint REFERENCES core.purchase_orders (id),
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now(),
    UNIQUE (source, source_id)
);
CREATE INDEX invoices_company ON core.invoices (company_id, invoice_date DESC);
CREATE INDEX invoices_direction ON core.invoices (direction, invoice_date);
CREATE INDEX invoices_purchase_order ON core.invoices (purchase_order_id);

CREATE TABLE core.invoice_lines (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source       text NOT NULL,
    source_id    text NOT NULL,
    invoice_id   bigint NOT NULL REFERENCES core.invoices (id) ON DELETE CASCADE,
    line_no      integer NOT NULL,
    description  text,
    quantity     numeric(14,3),
    unit_price   numeric(14,4),
    net          numeric(14,2) NOT NULL,
    vat_rate     numeric(5,2),
    cost_center  text,
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now(),
    UNIQUE (source, source_id)
);
CREATE INDEX invoice_lines_invoice ON core.invoice_lines (invoice_id, line_no);

CREATE TABLE core.payments (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source      text NOT NULL,
    source_id   text NOT NULL,
    invoice_id  bigint NOT NULL REFERENCES core.invoices (id),
    paid_on     date NOT NULL,
    amount      numeric(14,2) NOT NULL,
    currency    text NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
    method      text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (source, source_id)
);
CREATE INDEX payments_invoice ON core.payments (invoice_id);
