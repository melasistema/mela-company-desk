# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.3.0] - 2026-12-30

### Added

- Each department has a page of its own in the desktop app, with its figures,
  its lists, the months as bars, its largest suppliers or customers and what
  there is to check, next to its actions. The page of the documents starts with
  a large search. A company chooses what is on them under `page` in `desk.yaml`:
  every panel is a button that exists, so its figure always equals the list that
  it opens, and nobody sees a panel of a list that is not for them. Without
  `page` a department shows its actions alone.
- The ready-made settings have a list of the revenue by month.

### Changed

- The button "Spend by month" shows whole calendar months, as the chart does, and
  no longer has a field for how many. The assistant answers as before.
- The README says what is in this repository, what is fitted to a company, what the check
  of the figures does not see, and how to try it.
- A figure from a list with one row for each company says how many companies
  there are, and not how many rows.

### Fixed

- A load into the master records that failed waited for the next sync, which with a
  daily schedule left the figures a day old. It is now tried again after 15, 30 and
  60 minutes, also after a restart. Run `db migrate` once: the scheduler reads one
  more column of its own record.
- A document showed each of its headings twice.
- A figure that failed and was asked for again kept a second frame around it.

### Commits

- retry a failed load and complete the README (bc0d37a)
- **desktop:** give each department a page of its own (974099b)

## [0.2.0] - 2026-12-30

### Added

- The desktop app has a rail with the departments, what there is to check, the
  briefing and the settings, always one click away. Its window can now be as
  narrow as a phone; the rail then becomes a bar at the bottom, and the pinned
  buttons come first.
- In `desk.yaml` a department can have a `short` name of up to 12 characters
  for that rail, and an `icon`. Both are optional: without them the app uses
  the title and a general icon.
- The start page of the desktop app shows figures above the buttons: what
  customers owe, what is to be paid, the open orders, the spend with suppliers
  by month against the months before, and what needs attention. A company
  chooses them under `home` in `desk.yaml`. A figure is the total of a list that
  has a button, so it always equals the list it opens, and nobody sees a figure
  of a list that is not for them. Without `home` there are only the buttons.
- A list says how much of its total is how late, and how many companies it is
  about. If it is empty only because of a box that is ticked, it says what there
  is without it. On a phone each row has two lines and opens to the rest, and
  the order is chosen above the list.
- The assistant suggests questions to start from. A click writes one in the
  field, where it can be changed before it is sent. A company writes its own
  under `examples` in `desk.yaml`, and nobody sees one that needs a tool they
  may not use.
- The briefing in the desktop app starts with its figures: the spend with
  suppliers over 12 and 3 months, and what customers owe past the due date. A
  click on one opens the list of that day, further down. Briefings written
  before this have no figures.
- What there is to check shows the two invoices of a possible duplicate side by
  side, with what is the same, and each company that shares a bank account with
  the way to its page. The whole lists are one click away, with their counts.
- The page of a company in the desktop app shows how things stand: what is to be
  paid or overdue, the spend or revenue over 12 months against the 12 before,
  the open orders, the latest invoices with their status, the months as bars,
  the contacts, and the documents that name it. What the checks found about the
  company comes first. A company that is both supplier and customer has the two
  one after the other, and never one sum of the two. In `desk.yaml` an entry of
  `company_page` says with `side` whom it is for, and with `as` whether it is a
  `figure`, a `table` or a `chart`; without them it is a table, as before.
- What is behind an answer of the assistant stands beside it, or under it in a
  narrow window. A result with a single row is a short list of facts that opens
  the page of the company. A document that the answer names is quoted there and
  opens at that page; what else was read is folded away.
- `mela-company-desk briefing` says what it is doing while a model writes, which
  can take minutes, and that nothing was stored if it is stopped.
- `POST /desk/{button}` takes `summary: true`, for the totals of a list without
  its rows. `GET /desk/lead` gives the figures of the large panel, and
  `GET /desk` the settings of the start page and the date of the latest
  briefing. Findings in `GET /alerts` have a `title`, an `about` and their `facts` as
  fields, and `lists` names the buttons with the whole lists. A briefing has
  `figures`.
- The desktop app has a switch between light and dark, and one for the language,
  next to the search. The languages are the ones the app comes with. In the
  settings, which have both too, each can also follow the computer. A window
  narrower than 768 pixels has them only there.

### Changed

- The desktop app has a new look, light or dark, with its own
  typefaces (Inter and Sora, both under the SIL Open Font License) and a new
  icon. A test checks that every text can be read on its ground.
- The favourites are now called pinned actions. Those that were set stay.
- Lists in the desktop app say "in 4 days" for what is not due yet, where the
  column was empty before.

### Commits

- **desktop:** show what is behind an answer beside it (2fdbec7)
- **desktop:** add the company page and switches for look and language (17877fc)
- **desktop:** show briefing figures and compare duplicate invoices (453baa9)
- **desktop:** let the assistant suggest questions to start from (325d659)
- **desktop:** give the app a new look and a start page with figures (976402e)

## [0.1.0] - 2026-12-29

### Added

- A company is described in a folder of YAML files: who it is, its source
  systems, how records are matched, its metrics, its own tools, document roles,
  AI models, schedules, alerts, and what the AI is told about the business.
- `mela-company-desk config check` validates that folder and reports every
  problem in one run, by file and setting. Unknown keys are refused with a
  suggestion, secrets are accepted only as `${ENV_VAR}`, and no message repeats
  a value it found. It also looks at each source: the folder, the files, the
  columns the settings name. `--offline` checks a folder with no secrets and no
  sources at hand.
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
- `mela-company-desk sync` reads the source systems into staging tables, which
  keep each source's own records apart. A sync is all or nothing per source, and
  it never deletes. A row it cannot read is left out and named by file, line and
  field, and its last good version stays. Every run is on record.
- `sync` ends by loading the canonical model: one row per real company and one
  per real invoice, whatever number of systems know them. Records with the same
  VAT number or tax code become one company, and two different VAT numbers never
  do. An invoice that comes from the ERP and as an e-invoice counts once, with
  its amounts from one source. A sync that finds nothing new changes nothing, and
  if a load fails, everything stays as it was.
- Matches that are not certain, such as the same IBAN or a similar name, are
  never made alone. `mela-company-desk identity review` lists them with the
  invoices that count twice if they are the same, and `identity accept` and
  `identity reject` settle them for good. `identity link` and `identity separate`
  do it for any two records.
- Tools answer the first questions exactly, without a model:
  `mela-company-desk call` finds a company and shows what was spent with it or
  invoiced to it, the top suppliers and customers, how spend changes from one
  period to the next, the latest invoices, and what customers owe past the due
  date. Currencies are never added together, and a result says how much of it may
  be counted twice while a match waits to be confirmed. `call --list` shows every
  tool and what it takes.
- `db migrate` turns each metric of `metrics.yaml` into a database view, and every
  tool reads that view. It now needs a config folder. If the file changes
  afterwards, the tools refuse until it is run again.
- The tools a company declares in `tools/` can be run. Their SQL is checked with
  the rest of the config, may read the metric views and nothing else, and runs
  under a database role that has no other rights. `config check` warns about SQL
  that adds amounts without looking at their currency.
- `tools` in `roles.yaml` says which role may use which tool. Without it, every role
  may use every tool.
- Every tool call is recorded with who asked, what, and how long it took. If it
  cannot be recorded, no result is given.
- `mela-company-desk ask` answers a question in plain language. A model, local or
  hosted, chooses the tools and writes the words, in the language of the question.
  Local models run behind any server with an OpenAI-compatible API, and Claude
  through its official SDK. The key of an external provider is `LLM_API_KEY`, whichever
  provider it is, and that of a server of your own is `LOCAL_LLM_KEY`. The model is told about the business from
  `instructions.yaml`, and never of a tool the asker may not use.
- Every figure and date in an answer is compared with what the tools returned. If
  something does not match, the model may correct its answer once. What still does
  not match is flagged, and the text is never changed. An id or a count does not
  pass for an amount.
- `mela-company-desk eval` puts a set of questions to a model and checks the answers
  by fixed rules, to choose a model or change the instructions on evidence.
- Lists at the push of a button, without a model. `desk.yaml` arranges a company's
  queries by department, and says what is shown about one company. A list is whole,
  can be sorted by any column, comes in pages of 100 rows, and has its totals from
  the database, for each currency. `mela-company-desk desk` lists the buttons a role
  has, shows one, and exports it as CSV. An export of more than 50,000 rows is
  refused, not cut.
- The starters bring the first buttons: all customers and suppliers, customers that
  only the CRM knows, unpaid customer invoices, supplier invoices to pay, open orders
  and spend by supplier. The new views `core.v_companies` and `core.v_orders` are
  behind them, so `db migrate` has to run again. A metric can no longer be called
  `companies` or `orders`.
- A declared tool can have a `title`, `totals`, headings for its `columns` and a
  parameter of the type `company`. `for` says whether people, the model or both use it.
- An HTTP API, `mela-company-desk serve`, for the desktop app and other systems: the
  buttons with their lists and CSV exports, the tools, and questions to the model. Every
  caller needs a key with its own roles, and the server does not start without one. Errors
  are in the language of the caller, and carry the id under which the call is on record.
  In Docker it is a container of its own, without any password that could change the data.
- A desktop app for macOS, Windows and Linux. It has the buttons of each department, whole
  lists with their totals, sorting and CSV export, and a page for each company with the
  systems that know it. One field searches companies and buttons, favourites can be pinned,
  and the time of the last sync is always in view. It works without a model, in English and
  Italian. Its key is kept in the keychain of the computer, and is sent
  only over an encrypted connection, except to a server on the same computer. The packages are not signed yet.
- The HTTP API gives one company with the systems that know it, and when each source was
  last read. `db migrate` has to run again for it.
- `llm.yaml` is optional. Without it there is no AI model, and everything but asking
  questions works.
- Every question is on record with the model, the time it took and the result of
  the check, but without its text. If it cannot be recorded, no answer is given.
- `config check` says whether each model of `llm.yaml` can be reached.
- New settings: `invoices` in `identity.yaml` says which source's invoices count
  where two systems cannot be paired, `refers_to` in a connector whose ids it
  uses, and `missing` what happens to records that are gone from the source. A
  connector that refers to records it does not provide now needs `refers_to`.
- Exported CSV and XLSX files can be a source. The columns are matched to the
  canonical model in the config: with several columns as one id, fixed values,
  amounts added up over the lines of an invoice, and rows to leave out. An
  amount such as 1.234 that could be thousands or decimals is never guessed.
- E-invoices can be a source: FatturaPA, also signed (`.p7m`), and UBL for Peppol
  and XRechnung. An invoice that is not addressed to the company is refused, and
  self-invoices and integrations that would count twice are left out unless asked
  for. Signatures are not verified.
- A starter for a flat FatturaPA export, with one CSV row per invoice line.
- Live systems can be a source: a PostgreSQL database, and a REST API that answers with
  JSON, with a token, a password or OAuth2, and with any of the usual ways to page. That
  includes OData, as in SAP S/4HANA and Dynamics 365, which has a starter of its own; no such
  system has been tried yet. A database is read in a read-only transaction, and an API only with GET.
- A sync of such a source reads only what changed. A row that was rejected is read again
  until it is repaired, a changed mapping reads everything once more, and `full` in a
  connector says when to read everything anyway, since only that finds deleted records.
- `mela-company-desk schedule` runs each connector when its `schedule` says so, makes up for
  a missed run, and tries a failed one again. In Docker it is a container of its own,
  `scheduler`. `schedule --list` shows the next runs. `db migrate` has to run again for it.
- The company's documents can be searched, by meaning and by words, in any language. Folders are
  read and kept in step: new, changed, moved and deleted files, and never a write. A folder that is
  missing or empty deletes nothing. PDF, Office, OpenDocument, e-mail, text and scans are read, and of any
  other file its name can be found. Each folder is visible only to the roles that `roles.yaml` names,
  and for others a document is not there at all.
- Reference documents, such as procedures, policies and templates, come first. `knowledge.yaml` says
  which types a company has, and a spreadsheet that people keep says which version holds, who owns it and
  when it is due for review. What is missing or overdue is a list of its own. A document can be shown
  under the lists it is used with, such as the reminder procedure under the unpaid invoices.
- In the app and the API: a search, the templates, all documents and those to review, the documents
  that name a company, and the text of each by page.
- `ask` and `/chat` answer from documents too, with title and page. Passages of reference documents that
  fit a question go to the model with it. A figure that is only in a document has to be given with its title.
- The app has an assistant, if the server has a model. It answers from the data and the documents
  together, says what it is looking up, and can be stopped. Under an answer are its check, the documents it
  names, with a link to the page, and the lists behind it. It takes follow-up questions, and offers a
  list that already has the answer before it is asked. A conversation is kept nowhere.
- An answer about figures and a document gives both and does not say which rule of the document applies to
  which invoice. The local model got that wrong, with every figure right.
- `/chat` can send its steps as lines while it works, and takes the exchanges that a question follows on. A
  figure of an earlier answer has to be looked up again, or it is flagged. Whoever hangs up stops the
  question. `ask` shows the steps on stderr.
- `mela-company-desk docs scan` reads the folders now, `docs watch` at the times of
  `documents_scan`, and `docs register` writes a first register to complete. In Docker the reading is done by a
  container of its own, `indexer`, which needs `DOC_WRITER_PASSWORD`. `db migrate` has to run again.
- The audit keeps no words of a search in documents, but which documents were shown to whom.
- A source counts as out of date when a scheduled sync of it was missed, and no longer after
  24 hours whatever its schedule.
- A date that a source gives as a moment in another time zone is the day it was in the
  company: 31 January 23:00 in UTC is 1 February in Rome.
- Other packages can add kinds of source system.
- `config.example/`, a fictional company that shows the settings in use.
- `mela-company-desk config demo-files` writes that company's ERP exports and
  its suppliers' e-invoices into the config folder, to try `sync` with. They are
  generated on each machine and are not part of the repository. It never touches
  files it did not write.
- A Docker setup with PostgreSQL, pgvector and the application. One image
  serves every company: the config folder is mounted, read-only.

- Checks find what a person should look at: an invoice that came twice, more billed than the order,
  a missing order, a bank account shared by two companies, a company that one system has twice.
  They are lists behind buttons, and the assistant can use them. An amount that comes regularly,
  such as a monthly fee, is not taken for a duplicate, and neither is an invoice that a credit
  note has cancelled.
- The desktop app notifies through the notification center of macOS, Windows or Linux when there is
  something new to check: possible duplicates, shared bank accounts, documents due for review.
  The notification has no names and no amounts; the page "To check" has them. The app stays in
  the tray when its window is closed, and can start with the computer. `GET /alerts` is behind
  it, and `desktop` in `notify.yaml` chooses what people are told about.
- For companies that want it in a chat, a nightly alert sends possible duplicates, shared bank accounts and documents due for review to a chat
  (Slack, Mattermost, Google Chat). Each is sent once, again after `remind_days`, and once more
  when it is no longer found. It uses no AI model. `mela-company-desk alert --dry-run` shows what
  it would send, and `alert checked` records that somebody looked at a finding and it is fine.
- A briefing at the time of `briefing` in `schedules.yaml`: the spend of twelve months, the last three
  against the three before, what customers owe past the due date, what the checks found, and what to do, the
  most urgent first. It is on a page of the app, at `GET /briefing`, and in a chat if a webhook
  lists `briefing`. Only whoever may use every tool in it can read it. `mela-company-desk briefing` writes
  one now. `db migrate` has to run again.
- With `provider`, a model writes the summary of the briefing. Every figure and date is checked against its own
  paragraph's data, and the language too. If it is still wrong after one correction, the
  fixed text is used and the briefing says so. Without `provider` no model is used, not even the default.
- Each webhook of `notify.yaml` now needs `roles`, and its messages have only what those roles may
  see. `db migrate` has to run again.

### Fixed

- Demo files made again on another day no longer count twice. Their e-invoices have
  other dates and numbers, and those of the earlier run stayed beside them.
  `sync --renew-demo` takes out what the files no longer hold, and `config demo-files`
  says when to use it. It works for the demo company only: a real e-invoice is never
  removed.
