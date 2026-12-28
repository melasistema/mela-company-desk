# Security

## Reporting a vulnerability

Please report privately rather than in a public issue: open a
[security advisory](https://github.com/melasistema/mela-company-desk/security/advisories/new)
on this repository, or write to **info@melasistema.com**.

Include what you did, what happened, the version, which LLM provider and
model, and the relevant part of your config with every secret and business
detail taken out.

This is a one-person project. You should get an acknowledgement within a week.
Fixes go out as a patch release, and the advisory is published with it and
credits you unless you would rather it did not.

## What is in scope

The tool reads a company's systems and documents and lets an AI model ask
questions of them. The guarantees below are what it promises; breaking any of
them is worth reporting:

- **Read-only.** A connector that writes to, deletes from or changes a source
  system, or a tool that changes data, through any path — including a crafted
  config file, a crafted source record or a question to the model.
- **Document roles.** A caller learning anything about a document their roles
  may not read: its text, its title, that it exists, or how many there are —
  in an answer, a count, an error, a citation, a `replaced_by` or the timing.
- **Prompt injection past a boundary.** Text in a document, an e-mail or a
  source record that gets a tool to run with roles or parameters the caller
  does not have, or that reaches SQL other than the fixed, bound queries.
- **Secrets.** An API key, a password or a connector credential appearing in a
  log, the audit, an answer, an alert, an error or the desktop app.
- **The config files.** YAML is loaded with `yaml.safe_load`. A config file
  that gets code to run, or a declared tool whose SQL reaches beyond the
  `core` views, is a vulnerability.
- **The desktop app.** Script or HTML from an answer or a document running in
  the app.

## What is not a vulnerability

**A model writing a wrong sentence.** Language models make mistakes in prose.
The figure check exists to catch the numbers among them, and a figure that
gets past it unflagged is a bug worth an ordinary issue — but a model
misreading a question, or wording an answer badly, is not a security problem.

**What a connector is allowed to read.** A connector reads what its
credentials can read. Giving it a user with more than read access, or a folder
holding more than it should, is a configuration choice — the docs say to use
read-only credentials and mounts.

**Third-party systems.** The LLM server, the database and the source systems
have their own advisories, though we would still like to hear if this tool
makes a known issue easier to reach.

## Versions

Fixes land on the latest release. There are no maintained older branches —
0.x means the current version is the supported one.
