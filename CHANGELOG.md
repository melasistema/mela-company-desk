# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- A company is described in a folder of YAML files: who it is, its source
  systems, how records are matched, its metrics, its own tools, document roles,
  AI models, schedules, alerts, and what the AI is told about the business.
- `mela-company-desk config check` validates that folder and reports every
  problem in one run, by file and setting. Unknown keys are refused with a
  suggestion, secrets are accepted only as `${ENV_VAR}`, and no message repeats
  a value it found. `--offline` checks a folder with no secrets at hand. The
  source systems themselves are not contacted yet.
- `mela-company-desk config init` starts a folder from starters for a type of
  business (manufacturing, retail, services) and for its systems (an ERP
  database or its exports, a CRM with a REST API, FatturaPA e-invoices). The
  files are copied and then belong to the company; none is ever overwritten.
- `mela-company-desk config schema` writes a JSON Schema for each file, so an
  editor can autocomplete and check it.
- English and Italian, with English as the default. Each language is one file,
  and adding one needs no change to the code. Config files accept the languages
  that ship and no others.
- `mela-company-desk db migrate` creates the database, or brings it up to date:
  one canonical model for companies, contacts, orders, invoices and payments,
  whatever systems they come from, and an audit of every tool call and sync.
  Each part of the software has its own database role with only the rights it
  needs. The one behind the tools can only read. A new installation needs
  the role passwords listed in `.env.example`.
- `mela-company-desk db seed` loads two years of a fictional company's orders,
  invoices and payments, to develop and try the software with. Its dates lead up
  to today, and it holds situations with a known answer: late payers, a credit
  note, an invoice sent twice. It refuses a database that holds any other data,
  and `--remove` takes it out again.
- `config check` knows the canonical model: it refuses a connector field or a
  metric that names something the model does not have, and names the required
  fields a connector leaves out.
- `config.example/`, a fictional company that shows the settings in use.
- A Docker setup with PostgreSQL, pgvector and the application. One image
  serves every company: the config folder is mounted, read-only.
