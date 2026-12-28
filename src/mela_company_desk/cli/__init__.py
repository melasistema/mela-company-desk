"""The ``mela-company-desk`` command.

Exit codes: 0 when all is well, 1 when the config is invalid, or a source
or the database cannot be used, 2 for wrong usage.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from datetime import date
from pathlib import Path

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
from ..db.settings import ROLES, DatabaseError, database
from ..demo import files
from ..demo.load import remove, seed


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
        "migrate", help="create the database's tables and roles, or bring them up to date")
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
        "sync", parents=[folder], help="read the source systems into the database")
    which = run.add_mutually_exclusive_group(required=True)
    which.add_argument("connector", nargs="?", help="the name of one connector")
    which.add_argument("--all", action="store_true", help="every enabled connector")
    run.add_argument("--full", action="store_true",
                     help="read everything again, and note which records are gone")
    run.set_defaults(run=_sync)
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
    try:
        db = database()
        result = migrate(db)
    except DatabaseError as e:
        _error(str(e))
        return 1
    for name in result.applied:
        print(f"applied  {name}")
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
        for name in names:
            result = sync(db, config.connectors[name], Setting(config.company, folder), args.full)
            _report(result)
            failed = failed or result.error is not None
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
