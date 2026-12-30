"""The ``mela-company-desk`` command.

Exit codes: 0 when all is well, 1 when the config is invalid, or a source
or the database cannot be used, 2 for wrong usage.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from .. import __version__, alerts, briefing, evaluation, i18n
from ..agent.loop import Answer, ask
from ..alerts import decisions
from ..config import config_dir, inspect
from ..config.errors import suggestion
from ..config.init import GROUPS, StarterError, available, init
from ..config.loader import Config
from ..config.schema import SCHEMA_DIR, write_schemas
from ..connectors.base import Setting, SourceError
from ..connectors.registry import connector
from ..connectors.sync import Result, describe, sync
from ..db.migrate import migrate
from ..db.settings import ROLES, Database, DatabaseError, database
from ..demo import files
from ..demo.documents import build as build_documents
from ..demo.load import remove, seed
from ..i18n import negotiate, t
from ..identity import review
from ..identity.load import Loaded, Total, check, load
from ..jobs import Busy
from ..metrics.views import definitions
from ..providers import Provider, ProviderError, provider
from ..scheduler import ROLES as SCHEDULER_ROLES
from ..scheduler import Scheduler
from ..tools import declared
from ..tools.desk import Desk, Order
from ..tools.registry import Caller, Registry, Tool
from . import documents as docs


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    code: int = args.run(args)
    return code


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mela-company-desk",
        description="Answers a company's business questions over its own data and documents.",
    )
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(metavar="COMMAND", required=True)

    config = commands.add_parser("config", help="the company's config folder")
    actions = config.add_subparsers(metavar="ACTION", required=True)

    folder = argparse.ArgumentParser(add_help=False)
    folder.add_argument(
        "--dir", metavar="D", help="the config folder (default: $MELA_CONFIG_DIR, or config/)")

    check = actions.add_parser("check", parents=[folder], help="validate every file")
    check.add_argument(
        "--offline", action="store_true",
        help="do not reach the sources, and only warn about unset environment variables")
    check.set_defaults(run=_check)

    schema = actions.add_parser(
        "schema", parents=[folder], help="write the JSON Schema of each file, for editors")
    schema.add_argument("--out", metavar="D", help=f"where to (default: {SCHEMA_DIR}/ in --dir)")
    schema.set_defaults(run=_schema)

    start = actions.add_parser(
        "init", parents=[folder], help="start a config folder, or add a system to one")
    start.add_argument("--business", metavar="B", help="the type of business")
    start.add_argument("--system", metavar="S", action="append", default=[],
                       help="a system to connect; repeat for several")
    start.add_argument("--list", action="store_true", help="show the starters and exit")
    start.set_defaults(run=_init)

    sample = actions.add_parser(
        "demo-files", parents=[folder],
        help="write a fictional company's exports and e-invoices into data/, to try sync with")
    sample.add_argument("--as-of", metavar="YYYY-MM-DD", type=_day,
                        help="the day their dates lead up to (default: today)")
    sample.set_defaults(run=_demo_files)

    db = commands.add_parser("db", help="the database")
    db_actions = db.add_subparsers(metavar="ACTION", required=True)
    update = db_actions.add_parser(
        "migrate", parents=[folder],
        help="create the database's tables, roles and metric views, or bring them up to date")
    update.set_defaults(run=_migrate)

    demo = db_actions.add_parser(
        "seed", help="load a fictional company, to develop and try the software with")
    instead = demo.add_mutually_exclusive_group()
    instead.add_argument("--replace", action="store_true",
                         help="load it again, with its dates moved to today")
    instead.add_argument("--remove", action="store_true", help="take it out again")
    demo.add_argument("--as-of", metavar="YYYY-MM-DD", type=_day,
                      help="the day its dates lead up to (default: today)")
    demo.set_defaults(run=_seed)

    run = commands.add_parser(
        "sync", parents=[folder],
        help="read the source systems, and load what they hold as one company's data")
    which = run.add_mutually_exclusive_group(required=True)
    which.add_argument("connector", nargs="?", help="the name of one connector")
    which.add_argument("--all", action="store_true", help="every enabled connector")
    run.add_argument("--full", action="store_true",
                     help="read everything again, and note which records are gone")
    run.add_argument("--renew-demo", action="store_true",
                     help="take out the demo e-invoices that `config demo-files` has replaced")
    run.set_defaults(run=_sync)

    plan = commands.add_parser(
        "schedule", parents=[folder],
        help="keep running: sync each connector, send the alert and write the briefing, "
             "when it is time")
    plan.add_argument("--list", action="store_true", help="show the next runs and exit")
    plan.set_defaults(run=_schedule)

    identity = commands.add_parser(
        "identity", help="records that may be the same company or invoice")
    steps = identity.add_subparsers(metavar="ACTION", required=True)
    steps.add_parser("review", help="list the matches that wait for a person"
                     ).set_defaults(run=_review)

    decision = argparse.ArgumentParser(add_help=False, parents=[folder])
    decision.add_argument("--by", metavar="NAME", help="who decided, for the record")
    for action, same, text in (("accept", True, "they are the same"),
                               ("reject", False, "they are not, and are not suggested again")):
        step = steps.add_parser(action, parents=[decision], help=text)
        step.add_argument("numbers", metavar="N", type=int, nargs="+",
                          help="a number that `identity review` shows")
        step.set_defaults(run=_answer, same=same)
    for action, same, text in (("link", True, "any two records are the same"),
                               ("separate", False, "any two records are not the same")):
        step = steps.add_parser(action, parents=[decision], help=text)
        for name in ("a", "b"):
            step.add_argument(name, metavar=name.upper(), help="a record, such as erp:V001")
        step.set_defaults(run=_settle, same=same)

    alert = commands.add_parser(
        "alert", parents=[folder],
        help="send what the checks found to the webhooks of notify.yaml, now")
    alert.add_argument("--dry-run", action="store_true",
                       help="only show what it would send")
    alert.set_defaults(run=_alert)
    choices = alert.add_subparsers(metavar="ACTION")
    choices.add_parser("list", parents=[folder], help="show what the checks find now"
                       ).set_defaults(run=_alert_list)
    for action, fine, text in (("checked", True, "somebody looked at it, and it is fine"),
                               ("reopen", False, "report it again")):
        step = choices.add_parser(action, parents=[folder], help=text)
        step.add_argument("findings", metavar="REFERENCE", nargs="+",
                          help="as `alert list` shows it, such as invoices:12-34")
        step.add_argument("--by", metavar="NAME", help="who decided, for the record")
        step.set_defaults(run=_alert_decide, fine=fine)

    letter = commands.add_parser(
        "briefing", parents=[folder],
        help="write the briefing now, for the app and the webhooks that want it")
    letter.add_argument("--dry-run", action="store_true",
                        help="only show it: it is neither stored nor sent")
    letter.add_argument("--no-model", action="store_true",
                        help="the fixed text, whatever schedules.yaml says")
    letter.add_argument("--lang", metavar="L", help="only in this language")
    letter.set_defaults(run=_briefing)

    model = argparse.ArgumentParser(add_help=False, parents=[folder])
    model.add_argument("--provider", metavar="P", help="one of llm.yaml (default: its `default`)")
    model.add_argument("--model", metavar="M", help="another model of that provider")
    model.add_argument("--thinking", choices=["default", "off", "on", "auto"],
                       help="whether a local model may think before it answers")
    model.add_argument("--as", dest="roles", metavar="ROLE", action="append",
                       help="ask with a role of roles.yaml; repeat for several "
                            "(default: every tool is allowed)")
    model.add_argument("--lang", metavar="L",
                       help="the language to answer in, where the question does not show it")

    question = commands.add_parser(
        "ask", parents=[model], help="answer a question in plain language, from the data")
    question.add_argument("question", help='such as "Who is our top supplier this year?"')
    question.add_argument("--json", action="store_true",
                          help="print everything, the results of the tools included")
    question.set_defaults(run=_ask)

    test = commands.add_parser(
        "eval", parents=[model],
        help="put a set of questions to a model and check its answers, to choose one by")
    test.add_argument("--cases", metavar="FILE", default="eval/cases.json",
                      help="the questions (default: %(default)s, about the demo company)")
    test.add_argument("--only", metavar="ID", action="append", help="one of them; repeatable")
    test.add_argument("--repeat", metavar="N", type=_times, default=1, help="ask each N times")
    test.add_argument("--out", metavar="D", default="eval/reports",
                      help="where the report goes (default: %(default)s/)")
    test.set_defaults(run=_eval)

    call = commands.add_parser(
        "call", parents=[folder], help="run one tool, as the AI model would, and print its result")
    call.add_argument("tool", nargs="?", help="its name")
    call.add_argument("arguments", nargs="?", default="{}", metavar="JSON",
                      help='what to ask it, such as \'{"query": "Acciai"}\'')
    call.add_argument("--list", action="store_true", help="show the tools and what each takes")
    call.add_argument("--as", dest="roles", metavar="ROLE", action="append",
                      help="try it with a role of roles.yaml; repeat for several "
                           "(default: every tool is allowed)")
    call.add_argument("--lang", metavar="L", help="the language of the notes in the result")
    call.set_defaults(run=_call)

    desk = commands.add_parser(
        "desk", parents=[folder],
        help="the buttons of desk.yaml: list them, or show the list behind one")
    desk.add_argument("button", nargs="?", help="its name; without one, the buttons are listed")
    desk.add_argument("arguments", nargs="?", default="{}", metavar="JSON",
                      help="what it asks for, such as '{\"days\": 60}'")
    desk.add_argument("--sort", metavar="COLUMN", help="sort by this column, by its name in --json")
    desk.add_argument("--desc", action="store_true", help="the highest first")
    output = desk.add_mutually_exclusive_group()
    output.add_argument("--page", metavar="N", type=_times, default=1, help="100 rows each")
    output.add_argument("--csv", metavar="FILE", help="write the whole list to a new file")
    desk.add_argument("--json", action="store_true", help="print it as the app gets it")
    desk.add_argument("--as", dest="roles", metavar="ROLE", action="append",
                      help="try it with a role of roles.yaml; repeat for several "
                           "(default: every button is allowed)")
    desk.add_argument("--lang", metavar="L", help="the language of titles, headings and notes")
    desk.set_defaults(run=_desk)

    docs.add(commands, folder)

    server = commands.add_parser(
        "serve", parents=[folder],
        help="answer over HTTP, for the desktop app and other systems; needs API_KEYS")
    server.add_argument("--host", metavar="H", default="127.0.0.1",
                        help="the address to listen on (default: %(default)s, this machine only)")
    server.add_argument("--port", metavar="P", type=int, default=8080,
                        help="default: %(default)s")
    server.set_defaults(run=_serve)
    return parser


def _day(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f'"{text}" is not a date like 2026-01-31') from None


def _times(text: str) -> int:
    if not text.isdecimal() or int(text) < 1:
        raise argparse.ArgumentTypeError(f'"{text}" is not a number of times')
    return int(text)


def _error(message: str) -> None:
    print(f"error: {message}", file=sys.stderr)


def _check(args: argparse.Namespace) -> int:
    folder = config_dir(args.dir)
    config, problems = inspect(folder, offline=args.offline)
    for problem in problems:
        print(f"{problem.level}: {problem}", file=sys.stderr)

    errors = sum(p.level == "error" for p in problems)
    if errors:
        print(f"{folder}: {errors} error{'s' if errors > 1 else ''}", file=sys.stderr)
        return 1

    enabled = [name for name, c in config.connectors.items() if c.enabled]
    print(f"{folder}: valid ({len(enabled)} of {len(config.connectors)} connectors enabled, "
          f"{len(config.tools)} declared tools)")
    if args.offline:
        return 0
    _check_models(config)
    docs.check(config)
    return _check_sources(config, enabled)


def _check_models(config: Config) -> None:
    """Only warnings: a model server may be off, and everything but `ask` works without."""
    if config.llm is None:
        print("llm.yaml is not there: everything but `ask` works without a model")
        return
    for name, settings in config.llm.providers.items():
        try:
            problem = provider(config.llm, name).missing()
        except ProviderError as e:
            problem = str(e)
        if problem:
            print(f"warning: llm.yaml: providers.{name}: {problem}", file=sys.stderr)
        else:
            print(f"llm.yaml: providers.{name}: {settings.model} is there")


def _check_sources(config: Config, names: Sequence[str]) -> int:
    assert config.company is not None
    code = 0
    for name in names:
        try:
            source = connector(config.connectors[name], Setting(config.company, config.dir))
            found = source.discover().found
        except SourceError as e:
            _error(f"connectors/{name}.yaml: {e}")
            code = 1
        else:
            print(f"connectors/{name}.yaml: {'; '.join(found)}")
    return code


def _schema(args: argparse.Namespace) -> int:
    folder = Path(args.out) if args.out else config_dir(args.dir) / SCHEMA_DIR
    try:
        for path in write_schemas(folder):
            print(path)
    except OSError as e:
        _error(f"cannot write to {folder} ({e.strerror}); choose another folder with --out")
        return 1
    return 0


def _init(args: argparse.Namespace) -> int:
    if args.list:
        for group in GROUPS:
            print(f"{group}: {', '.join(available(group))}")
        return 0
    folder = config_dir(args.dir)
    if not args.business and not args.system:
        _error("choose --business, --system or both; --list shows them")
        return 2
    if not args.business and not (folder / "company.yaml").is_file():
        _error(f"{folder} has no company.yaml yet; start it with --business")
        return 2
    try:
        result = init(folder, args.business, args.system)
    except StarterError as e:
        _error(str(e))
        return 2
    except OSError as e:
        _error(f"cannot write to {folder} ({e.strerror})")
        return 1
    for name in result.created:
        print(f"created  {folder / name}")
    for name in result.kept:
        print(f"kept     {folder / name} (already there)")
    print("Edit the files for your company, then run: mela-company-desk config check")
    return 0


def _demo_files(args: argparse.Namespace) -> int:
    folder = config_dir(args.dir)
    if not (folder / "company.yaml").is_file():
        _error(f"{folder} is not a config folder: it has no company.yaml")
        return 2
    as_of = args.as_of or date.today()
    config, _ = inspect(folder, offline=True)
    said = config.roles.documents if config.roles else None
    # Only where roles.yaml looks for them, and never on a share.
    wanted = said and config.resolve(said.path).resolve() == (folder / "data/documents").resolve()
    try:
        written = files.write(
            folder / "data", as_of, build_documents(as_of, config.knowledge) if wanted else None)
    except files.NotOurs as e:
        _error(str(e))
        return 1
    except OSError as e:
        _error(f"cannot write to {folder / 'data'} ({e.strerror})")
        return 1
    print(f"{folder / 'data'}: {written.files} demo files, up to {as_of}")
    if written.replaced:
        print("They replace e-invoices with other dates and numbers. If those were synced, take "
              "them out,\nor they count twice: mela-company-desk sync --all --renew-demo")
    return 0


def _migrate(args: argparse.Namespace) -> int:
    # The views need metrics.yaml. A mistake in another file is no reason to stop here.
    config, problems = inspect(config_dir(args.dir), offline=True)
    errors = [p for p in problems if p.level == "error"
              and (p.file == "metrics.yaml" or config.metrics is None)]
    for problem in errors:
        print(f"error: {problem}", file=sys.stderr)
    if errors or config.metrics is None:
        return 1
    broken = {p.file for p in problems if p.level == "error"}
    tools = [t for name, t in config.tools.items() if f"tools/{name}.yaml" not in broken]
    try:
        db = database()
        result = migrate(db, views=definitions(config.metrics))
        unusable = declared.unusable(db, tools)
    except DatabaseError as e:
        _error(str(e))
        return 1
    for name in result.applied:
        print(f"applied  {name}")
    for name in result.views:
        print(f"view     core.{name}")
    for name, why in unusable.items():
        print(f"warning: tools/{name}.yaml: this tool will not work: {why}", file=sys.stderr)
    for role in result.without_password:
        print(f"warning: {ROLES[role]} is not set; no password was set for {role}",
              file=sys.stderr)
    print(f"{db}: up to date")
    return 0


def _seed(args: argparse.Namespace) -> int:
    if args.remove and args.as_of:
        _error("--as-of says what to load; leave it out with --remove")
        return 2
    try:
        db = database()
        if args.remove:
            found = remove(db)
            print(f"{db}: the demo data was removed" if found else f"{db}: no demo data here")
            return 0
        as_of = args.as_of or date.today()
        rows = seed(db, as_of, args.replace)
    except DatabaseError as e:
        _error(str(e))
        return 1
    for entity, count in rows.items():
        print(f"{count:6}  {entity}")
    print(f"{db}: demo data loaded, up to {as_of}")
    return 0


#: Rejected rows shown per connector. The rest are in the database.
_SHOWN = 10


def _sync(args: argparse.Namespace) -> int:
    folder = config_dir(args.dir)
    # Offline: what other files need from the environment, such as an LLM key, is not needed here.
    config, problems = inspect(folder, offline=True)
    names = [name for name, c in config.connectors.items() if c.enabled]
    if not args.all:
        names = [args.connector]
    files = {"company.yaml", *(f"connectors/{name}.yaml" for name in names)}
    errors = [p for p in problems if p.level == "error" or (p.variable and p.file in files)]
    if errors:
        for problem in errors:
            print(f"error: {problem}", file=sys.stderr)
        return 1
    if args.connector and args.connector not in config.connectors:
        _error(f'there is no connector "{args.connector}"'
               f"{suggestion(args.connector, config.connectors)}")
        return 2
    if args.connector and not config.connectors[args.connector].enabled:
        _error(f"connectors/{args.connector}.yaml has `enabled: false`, so it is not run")
        return 1
    if not names:
        _error(f"{folder} has no enabled connector")
        return 1

    assert config.company is not None
    failed = False
    try:
        db = database()
        check(db)
        for name in names:
            result = sync(db, config.connectors[name], Setting(config.company, folder), args.full,
                          args.renew_demo)
            _report(result)
            failed = failed or result.error is not None
        # Also after a failure: what the last good sync left in staging is still there.
        _report_load(load(db, config))
    except DatabaseError as e:
        _error(str(e))
        return 1
    return 1 if failed else 0


def _schedule(args: argparse.Namespace) -> int:
    folder = config_dir(args.dir)
    config, problems = inspect(folder, offline=True)
    files = {"company.yaml", *(f"connectors/{n}.yaml" for n, c in config.connectors.items()
                               if c.enabled)}
    errors = [p for p in problems if p.level == "error" or (p.variable and p.file in files)]
    for problem in errors:
        print(f"error: {problem}", file=sys.stderr)
    if errors:
        return 1

    def report(what: Result | Loaded | alerts.Report | briefing.Report | str) -> None:
        print(f"-- {datetime.now(config.zone):%Y-%m-%d %H:%M}")
        if isinstance(what, Result):
            _report(what)
        elif isinstance(what, Loaded):
            _report_load(what)
        elif isinstance(what, alerts.Report):
            _report_alert(what)
        elif isinstance(what, briefing.Report):
            _report_briefing(what)
        else:
            _error(what)
        sys.stdout.flush()

    try:
        scheduler = Scheduler(database(only=SCHEDULER_ROLES), config, report)
        if args.list:
            now = datetime.now(config.zone)

            def at(when: datetime) -> str:
                return "now" if when <= now else (
                    f"{when.astimezone(config.zone):%a %Y-%m-%d %H:%M}")
            for item in scheduler.upcoming(now):
                print(f"{item.connector}: {at(item.when)}{', everything' if item.full else ''}")
            for job in scheduler.jobs(now):
                print(f"{job.name}: {at(job.when)}")
    except DatabaseError as e:
        _error(str(e))
        return 1
    if not scheduler.connectors:
        print("no enabled connector has a `schedule`, so there is nothing to run")
    if args.list:
        return 0
    # A sync that is stopped halfway takes back what it did, and says so in the audit.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    sys.stdout.flush()
    try:
        scheduler.forever()  # never returns
    except KeyboardInterrupt:
        return 0


def _alert(args: argparse.Namespace) -> int:
    config = _config(args)
    if config is None:
        return 1
    if not (config.notify and config.notify.webhooks):
        _error("notify.yaml has no webhook to send to. The desktop app notifies people "
               "on its own, and `alert list` shows what the checks find")
        return 1
    try:
        report = alerts.run(database(only=SCHEDULER_ROLES), config, send=not args.dry_run)
    except (DatabaseError, Busy) as e:
        _error(str(e))
        return 1
    if args.dry_run:
        for message in report.messages:
            print(f"-- {message.to}\n{message.text or 'nothing new'}")
    _report_alert(report, quiet=args.dry_run)
    return 1 if report.problems else 0


def _report_alert(report: alerts.Report, quiet: bool = False) -> None:
    """Never what the messages say: they are for the people of their channel."""
    if not quiet:
        sent = ", ".join(f"{count} {what}" for what, count in sorted(report.counts.items()))
        print(f"alert: {f'sent: {sent}' if sent else 'nothing was sent'}")
    for message in report.messages:
        for reason in message.left_out:
            print(f"warning: alert: {message.to}: {reason}", file=sys.stderr)
    for problem in report.problems:
        _error(f"alert: {problem}")


def _briefing(args: argparse.Namespace) -> int:
    config = _config(args)
    if config is None:
        return 1
    assert config.company
    if args.lang and args.lang not in config.company.languages:
        _error(f"--lang should be one of: {', '.join(config.company.languages)}")
        return 2
    try:
        report = briefing.run(
            database(only=SCHEDULER_ROLES), config, keep=not args.dry_run,
            use_model=not args.no_model, languages=[args.lang] if args.lang else [],
            # Not on stdout, which has the briefing.
            progress=lambda step: print(f"briefing: {step}", file=sys.stderr, flush=True))
    except (DatabaseError, Busy) as e:
        _error(str(e))
        return 1
    except KeyboardInterrupt:
        _error("briefing: stopped before it was finished, so the app keeps the one before")
        return 130
    print("\n\n————————\n\n".join(map(report.text, report.editions)), end="\n\n")
    _report_briefing(report, stored=not args.dry_run)
    return 1 if report.problems else 0


def _report_briefing(report: briefing.Report, stored: bool = True) -> None:
    """Who wrote it and not what it says, which is not for a log."""
    for one in report.editions:
        by = "the fixed text" if one.model is None else (
            f"{one.model}{', corrected once' if one.corrected else ''}")
        print(f"briefing: {one.language}: {by}")
        if one.why:
            print(f"warning: briefing: {one.language}: the text of the model was not used: "
                  f"{one.why}", file=sys.stderr)
    if stored and report.counts["sent"]:
        print(f"briefing: sent to {_plural(report.counts['sent'], 'webhook', 'webhooks')}")
    for reason in report.left_out:
        print(f"warning: briefing: {reason}", file=sys.stderr)
    for problem in report.problems:
        _error(f"briefing: {problem}")


def _alert_list(args: argparse.Namespace) -> int:
    config = _config(args)
    if config is None:
        return 1
    assert config.company
    language = config.company.languages[0]
    try:
        db = database()
        found, fine = decisions.open_findings(db, config, language), decisions.checked(db)
    except DatabaseError as e:
        _error(str(e))
        return 1
    for row in found:
        about = [str(row[name]) for name in (
            "company", "other_companies", "number", "invoice_date", "other_number", "other_date",
            "purchase_order", "system", "records") if row.get(name)]
        print(f"{row['finding']}  {t(language, 'value.' + row['issue'])}: {', '.join(about)}")
    for one in fine:
        print(f"{one.finding}  checked{f' by {one.by}' if one.by else ''} on "
              f"{one.when.astimezone(config.zone):%Y-%m-%d}")
    print("If one is fine: mela-company-desk alert checked REFERENCE" if found
          else "the checks found nothing")
    return 0


def _alert_decide(args: argparse.Namespace) -> int:
    config = _config(args)
    if config is None:
        return 1
    try:
        db = database()
        known = ([row["finding"] for row in decisions.open_findings(db, config, i18n.REFERENCE)]
                 if args.fine else [one.finding for one in decisions.checked(db)])
        decisions.decide(db, known, args.findings, args.fine, args.by)
    except DatabaseError as e:
        _error(str(e))
        return 1
    return 0


def _report(result: Result) -> None:
    name = result.connector
    if result.error is None:
        for entity, counts in result.counts.items():
            print(f"{name}: {counts.read:6} {entity} read, {counts.changed} changed"
                  + (f", {counts.rejected} rejected" if counts.rejected else "")
                  + (f", {counts.skipped} left out" if counts.skipped else ""))
        for reason, count in result.skipped.items():
            print(f"{name}: left out {count}, {reason}")
        for entity, since in result.held.items():
            print(f"{name}: {entity}: until its rejected rows can be read, each sync starts from "
                  f"{since or 'the beginning'}")
    rejected = [r for r in result.rejected if not r.error.skipped]
    for row in rejected[:_SHOWN]:
        print(f"warning: {name}: {row.entity}: {describe(row)}", file=sys.stderr)
    if len(rejected) > _SHOWN:
        more = f"{len(rejected) - _SHOWN} more rows rejected"
        where = f"; see staging.{name}_rejected" if result.error is None else ""
        print(f"warning: {name}: {more}{where}", file=sys.stderr)
    if result.error is not None:
        _error(f"{name}: {result.error}; nothing of it was changed")


def _report_load(result: Loaded) -> None:
    for entity, count in result.counts.items():
        print(f"core: {count.rows:6} {entity}, {count.changed} changed"
              + (f", {count.removed} removed" if count.removed else ""))
    joined = [f"{number} {entity}" for entity, number in result.joined.items() if number]
    if joined:
        print(f"core: known by more than one record: {', '.join(joined)}")
    if result.orders_not_found:
        print(f"core: {result.orders_not_found} invoices name an order that was not found")
    for source, number in sorted(result.kept.items()):
        print(f"core: kept {number} records that are gone from {source}")
    for source in result.unknown_sources:
        print(f"warning: core: {source} has data here and no file in connectors/; it was kept",
              file=sys.stderr)
    for problem in result.problems[:_SHOWN]:
        print(f"warning: core: {problem}", file=sys.stderr)
    if len(result.problems) > _SHOWN:
        print(f"warning: core: {len(result.problems) - _SHOWN} more like these; "
              "see audit.load_runs", file=sys.stderr)
    if result.not_counted:
        print(f"core: not counted, because no counting source has them: "
              f"{_totals(result.not_counted)}"
              + (f"; {result.not_counted_alike} look like one that has another number or date"
                 if result.not_counted_alike else ""))
    if result.suggestions:
        print(f"core: {_plural(result.suggestions, 'match', 'matches')} to confirm: "
              "mela-company-desk identity review"
              + (f"\ncore: until then these may be counted twice: {_totals(result.doubtful)}"
                 if result.doubtful else ""))


def _plural(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def _totals(totals: Mapping[tuple[str, str], Total]) -> str:
    return "; ".join(f"{_plural(total.invoices, 'invoice', 'invoices')} {direction}, "
                     f"net {total.net:.2f} {currency}"
                     for (direction, currency), total in sorted(totals.items(), reverse=True))


_REASONS = {
    "vat_id": "the same VAT number", "tax_id": "the same tax code", "iban": "the same IBAN",
    "name": "a similar name", "account": "one belongs to the other in the CRM",
    "amounts": "the same amounts, with another number or date",
    "number": "the same number, with another date or other amounts",
}
_BUT = {"_other_tax_id": ", but different tax codes", "_several": ", but others fit as well"}


def _review(args: argparse.Namespace) -> int:
    try:
        waiting = review.pending(database())
    except DatabaseError as e:
        _error(str(e))
        return 1
    if not waiting:
        print("no match is waiting")
        return 0
    for match in waiting:
        reason, but = match.reason, ""
        for ending, text in _BUT.items():
            if reason.endswith(ending):
                reason, but = reason.removesuffix(ending), text
        sure = "" if match.confidence is None else f" (confidence {match.confidence:g})"
        print(f"{match.number:4}  {_REASONS.get(reason, reason)}{but}{sure}")
        for side in (match.a, match.b):
            print(f"      {side.key.source}:{side.key.source_id}  {_describe(side)}")
        if match.doubtful:
            print(f"      counted twice if they are the same: {_totals(match.doubtful)}")
    print("If they are the same: mela-company-desk identity accept N. "
          "If not: mela-company-desk identity reject N")
    return 0


def _describe(side: review.Side) -> str:
    row = side.row
    if side.key.entity == "invoices":
        return (f"{side.company}: {row.get('number')} of {row.get('invoice_date')}, "
                f"gross {row.get('gross')} {row.get('currency') or ''}".rstrip())
    vat_id = f"VAT {row['vat_id']}" if row.get("vat_id") else "no VAT number"
    return ", ".join(str(v) for v in (row.get("name"), row.get("city"), vat_id) if v)


def _answer(args: argparse.Namespace) -> int:
    return _decide(args, lambda db, config: review.answer(
        db, config, args.numbers, args.same, args.by))


def _settle(args: argparse.Namespace) -> int:
    return _decide(args, lambda db, config: review.settle(
        db, config, args.a, args.b, args.same, args.by))


def _config(args: argparse.Namespace) -> Config | None:
    """The config for a command that reaches no source and no model, so an unset variable does
    not matter. None: it is not valid, and what is wrong was printed."""
    config, problems = inspect(config_dir(args.dir), offline=True)
    errors = [p for p in problems if p.level == "error"]
    for problem in errors:
        print(f"error: {problem}", file=sys.stderr)
    return None if errors else config


def _decide(args: argparse.Namespace, action: Callable[[Database, Config], Loaded]) -> int:
    config = _config(args)
    if config is None:
        return 1
    try:
        _report_load(action(database(), config))
    except DatabaseError as e:
        _error(str(e))
        return 1
    return 0


def _caller(args: argparse.Namespace, config: Config, name: str) -> Caller | None:
    """None: --as or --lang is wrong, and it was said."""
    assert config.company and config.roles
    roles = None if args.roles is None else frozenset(args.roles)
    known = config.roles.names()
    for role in sorted(roles or ()):
        if role not in known:
            _error(f'roles.yaml has no role "{role}"{suggestion(role, known)}')
            return None
    if args.lang and args.lang not in config.company.languages:
        _error(f"--lang should be one of: {', '.join(config.company.languages)}")
        return None
    return Caller(name, roles, negotiate(args.lang, config.company.languages))


def _model(args: argparse.Namespace, config: Config) -> Provider | None:
    """None: there is no such provider, and it was said."""
    if config.llm is None:
        raise ProviderError("unset", f"{config.dir} has no llm.yaml, so there is no model to ask; "
                                     "`desk` and `call` need none")
    known = config.llm.providers
    if args.provider and args.provider not in known:
        _error(f'llm.yaml has no provider "{args.provider}"{suggestion(args.provider, known)}')
        return None
    return provider(config.llm, args.provider, args.model, args.thinking)


def _ask(args: argparse.Namespace) -> int:
    if not args.question.strip():
        _error("the question is empty")
        return 2
    config = _config(args)
    if config is None:
        return 1
    caller = _caller(args, config, "cli")
    if caller is None:
        return 2
    try:
        model = _model(args, config)
        if model is None:
            return 2
        db = database()
        answer = ask(args.question, config=config, db=db, registry=Registry(config, db),
                     provider=model, caller=caller,
                     progress=lambda event: _show_progress(caller.language, event))
    except (DatabaseError, ProviderError) as e:
        _error(str(e))
        return 1
    if args.json:
        print(json.dumps(answer.as_dict(), indent=2, ensure_ascii=False))
    elif answer.ok:
        _show_answer(answer)
    else:
        _error(answer.text)
    return 0 if answer.ok else 1


def _show_progress(language: str, event: dict[str, str]) -> None:
    said = ": ".join(filter(None, [event.get("title"), event.get("company")]))
    print(said or t(language, f"progress.{event['event']}"), file=sys.stderr, flush=True)


def _show_answer(answer: Answer) -> None:
    print(answer.text)
    print()
    used = dict.fromkeys(
        f"{call.tool} ({', '.join(call.covers)})" if call.covers else call.tool
        for call in answer.calls if call.ok)
    if used:
        print(t(answer.language, "ask.sources"), "; ".join(used))
    if answer.sources:
        print(t(answer.language, "ask.documents"), "; ".join(
            source["title"] + "".join(
                f", {t(answer.language, 'ask.page', page=page)}" for page in source["pages"])
            for source in answer.sources))
    if unknown := answer.check.unknown:
        print(t(answer.language, "ask.flagged", figures="; ".join(unknown)))
    elif answer.check.checked:
        print(t(answer.language, "ask.checked", count=answer.check.checked))


def _eval(args: argparse.Namespace) -> int:
    config = _config(args)
    if config is None:
        return 1
    try:
        cases = evaluation.read(Path(args.cases), args.only)
    except evaluation.CasesError as e:
        _error(str(e))
        return 2
    caller = _caller(args, config, "eval")
    if caller is None:
        return 2
    try:
        model = _model(args, config)
        if model is None:
            return 2
        db = database()
        registry = Registry(config, db)

        def answer(case: evaluation.Case) -> Answer:
            # Each is a question of its own in the audit.
            asker = Caller(caller.name, frozenset(case.roles) if case.roles else caller.roles,
                           caller.language)
            return ask(case.question, config=config, db=db, registry=registry, provider=model,
                       caller=asker, previous=[one.exchange for one in case.previous])

        runs = []
        for case in cases * args.repeat:
            runs.append(evaluation.run(case, answer))
            print(evaluation.line(runs[-1]), flush=True)
    except (DatabaseError, ProviderError) as e:
        _error(str(e))
        return 1
    print(f"\n{model.name}, {model.model}\n{evaluation.summary(runs)}")
    try:
        path = evaluation.save(Path(args.out), runs, {
            "provider": model.name, "model": model.model, "thinking": args.thinking})
    except OSError as e:
        print(f"warning: the report was not saved to {args.out} ({e.strerror}); "
              "choose another folder with --out", file=sys.stderr)
    else:
        print(path)
    return 0 if all(run.passed for run in runs) else 1


def _call(args: argparse.Namespace) -> int:
    if args.list == bool(args.tool):
        _error("name one tool, or use --list")
        return 2
    config = _config(args)
    if config is None:
        return 1
    caller = _caller(args, config, "cli")
    if caller is None:
        return 2
    try:
        registry = Registry(config, database())
        if args.list:
            for tool in registry.tools(caller.roles):
                _show(tool)
            return 0
        outcome = registry.call(caller, args.tool, args.arguments)
    except DatabaseError as e:
        _error(str(e))
        return 1
    result = json.loads(outcome.content)
    if not outcome.ok:
        _error(result["error"])
        # Whoever is at the command line may read what the audit has.
        if outcome.reason and outcome.reason != result["error"]:
            print(f"       {outcome.reason}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


def _desk(args: argparse.Namespace) -> int:
    if args.desc and not args.sort:
        _error("--desc goes with --sort")
        return 2
    if args.csv and args.json:
        _error("choose --csv or --json")
        return 2
    try:
        arguments = json.loads(args.arguments)
    except ValueError:
        arguments = None
    if not isinstance(arguments, dict):
        _error("the arguments should be a JSON object, such as '{\"days\": 60}'")
        return 2
    config = _config(args)
    if config is None:
        return 1
    if config.desk is None:
        _error(f"{config.dir} has no desk.yaml, which says what buttons there are")
        return 1
    caller = _caller(args, config, "cli")
    if caller is None:
        return 2
    order = Order(args.sort, args.desc) if args.sort else None
    try:
        desk = Desk(config, Registry(config, database()))
        if not args.button:
            layout = desk.layout(caller)
            if args.json:
                print(json.dumps(layout, indent=2, ensure_ascii=False, default=str))
            else:
                _show_buttons(layout, caller.language)
            return 0
        if args.csv:
            # Before the query: a file that cannot be written should not cost one.
            if Path(args.csv).exists():
                _error(f"{args.csv} is already there; choose another name")
                return 1
            outcome = desk.export(caller, args.button, arguments, order)
        else:
            outcome = desk.run(caller, args.button, arguments, args.page, order)
    except DatabaseError as e:
        _error(str(e))
        return 1
    if not outcome.ok:
        error = json.loads(outcome.content)["error"]
        _error(error)
        if outcome.reason and outcome.reason != error:
            print(f"       {outcome.reason}", file=sys.stderr)
        return 1
    if args.csv:
        try:
            with open(args.csv, "x", encoding="utf-8", newline="") as file:
                file.write(outcome.content)
        except OSError as e:
            _error(f"cannot write {args.csv} ({e.strerror})")
            return 1
        print(args.csv)
    elif args.json:
        print(json.dumps(json.loads(outcome.content), indent=2, ensure_ascii=False))
    else:
        _show_list(json.loads(outcome.content), caller.language)
    return 0


def _serve(args: argparse.Namespace) -> int:
    # Imported here: no other command needs a web server.
    from .. import api
    from ..api.auth import KeyProblem, read_keys

    config, problems = inspect(config_dir(args.dir), offline=True)
    # What a source needs from the environment is not needed here, and the model can come later.
    for problem in problems:
        if problem.level == "error" or (problem.variable and problem.file == "llm.yaml"):
            print(f"{problem.level}: {problem}", file=sys.stderr)
    if any(p.level == "error" for p in problems):
        return 1
    assert config.roles
    try:
        keys = read_keys(os.environ.get("API_KEYS"), config.roles)
        db = database(only=api.ROLES)
    except (KeyProblem, DatabaseError) as e:
        _error(str(e))
        return 1
    if unset := [ROLES[r] for r in ("tool_reader", "audit_writer") if r not in db.passwords]:
        _error(f"{' and '.join(unset)} should be set; nothing can be answered without")
        return 1
    for key in keys.values():
        print(f"key {key.id}: {', '.join(sorted(key.roles)) or 'no roles'}")
    for id in sorted(config.roles.api_keys.keys() - {key.id for key in keys.values()}):
        print(f"warning: roles.yaml: api_keys.{id}: no key of API_KEYS has this id",
              file=sys.stderr)
    sys.stdout.flush()
    api.serve(api.create(config, db, keys), args.host, args.port)
    return 0


def _show_buttons(layout: Mapping[str, Any], language: str) -> None:
    groups = [(section["title"], section["buttons"]) for section in layout["sections"]]
    if layout["company_page"]:
        groups.append((t(language, "desk.company_page"), layout["company_page"]))
    for title, buttons in groups:
        print(title)
        for button in buttons:
            asks = ", ".join(
                param["name"] + ("" if param["required"] else "?") for param in button["params"])
            print(f"  {button['name']}  {button['title']}" + (f"  ({asks})" if asks else ""))


#: Characters of one cell in the terminal. --csv and --json have them all.
_WIDEST = 40


def _show_list(found: Mapping[str, Any], language: str) -> None:
    columns = found["columns"]

    def cell(value: Any, kind: str) -> str:
        if value is None:
            return ""
        if kind == "boolean":
            return t(language, "common.yes" if value else "common.no")
        if kind == "number":
            return i18n.number(Decimal(str(value)), language)
        text = ", ".join(map(str, value)) if isinstance(value, list) else str(value)
        # A name from a source must not break the lines, or steer the terminal.
        text = "".join(c if c.isprintable() else " " for c in text)
        return text if len(text) <= _WIDEST else text[:_WIDEST - 1] + "…"

    print(found["title"])
    rows = [[column["title"] for column in columns]]
    rows += [[cell(row[c["name"]], c["type"]) for c in columns] for row in found["rows"]]
    widths = [max(map(len, column)) for column in zip(*rows, strict=True)]
    right = [column["type"] in ("number", "integer", "company", "document") for column in columns]
    if found["rows"]:
        for row in rows:
            print("  ".join(text.rjust(width) if to_right else text.ljust(width) for
                            text, width, to_right in zip(row, widths, right, strict=True)).rstrip())
    print(i18n.count(language, found["count"], "row")
          + (f", {t(language, 'desk.page', page=found['page'], pages=found['pages'])}"
             if found["pages"] > 1 else ""))
    titles = {column["name"]: column["title"] for column in columns}
    for total in found["totals"]:
        sums = ", ".join(f"{titles[name]} {cell(value, 'number')}"
                         for name, value in total["sums"].items())
        print(f"{t(language, 'desk.total', currency=total['currency'] or '').rstrip()}: {sums}")
    for note in found.get("notes", []):
        print(note)


def _show(tool: Tool[Any]) -> None:
    print(f"{tool.name}  ({tool.origin})\n    {tool.description}")
    schema = tool.schema
    for name, field in schema.get("properties", {}).items():
        kinds = [k for k in field.get("anyOf", [field]) if k.get("type") != "null"]
        kind = kinds[0]
        shown = "|".join(map(str, kind["enum"])) if "enum" in kind else (
            kind.get("format") or kind.get("const") or kind.get("type", "number"))
        low, high = kind.get("minimum"), kind.get("maximum")
        if high is not None and high < 2**63 - 1:
            shown += f" {low} to {high}"
        rest = "required" if name in schema.get("required", []) else (
            f"default {field['default']}" if field.get("default") is not None else "optional")
        print(f"      {name}: {shown}, {rest}")
