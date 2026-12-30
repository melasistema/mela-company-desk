# Mela Company Desk

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.12%2B-blue.svg)](pyproject.toml)

**Ask your company a question. Get an answer whose every figure comes from your own books.**
Mela Company Desk lets people ask, in plain language, how much was spent with a
supplier, who owes money, what the latest invoice said or what a contract
promises — and answers from the company's own CRM, ERP, e-invoices and
documents, with an AI model of its choosing, local or hosted.

> **Status: 0.1.0, the first release.** Still in active development.

![The start page of the desktop app: supplier spend by month, what needs attention, three key figures, and below them a button for each list, by department](docs/desk.png)

![A list in the app: the unpaid customer invoices, with their total, how much of it is how late, and an export](docs/list.png)

---

## What it will do

**Fit the tools you already have.** A company describes its systems once, in
config files: which CRM, which ERP, where the e-invoices arrive, which folders
hold the documents. Connectors read each one — never write to it — into one
model of the company, so the same questions work whatever the software
underneath.

**Always up to date, without anybody doing it.** Each system is read on its own
schedule, such as every 15 minutes, and only for what changed. If a night's run
fails, it is tried again, and the app says so when data is getting old. Once a
week everything is read again, to find what was deleted.

**Most answers are one click away.** Each department gets the lists it needs as
buttons: unpaid invoices, all customers, open orders, customers that only the CRM
knows. They cross the data of every system, need no AI and open in a moment, whole,
with their totals, and go to a spreadsheet when needed. The figures that matter most are
on the start page, and each one opens the list it is the total of. Which buttons and
figures there are, and for whom, is set in config files.

**All about one company, on one page.** What is still to be paid or overdue, the spend or
revenue of 12 months against the 12 before, the open orders, the latest invoices and
whether they are paid, the contacts, and the documents that name it. If one of its
invoices may be there twice, that comes first. Who is both supplier and customer has
both sides, one after the other.

![The page of a supplier: what is to be paid, the spend of 12 months against the 12 before, the latest invoices with their status, the months as bars, the contact and the framework contract](docs/company.png)

**An assistant for the rest.** For a question that no list answers, people ask in their own
words. One answer can join what was spent with a supplier, from the invoices, and what the
contract with them says. It shows what it is looking up, then the text and the result of the
check. Beside the text stand the figures it comes from and the words of the documents, each a click
away from the company or the page. If a list already has the
answer, it is offered first. It suggests questions to start from, which a company writes
itself, and a company can leave the assistant out.

![The assistant: what was spent with a supplier, next to the price in the contract, with the figures and the passage behind it beside the text](docs/assistant.png)

**One window instead of three logins.** A desktop app for macOS, Windows and Linux
shows the figures, the lists and the companies. One search field finds a company, a list or
a document. The window works as narrow as a phone, and always says how old the data is.

**Never make up a number.** The AI model chooses which question to ask the
data and writes the sentence; every figure comes from fixed queries, and every
figure and date in an answer is checked against them. The AI may correct an
answer once; what still does not match is flagged, and the weekly briefing falls
back to its plain template instead. A small local model is held to the same check
as a large hosted one.

**One company, one record.** The same supplier in the CRM, the ERP and the
invoice channel becomes one company, by rules you set, and an invoice that
arrives through two systems counts once. Doubtful matches are proposed to a
person, never merged on their own, and until somebody answers you are told how
much may be counted twice.

**What your company knows, at hand.** Procedures, policies, templates and price
lists come first: people keep a simple spreadsheet that says which version holds,
who looks after it and when it is due for review. Contracts, offers, e-mails and scans are
found too, by what they mean and not just by their words, in any language, and
always with title and page. A procedure can stand next to the list it is about: the
one for payment reminders under the unpaid invoices. The folders are kept in step by
themselves and never written to.

**Documents, with the right people.** Each folder is visible only to the roles
allowed to read it. For everybody else its documents are not there: not in a search,
not in a count, not in an answer of the AI.

**Work on its own.** On Monday morning a briefing is ready: what was spent and with whom, who
owes you money, and what to do first, with the figures on top and the lists behind them one
click away. It is complete without an AI, and whoever may not see all
of its figures does not see it at all. There is also a notification on the
computer for duplicate invoices, bank accounts shared by two companies and curated
documents due for review. The app shows the two invoices side by side, with what is the
same. Each person is told only what they may see, and only once. The
notification has no names and no amounts, and a monthly fee is no duplicate to it. The same
can go to a chat channel every night.

**In your language.** English and Italian from the start, with numbers
written the way each language writes them. Another language is one more file to
translate, not a change to the software.

**Read-only, enforced by the database.** The part that answers questions signs
in with an account that can only read. It could not change a figure even if the
AI, or somebody using it, tried to.

**Everything on record.** Every question the AI asks the data is logged, and an
answer that cannot be logged is not given. A company can also say which role may
use which tool.

## How it is built

- **Connectors, not integrations rewritten per client.** PostgreSQL databases, REST
  and OData APIs, CSV/XLSX exports, e-invoices (FatturaPA/SDI, Peppol UBL, XRechnung;
  ZUGFeRD is planned) and file shares, each declared in YAML and read with read-only
  credentials.
- **One canonical model** in PostgreSQL, with a master record per company and
  one definition per metric.
- **Vertical tools.** Each question type is a focused, typed, audited tool —
  never an AI writing its own SQL.
- **Any model, or none.** The lists work without AI. For questions, Claude through the official SDK, or any OpenAI-compatible
  server: oMLX, llama.cpp, Ollama, vLLM. With a local model it runs fully
  on-premises. With a hosted one, the question, and the figures and passages of
  documents that answer it, are sent to that provider.
- **Documents** in pgvector, searched by meaning and by words, and roles enforced in
  the database query itself. PDF, Office, OpenDocument, e-mail, text and scans are read; of
  any other file, its name. The text is turned into numbers for the search by a
  model that can run on your own server too. Without it, the search by words still works.
- **A desktop app** in Tauri, about 3 MB to download, and an HTTP API and CLI. The app
  keeps no company data, and its key stays in the keychain of the computer.
- **Open to your other systems.** An intranet page or a script gets the same lists
  over HTTP, with a key of its own that says what it may see. The server behind it
  holds no password that could change the data.

Python, PostgreSQL with pgvector, Docker Compose.

## About

Mela Company Desk is built by **Luca Visciola ([Melasistema](https://github.com/melasistema))**.
It is open so that its approach can be read, run and judged: exact answers
over company data, built tool by tool around how a business actually works.

Every company runs on a different mix of systems and asks different
questions. If you would like this — or tools like it — built and fitted to
your company's own systems, get in touch at **info@melasistema.com**.

## Security

Please report vulnerabilities privately: see [`SECURITY.md`](SECURITY.md).

## License

[MIT](LICENSE) © 2026 Luca Visciola (Melasistema)
