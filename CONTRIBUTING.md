# Contributing

Thank you for looking. Mela Company Desk is maintained by one person,
Luca Visciola (Melasistema), and it is shaped by a few rules that matter more
than any feature. This file is about those rules and about running the code.

**Issues are welcome:** a bug, a question it gets wrong, a system you would
like it to read. **Pull requests are welcome by agreement:** open an issue
first and describe the change, so that no one spends a weekend on something
that cannot be merged. For work on your own company's systems, write to
**info@melasistema.com**.

## Getting set up

```bash
git clone https://github.com/melasistema/mela-company-desk.git
cd mela-company-desk

cp .env.example .env               # secrets only; fill in what you use
cp -r config.example config        # the fictional demo company, or see "Starters"

docker compose up -d --build       # the database, the app container, the HTTP API, the
                                   # scheduler and the indexer of the documents
docker compose run --rm --user "$(id -u):$(id -g)" setup demo-files   # its source files
docker compose exec app mela-company-desk db migrate   # its tables, roles and views
docker compose exec app mela-company-desk sync --all   # read them, and load the demo company
docker compose exec indexer mela-company-desk docs scan   # read its documents

python3 -m venv .venv              # for the editor, lint and unit tests
source .venv/bin/activate
pip install -e ".[dev]"

git config core.hooksPath .githooks   # once per clone; see "Commits" below
```

Then:

```bash
docker compose exec -T app pytest -q   # the whole suite, in the container
pytest tests/unit                      # what runs without a database

ruff check src tests .github           # what CI lints
mypy                                   # strict

mela-company-desk config check         # validate a config folder
```

The database tests create their own scratch database and drop it afterwards.

`ruff format` is deliberately **not** run over this project. Comments and
docstrings are wrapped by hand, and the formatter would unwrap them.
`ruff check` enforces the line limit.

### Demo data

There are two ways to get the demo company into the database, and a database
holds one of them at a time. `sync` reads it from files, as in real use (see
"Reading the sources"). `db seed` needs no files and leaves nothing to review.

`db seed` fills a local database with two years of a fictional company's
orders, invoices and payments, dated back from today. It includes situations
with a known answer, such as late payers and an invoice sent twice; they are
listed at the top of `src/mela_company_desk/demo/dataset.py`.

```bash
docker compose exec app mela-company-desk db seed --replace   # dates up to today again
docker compose exec app mela-company-desk db seed --remove    # take it out
```

It refuses a database that holds any other data. Every demo row has the source
`demo`, a name no connector may use, and `sync` refuses to load anything beside
them until they are removed.

### Reading the sources

`config demo-files` writes the same company into `config/data/`, as the files
its systems would produce: the ERP's CSV exports, and the suppliers' recent
invoices as FatturaPA. It also gets some documents, in Italian and English, with a
register. They stay on your machine: no invoice is committed to this repository, not even
an invented one.

```bash
docker compose run --rm --user "$(id -u):$(id -g)" setup demo-files
mela-company-desk config demo-files      # the same, from the virtualenv
```

Run it again for dates up to today, and then sync with `--renew-demo`:

```bash
docker compose run --rm --user "$(id -u):$(id -g)" setup demo-files
docker compose exec app mela-company-desk sync --all --renew-demo
```

`demo-files` replaces the files it wrote before, and stops if `data/erp/`, `data/einvoices/` or
`data/documents/` holds any other. The new e-invoices have other dates and numbers. A sync never
removes an e-invoice, because a real one still exists when its file is gone, so without the
option the old ones would count as well. The option refuses to run if any e-invoice, in the
files or in staging, is from a company that is not of the demo.

`sync` reads them into the `staging` schema, one table per connector and entity.

```bash
docker compose exec app mela-company-desk sync --all          # every enabled connector
docker compose exec app mela-company-desk sync erp --full     # and note what is gone
```

Rows that could not be read are in `staging.<connector>_rejected`, and every run
is in `audit.sync_runs`.

**A live PostgreSQL database** (`kind: sql`) is read with a user of its own that can only read. On
the source:

```sql
CREATE ROLE company_desk LOGIN PASSWORD '…';
GRANT CONNECT ON DATABASE erp TO company_desk;
GRANT USAGE ON SCHEMA public TO company_desk;
GRANT SELECT ON suppliers, invoices, payments TO company_desk;
```

Its address goes into `.env`, and `config check` says if that user may also write. An API
(`kind: rest`) gets a token that can only read. The starters `erp-sql`, `crm-rest` and `erp-odata`
show the settings.

With `watermark`, a sync asks only for what changed since the last one. Some things follow:

- The column has to change with every change of the record. A time is best: a sync starts 15
  minutes early, for transactions that end late. A row with no time is read every time from a
  database, and is rejected from an API.
- A rejected row is read again until it can be read, and every later row with it. `sync` says since when.
- Another mapping in the file reads everything again. **Another database behind the same setting does
  not:** run `sync <connector> --full` after such a move.
- **What is deleted in the source still counts until everything is read,** at the time of `full`
  or with `--full`. `missing` says what happens to it then.
- If a table that had rows has none, the run fails and nothing changes.

### Syncing on a schedule

The container `scheduler` runs each enabled connector at its `schedule`, and loads what changed. After
that it sends the alert and writes the briefing, if it is time.

```bash
docker compose logs -f scheduler
docker compose exec scheduler mela-company-desk schedule --list   # the next runs
docker compose restart scheduler                                  # after a change in config/
docker compose stop scheduler                                     # to sync by hand only
```

What is due follows from the runs in `audit.sync_runs`, so a missed run is made up for once after a
restart. A failed one is tried again after 15, 30 and 60 minutes, and so is a load
into the master records that failed after a sync that worked. A database with the data of
`db seed` is left alone, and it says so in its log.

### Checks and the alert

Two tools look for what a person should check, `invoice_checks` and `company_checks`: an invoice that
came twice, more billed than the order, an order that is missing, a bank account that two companies
share, a company that one system has twice. They are leads and no proof, and change nothing.

The desktop app asks `GET /alerts` at its start and every hour, and shows a notification of the
operating system for the duplicates, the shared accounts and the documents due for review that are new on
that computer. Who is told what follows from the roles of the key. `desktop` in `notify.yaml` chooses the
kinds, and an empty list switches it off. No model is involved, here or below.

A company that wants it in a chat adds `webhooks` to `notify.yaml`. The `alert` of `schedules.yaml` then
sends each finding once and again after `remind_days`. It needs the address of an incoming webhook of Slack, Mattermost or Google Chat in `.env`, and `roles`:
the message has only what somebody with those roles may see.

```bash
docker compose exec app mela-company-desk alert --dry-run       # what it would send
docker compose exec app mela-company-desk alert                 # send it now
docker compose exec app mela-company-desk alert list            # what the checks find, by reference
docker compose exec app mela-company-desk alert checked iban:5-9 --by NAME    # it is fine
docker compose exec app mela-company-desk alert reopen iban:5-9
```

What was sent is in `audit.notices`, by ids and without names. A webhook that is down gets its message
at the next try, and does not hold up the others. What people checked is only in `reports.decisions`,
so a backup has to include the database.

### The briefing

At the time of `briefing` in `schedules.yaml`, fixed calls of the tools give the figures, and rules in
code (`briefing/actions.py`) rank what to do: a possible duplicate or a shared bank account is critical,
more than 90 days overdue or billed above the order is high, more than 30 days overdue is medium. The text is
written by code too. What a company does not have, such as payments, is left out. If a tool fails, there
is no briefing, and it is tried again.

With `provider`, that model of `llm.yaml` writes the summary, in one call and without tools. Each paragraph
is checked against the figures of its own part, and for its language. The model may correct it once. After
that the fixed text is used, and the briefing says so.

```bash
docker compose exec app mela-company-desk briefing --dry-run --no-model   # only shows it
docker compose exec app mela-company-desk briefing                        # write and store it now
```

It is in the app, at `GET /briefing`, and in the chats whose webhook lists the event `briefing`. Whoever may
not use one of its tools gets the same answer as if there were none: a new tool in it narrows who may read
it. They are kept in `reports.briefings`, one row for each language.

### One company, one invoice

Every `sync` ends by loading `core` from all of `staging`, by the rules in
`identity.yaml`, and `audit.load_runs` keeps the result. Matches that are not
certain wait for a person:

```bash
docker compose exec app mela-company-desk identity review
docker compose exec app mela-company-desk identity accept 1 2     # they are the same
docker compose exec app mela-company-desk identity reject 3       # they are not
docker compose exec app mela-company-desk identity separate erp:V012 sdi:IT00000120007
```

The demo files hold two on purpose: a supplier whose VAT number the ERP lacks,
and an invoice that the ERP has under the day it was registered.

`core` is worked out again on every load, except for what people decided. That is
only in `core.match_decisions`, so a backup has to include the database and not
just the sources.

A folder outside the config folder has to be mounted into the container,
read-only. Put it in a `docker-compose.override.yml`:

```yaml
services:
  app:
    volumes: &sources
      - /path/on/the/host/sdi:/mnt/sdi:ro
  scheduler:
    volumes: *sources
```

### Documents

`documents` in `roles.yaml` names one folder, and which roles may read each folder in it. The
container `indexer` reads them at the times of `documents_scan`, and never writes there:

```bash
docker compose logs -f indexer
docker compose exec indexer mela-company-desk docs scan      # now
docker compose restart indexer                               # after a change in config/
docker compose exec app mela-company-desk desk search_documents '{"query": "payment terms"}'
docker compose exec app mela-company-desk call search_documents '{"query": "ferie"}' --as staff
```

A share is mounted on the host first, read-only, and then into the `indexer` alone, in a
`docker-compose.override.yml` as above. The other containers only read the index.

- **What is read:** PDF, DOCX, XLSX, PPTX, CSV, TXT, MD, HTML, EML and MSG, also signed (`.p7m`);
  DOC, XLS, PPT, ODT, ODS, ODP and RTF through LibreOffice; scans and pictures through Tesseract.
  Of anything else only its name can be found. The last two are only in the image of the
  indexer, so a scan from the virtualenv leaves such files for it.
- **What is not:** links, hidden files, files with a password, and what is inside an archive or attached to an
  e-mail.
- **A folder that is missing or empty deletes nothing.** The scan says so, and the index stays.
- **The folder decides who reads a file,** and not the permissions it has on the share. The roles are
  looked up at every search, so a change holds once `api` is restarted.
- **`embeddings` in `llm.yaml`** names the model for searching by meaning. Another model there embeds
  everything again, at the next scan. If its server is down, or none is set, words are searched.
  With a hosted one, the text of every document is sent there.
- Every scan is in `audit.scan_runs`. The words of a search are not in the audit, which has their
  length and the ids of the documents that were shown.

**Reference documents** are what holds in the company: procedures, policies, templates. `knowledge.yaml`
says which folders have them, and of which types. A spreadsheet at the root of such a
folder, `_register.xlsx`, describes each one: title, type, owner, version, review date, what it replaces,
and the tools or buttons it is `used with`. People keep it, and it is only ever read. To start one from
the files that are there, or to add the new ones to it:

```bash
docker compose exec -T indexer mela-company-desk docs register knowledge --out - > _register.xlsx
docker compose exec app mela-company-desk desk knowledge_review   # what is missing or overdue
```

Passages of these documents go to the model with every question that they fit. `in_advance` sets how
many, and `min_similarity` how well they have to fit. That number depends on the embedding model.

Demo companies all have "Demo" in their name and demo people are numbered, so
that none can be taken for a real one. Keep it that way in new test data too.

### Asking a question

`ask` lets the model of `llm.yaml` choose the tools and write the answer:

```bash
docker compose exec app mela-company-desk ask "Who is our top supplier over the last 3 months?"
docker compose exec app mela-company-desk ask "Quali clienti ci devono soldi?" --thinking off
docker compose exec app mela-company-desk ask "..." --provider claude --json
```

Below the answer are the tools it used, with their periods, and the result of the
check. The check compares figures and dates, not what they are said to mean. A
right figure given to the wrong company passes, so read the two together.

`config check` says whether each model can be reached. A model with a small
context window fails on long results. The demo questions take about 5,000 tokens
at each step, and a real company has longer lists.

With a hosted provider, the question and the results of the tools leave the
company. `audit.questions` keeps who asked, the model, the time and the numbers of
the check, but not the question or the answer.

### Measuring a model

`eval` puts the questions of `eval/cases.json` to a model, on a database with the
demo company, and says what passed and why the rest did not:

```bash
docker compose exec app mela-company-desk eval --thinking off
docker compose exec app mela-company-desk eval --model another-model --repeat 3
docker compose exec app mela-company-desk eval --only calc-average-it --only overdue-en
```

A case with `previous` follows on an earlier exchange.

The same question can pass once and fail the next time, so compare models with
`--repeat`. No model grades another: every check is code. The report is a JSON file
in `eval/reports/`, inside the container unless you run it from the virtualenv. A
company can keep questions of its own in another file and name it with `--cases`.

### Asking without a model

`call` runs one tool and prints its JSON, exactly as a model would get it:

```bash
docker compose exec app mela-company-desk call --list
docker compose exec app mela-company-desk call find_company '{"query": "acciai"}'
docker compose exec app mela-company-desk call top_suppliers '{"months_back": 3}'
docker compose exec app mela-company-desk call --list --as staff   # what a role may use
```

Every call is in `audit.tool_calls`.

`db migrate` compiles each metric of `metrics.yaml` into a view, `core.v_<name>`,
with one row per invoice or order that counts. Run it again after changing that
file: until then the tools that read the metric refuse. It also tries the SQL of
the tools in `tools/` against the views, and names those that will not work.

A declared tool may read the `core.v_...` views and nothing else. Besides what the
metric lists, a view of invoices has `id`, `currency`, `doc_type`, `number` and
`unconfirmed`, which is true if the invoice may be counted twice. Always select or
group by `currency`: the views hold every currency.

### Buttons

A button is a query that a person runs without a model. `desk.yaml` says which there
are, by department, and what is shown about one company:

```bash
docker compose exec app mela-company-desk desk                      # the buttons
docker compose exec app mela-company-desk desk unpaid_customer_invoices
docker compose exec app mela-company-desk desk supplier_invoices_to_pay '{"days": 60}'
docker compose exec app mela-company-desk desk all_customers --sort city --page 2
docker compose exec app mela-company-desk desk --as staff --lang it  # what a role sees
```

A department has a `title`, and can have a `short` name in each language, of up to 12
characters, for the narrow places of the desktop app, and an `icon`: `bank`, `box`, `cart`,
`chart`, `file`, `invoice`, `people`, `sales`, `tools` or `truck`.

`home` puts figures above the buttons on the start page of the desktop app:

```yaml
home:
  figures: [unpaid_customer_invoices, supplier_invoices_to_pay]   # at most 6
  lead: supplier_spend
  lead_list: spend_by_supplier
```

- A figure is the total of a button of `sections`, with the arguments it starts with, so
  it equals the list that it opens. Its tool needs `totals`: the first one is the amount
  shown. If the list has `days_overdue`, the figure also says how much of it is late.
- `lead` is the large panel, with the last three months against the three before, the
  last six months and the top suppliers. `supplier_spend` is the only one so far.
- `lead_list` is the button that its amount opens.

All of it is optional. Whoever may not use a tool does not see its figure.

`page` is what the page of a department shows in the desktop app, besides its actions:

```yaml
sections:
  - title: { en: Purchasing, it: Acquisti }
    page:
      - { show: spend_by_supplier, as: figure, title: { en: "Spend, 12 months", it: "Spesa, 12 mesi" } }
      - { show: spend_by_whole_month, as: chart }
      - { show: top_suppliers, as: ranking, beside: true }
      - { show: open_purchase_orders }
      - findings
    actions: [ … ]
```

- `show` names a button of any department, which the panel opens. It cannot be one that asks for
  something first.
- `as` is `figure`, the total of a tool with `totals`; `chart`, for `spend_by_whole_month` and
  `revenue_by_whole_month`; `ranking`, companies as bars, for `top_suppliers`, `top_customers` or a
  tool with `totals` that returns `company`, the largest first; or `table`, the default, with the
  first five rows.
- `title` replaces that of the button. `beside: true` puts the panel in the narrow column, where the
  window is wide enough for two.
- `search` is the search in the documents. `findings` is what the checks found, as far as its list
  is a button of this department.

There can be 12. Whoever may not use a tool does not see its panel, and without `page` a department
shows its actions alone.

`examples` are the questions that the assistant suggests before the first one:

```yaml
examples:
  - question: { en: "Which customers owe us money?", it: "Quali clienti ci devono soldi?" }
    icon: invoice                # optional, one of those above
    tool: overdue_receivables    # optional: only for whoever may use it
```

There can be 6, in every language of the company, of up to 150 characters. A click writes
the question in the field and does not send it. `tool` is the only thing that hides one, so
a question should not name what only some people may know.

`--csv FILE` writes the whole list to a new file, inside the container, and refuses one
of more than 50,000 rows. In a language with a decimal comma its columns are separated
by semicolons, as spreadsheets there expect.

Most buttons run a file of `tools/`, with these settings besides those above:

- `title`, in every language of the company, for the button and for each parameter.
- `for: desk` for a button that the model does not see, `assistant` for the opposite,
  and `both`, the default.
- `totals`: the columns to add up. It is done over the whole list, for each currency.
- `columns`: headings, where the usual one does not fit.
- A parameter of the type `company`, which a person picks by name.

If a query of invoices returns `unconfirmed`, the list says when part of it may be
counted twice; `may_be_double` does it for companies. Two views are there for such lists:
`core.v_companies`, with the systems that know each company, and `core.v_orders`.

A folder that exists already gets the ready-made buttons, and no file of its own is
changed, with `config init --business` and the type it was started with. Then run
`db migrate`, for the new views. `config check` names the titles that an older tool still
needs to be a button.

### Over HTTP

The `api` container serves the same buttons, tools and questions to the desktop app and to
other systems. It needs at least one key in `API_KEYS`, and stops at the start without:

```bash
openssl rand -hex 32                      # a key, for API_KEYS in .env
docker compose up -d api
docker compose logs api                   # shows the id of each key, and its roles
```

`api_keys` in `roles.yaml` gives roles to a key by that id; any other key has `default_roles`.
The API reads the config when it starts, so run `docker compose restart api` after a change.

```bash
curl -H "X-API-Key: $KEY" http://localhost:8080/desk
curl -H "X-API-Key: $KEY" http://localhost:8080/desk/supplier_invoices_to_pay \
     -H "Content-Type: application/json" \
     -d '{"arguments": {"days": 60}, "sort": {"column": "due_date"}, "page": 1}'
```

| Request | Gives |
|---|---|
| `GET /health` | whether the server and the database respond; the only one without a key |
| `GET /info`, `GET /me` | the company, and whether there is a model; the id and roles of the key |
| `GET /desk` | the buttons, by department |
| `POST /desk/{button}` | one page of a list: `arguments`, `sort` and `page` are optional |
| `POST /desk/{button}/export` | the whole list as CSV; the same, without `page` |
| `GET /companies/{company_id}` | one company, the systems that know it, and the buttons of its page |
| `GET /documents/{document_id}` | the text of one document, by page; a long one in parts, with `part` or `with_page` |
| `GET /sources` | when each source was last read, and whether that failed |
| `GET /tools`, `POST /tools/{name}/invoke` | the tools; one tool, with its arguments as the body |
| `POST /chat` | the answer to `{"question": "..."}`, if there is a model; `previous` is what it follows on |
| `GET /openapi.json` | all this, for programs |

- Amounts are text, such as `"7938.54"`, so that no program rounds them.
- The language is `?lang=it`, or else the `Accept-Language` header.
- An error is `{"error": {"code", "message", "request_id"}}`. `message` is for people, in their
  language. `detail` is there if the request can be mended, in English. The request id is also in
  the `X-Request-ID` header, the log and the audit.
- An answer of `/chat` has `stop`, which is `answered` if it is one. The documents it names are under
  `sources`. Figures that were not found in
  the data are under `check`, and whoever shows the answer has to show them too.
- `max_concurrent_chats` in `llm.yaml` says how many questions a model works on at once. The next
  one gets a 429.
- **A follow-up question** sends up to three earlier ones in `previous`, as `{"question", "answer"}`. The
  server keeps no conversation. They help to understand the question, and an earlier answer
  vouches for no figure.
- **To see the steps,** send `Accept: application/x-ndjson`. Each line is a JSON object: `{"event":
  "thinking"}`, `tool` with its `title` and `company`, `checking`, `correcting`, `alive` every 10
  seconds without news, and last `answer` or `error`. No text comes before its check. An error
  after the first line has the status 200, since that was already sent.
- Whoever hangs up stops the question before its next step.

```bash
curl -N -H "X-API-Key: $KEY" -H "Accept: application/x-ndjson" -H "Content-Type: application/json" \
     -d '{"question": "Who are our top suppliers this year?"}' http://localhost:8080/chat
```

Whoever may use the tool `find_company` may see the page of any company. The lists on it follow the
roles as everywhere.

It listens on this machine only. For others, put a reverse proxy with TLS in front, or the key and
the figures cross the network readable. With Caddy that is:

```
desk.example.com {
    reverse_proxy localhost:8080
}
```

The container gets the variables that `docker-compose.yml` names and not the rest of `.env`. For
models these are `LOCAL_LLM_KEY`, for a server of your own, and `LLM_API_KEY`, for an external
provider, whichever it is. The model that answers and the one of `embeddings` are chosen apart, so
either can be local or external. To change provider, edit `llm.yaml` and the key in `.env`, then run
`docker compose up -d`, and `docker compose restart api indexer` if only `llm.yaml` changed. A
second external provider at the same time needs a name of its own, added there.

**Without a model:** delete `llm.yaml`, and `provider` in `schedules.yaml`. Everything but `ask`,
`eval` and `/chat` works.

### The desktop app

`desktop/` is a client of the HTTP API, in Tauri 2 with plain JavaScript. `make` lists the commands:

```bash
make desktop-dev      # runs it on this computer; needs Rust
make desktop-test     # clippy and the tests, in Docker
make desktop-linux    # a .deb in desktop/dist, in Docker, for the processor of this computer
make desktop-app      # a package for this computer; needs Rust and tauri-cli
```

It asks for the address of the server, `localhost:8080` here, and one key of `API_KEYS`: the key
itself, not its id. The key goes into the keychain of the computer. After a rebuild macOS may ask
whether the app may read it, since an unsigned app is a new one each time.

- **Rust does the work, and the page draws it.** Requests, texts and the format of figures are in
  `src-tauri/src/`, with their tests. The page never gets the key.
- **Figures stay text.** Only their marks change, and they never become floating-point numbers.
- **The page uses `textContent`, never `innerHTML`,** for all it shows. What the assistant writes is
  Markdown, which Rust turns into a few known elements. HTML in it is dropped, and a link is only
  its text.
- **A conversation with the assistant is in the memory of the app only,** and gone when it closes.
- **The texts are those of `src/mela_company_desk/i18n/`,** built into the app. A new language file
  is in the app at the next build.
- **`http://` works for this computer only.** Any other address needs `https://`, with a certificate
  that the computer trusts.
- **In the background:** closing the window leaves the app in the tray, and it goes on checking. What it has
  shown is in `settings.seen.json`, beside its settings, as ids. Notifications need the packaged app: with
  `make desktop-dev`, macOS shows them as from the Terminal.
- **The icon of the app** comes from `desktop/src-tauri/icons/icon.svg`. The icons in the window are
  the paths in `ui/icons.js`. One that `desk.yaml` may name is also in `config/desk.py`.
- **Colours** have a name at the top of `ui/style.css`, for light and for dark, and are written nowhere
  else. A test reads that file, and works out the contrast of each text on each ground.
- **The window can be 380 pixels wide.** Below 600 it has a bar at the bottom instead of the rail. Look at
  a change in both widths, in light and in dark, and in the language with the longest words.
- **The fonts** in `ui/fonts/` are Inter 4.1 and Sora SemiBold, cut down to the Latin letters, each with
  its licence. The app loads nothing from the network but the answers of its server.

The Desktop workflow on GitHub tests and packages the app for macOS, Windows and Linux, and keeps the
packages for two weeks. It takes minutes that may have to be paid for, so it only runs when somebody
starts it, for one system or for all:

```bash
gh workflow run desktop.yml -f system=windows   # or macos, linux, all
```

The packages are not signed yet, so macOS and Windows warn before the first start. On macOS it is allowed
under System Settings, Privacy & Security.

### Starters

Instead of the demo company, a config folder can start from ready-made files
for a type of business and the systems it uses:

```bash
mkdir -p config
docker compose run --rm --user "$(id -u):$(id -g)" setup init --list
docker compose run --rm --user "$(id -u):$(id -g)" setup init \
    --business manufacturing --system erp-sql --system einvoice-fatturapa
```

The files are copied, never linked: edit them freely. An existing file is
left alone, so a system can be added to a folder later in the same way.

## The one rule that shapes everything

**The model never computes a number.** Every figure comes from fixed,
parameterized SQL inside a tool, over the canonical model; the model chooses
the tools and writes the words, and every figure in its answer is checked.

Several things follow:

- A new question type gets a new, focused tool — in Python or declared in
  `tools/*.yaml` — never a way for the model to write its own SQL.
- A metric is defined once, in `metrics.yaml`, and every tool reads its view.
- Amounts in different currencies are never added, and what may be counted twice
  is said in the result.
- Connectors only read their source systems; tools only read the database.
- A document the caller's roles may not read is never returned, counted or
  hinted at. Its figures are quoted with title and page, never calculated with.
- Every tool call is audited. If that fails, there is no result.
- What is specific to one company belongs in its config folder, never in the
  code. Secrets appear there only as `${ENV_VAR}`.

## Adding things

- **A connector:** a class as in `src/mela_company_desk/connectors/base.py`, with
  a fixture test from file to staging rows. A separate package registers it under
  the `mela_company_desk.connectors` entry point, with the name of its kind. It
  never gets a database connection, and its messages never repeat a value from
  the source.
- **A button that ships:** a DB test of its list and totals against raw SQL.
- **A type of file:** `src/mela_company_desk/documents/extract.py`, with a file made in the test. It is
  opened in a process of its own, with limits on time and memory.
- **A tool or a metric:** a DB test that checks the result against raw SQL,
  and a case in `eval/cases.json`.
- **A config key:** the pydantic model, `config.example/`, and a validation
  test. Then run `mela-company-desk config schema --dir config.example`.
- **A starter:** a folder under `src/mela_company_desk/starters/`, in
  `business/` or `system/`, laid out like a config folder. No code changes.
- **A text:** every file in `src/mela_company_desk/i18n/`. Written by a person,
  not machine-translated.
- **A language:** copy `en.yaml` in that folder to `<code>.yaml` and translate
  it. `common_words` tell which language a question is in, `search` names the PostgreSQL configuration for
  searching documents, and `scales` and
  `months` let the check read "2 million" and "3 May". Nothing else lists the languages. A file that lacks a text is refused.
  Then run `mela-company-desk config schema --dir config.example`. A noun has
  two forms, one and many; a language with more needs a code change first.
- **A change to the prompt or a tool description:** run the eval before and
  after, and put both scores in the pull request.
- **A change to the database:** a new numbered file in
  `src/mela_company_desk/db/migrations/`. An applied file is never edited:
  `db migrate` refuses it. A new field also goes into `db/canonical.py`, which
  the config check reads, and a new right into `db/roles.py`, with a test of
  what the role may do and what it may not.

## Commits

Subjects follow [Conventional Commits](https://www.conventionalcommits.org/):
`type(scope): subject`. The hook in `.githooks/commit-msg` refuses anything
else, and CI runs the same script over every push of `develop` and every pull request. The scopes:

    connectors, identity, metrics, tools, agent, providers, documents,
    briefing, alerts, api, cli, desktop, i18n, config, db, eval, deps, release

## Releases

Work goes to `develop`, where every push runs lint, types and tests, and those of the
desktop app if something they read has changed. Merging it into `master` and
pushing makes the release:

```bash
git switch master && git pull
git merge develop
git push                               # tests nothing again that passed on develop
```

CI works out the version from the commits since the last tag. A `feat` raises the minor
version; a `fix`, `perf` or `revert` the patch; a breaking change the minor version below
1.0.0 and the major one after that. Without any of these there is no release. It then writes
the version files and the CHANGELOG, commits, tags and publishes. What was written by hand
under `[Unreleased]` comes first in the section, followed by the list of commits.

Afterwards bring the release commit back, or the next merge is not what was tested:

```bash
git switch develop && git pull origin master    # push it with the next work
```

`python .github/release.py cut --dry-run` shows the next release and changes nothing. The
packages of the desktop app are made by the Desktop workflow, which somebody has to start.
