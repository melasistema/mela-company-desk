"""The ``mela-company-desk`` command.

Exit codes: 0 when all is well, 1 when the config is invalid, or a source
or the database cannot be used, 2 for wrong usage.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

from .. import __version__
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
from ..demo.load import remove, seed
from ..i18n import negotiate
from ..identity import review
from ..identity.load import Loaded, Total, check, load
from ..metrics.views import definitions
from ..tools import declared
from ..tools.registry import Caller, Registry, Tool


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
    run.set_defaults(run=_sync)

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
    return parser


def _day(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f'"{text}" is not a date like 2026-01-31') from None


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
    return 0 if args.offline else _check_sources(config, enabled)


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
    try:
        count = files.write(folder / "data", as_of)
    except files.NotOurs as e:
        _error(str(e))
        return 1
    except OSError as e:
        _error(f"cannot write to {folder / 'data'} ({e.strerror})")
        return 1
    print(f"{folder / 'data'}: {count} demo files, up to {as_of}")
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
            result = sync(db, config.connectors[name], Setting(config.company, folder), args.full)
            _report(result)
            failed = failed or result.error is not None
        # Also after a failure: what the last good sync left in staging is still there.
        _report_load(load(db, config))
    except DatabaseError as e:
        _error(str(e))
        return 1
    return 1 if failed else 0


def _report(result: Result) -> None:
    name = result.connector
    if result.error is None:
        for entity, counts in result.counts.items():
            print(f"{name}: {counts.read:6} {entity} read, {counts.changed} changed"
                  + (f", {counts.rejected} rejected" if counts.rejected else "")
                  + (f", {counts.skipped} left out" if counts.skipped else ""))
        for reason, count in result.skipped.items():
            print(f"{name}: left out {count}, {reason}")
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


def _call(args: argparse.Namespace) -> int:
    if args.list == bool(args.tool):
        _error("name one tool, or use --list")
        return 2
    config = _config(args)
    if config is None:
        return 1
    assert config.company and config.roles
    roles = None if args.roles is None else frozenset(args.roles)
    known = config.roles.names()
    for role in sorted(roles or ()):
        if role not in known:
            _error(f'roles.yaml has no role "{role}"{suggestion(role, known)}')
            return 2
    if args.lang and args.lang not in config.company.languages:
        _error(f"--lang should be one of: {', '.join(config.company.languages)}")
        return 2
    try:
        registry = Registry(config, database())
        if args.list:
            for tool in registry.tools(roles):
                _show(tool)
            return 0
        caller = Caller("cli", roles, negotiate(args.lang, config.company.languages))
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
