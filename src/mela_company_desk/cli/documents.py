"""``mela-company-desk docs …``: the documents, as whoever runs the server deals with them."""

from __future__ import annotations

import argparse
import signal
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from ..config import config_dir, inspect
from ..config.errors import suggestion
from ..config.loader import Config
from ..db.settings import DatabaseError, database
from ..documents import register
from ..documents.embed import Server
from ..documents.scan import ROLES, Busy, Result, files_in, scan
from ..documents.watch import Watch
from ..i18n import negotiate
from ..tools import NAMES

_SHOWN = 20


def add(commands: Any, folder: argparse.ArgumentParser) -> None:
    docs = commands.add_parser("docs", help="the company's documents")
    actions = docs.add_subparsers(metavar="ACTION", required=True)
    actions.add_parser(
        "scan", parents=[folder],
        help="read the new and changed files now, and take out those that are gone",
    ).set_defaults(run=_scan)
    actions.add_parser(
        "watch", parents=[folder],
        help="keep running, and scan when `documents_scan` in schedules.yaml says so",
    ).set_defaults(run=_watch)
    start = actions.add_parser(
        "register", parents=[folder],
        help="write a first register of a folder's reference documents, to complete by hand")
    start.add_argument("name", metavar="FOLDER", help="one of `folders` in knowledge.yaml")
    start.add_argument("--out", metavar="FILE",
                       help="a new file, or - for the output (default: its usual name, here)")
    start.add_argument("--lang", metavar="L", help="the language of its headings")
    start.set_defaults(run=_register)


def _error(message: str) -> None:
    print(f"error: {message}", file=sys.stderr)


_NONE = "roles.yaml has no `documents`, which says where the folders are and who may read them"


def _config(args: argparse.Namespace, needed: bool = True) -> Config | None:
    """None: it is not valid, or has no documents though they are ``needed``, and it was said."""
    config, problems = inspect(config_dir(args.dir), offline=True)
    # Without the key of the embeddings, documents are still found by their words.
    wrong = [p for p in problems if p.level == "error" or (
        p.variable and p.path.startswith("documents"))]
    for problem in wrong:
        print(f"error: {problem}", file=sys.stderr)
    if wrong:
        return None
    if needed and not (config.roles and config.roles.documents):
        _error(_NONE)
        return None
    return config


def _scan(args: argparse.Namespace) -> int:
    config = _config(args)
    if config is None:
        return 1
    try:
        result = scan(database(only=ROLES), config, report=lambda text: print(text, flush=True))
    except (DatabaseError, Busy) as e:
        _error(str(e))
        return 1
    _report(result)
    return 1 if result.failed else 0


def _watch(args: argparse.Namespace) -> int:
    config = _config(args, needed=False)
    if config is None:
        return 1
    # A document that is stopped halfway is taken back, and read by the next scan.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    if not (config.roles and config.roles.documents):
        # Not a mistake: a company may have none. A container that ends would be started again.
        print(f"{_NONE}; there is nothing to do until it has, and this is started again",
              flush=True)
        try:
            signal.pause()
        except KeyboardInterrupt:
            pass
        return 0

    def report(what: Result | str) -> None:
        if isinstance(what, Result) and not _news(what):
            return
        print(f"-- {datetime.now(config.zone):%Y-%m-%d %H:%M}")
        if isinstance(what, Result):
            _report(what)
        else:
            print(what)
        sys.stdout.flush()

    if not (config.schedules and config.schedules.documents_scan):
        print("schedules.yaml has no `documents_scan`, so nothing is scanned; "
              "run mela-company-desk docs scan", flush=True)
    try:
        Watch(database(only=ROLES), config, report).forever()  # never returns
    except DatabaseError as e:
        _error(str(e))
        return 1
    except KeyboardInterrupt:
        return 0


def _news(result: Result) -> bool:
    return bool(result.problems or result.embedded or result.embedding_problem or any(
        c.new or c.changed or c.moved or c.deleted for c in result.folders.values()))


def _report(result: Result) -> None:
    for name, counts in result.folders.items():
        print(f"{name}: {counts.files} files: {counts.new} new, {counts.changed} changed, "
              f"{counts.moved} moved, {counts.deleted} deleted")
    print(f"embeddings: {result.embedded} passages"
          + (f", {result.waiting} wait" if result.waiting else ""))
    for folder, path, message in result.problems[:_SHOWN]:
        print(f"{'warning' if path else 'error'}: {folder}{'/' if path else ''}{path}: {message}",
              file=sys.stderr)
    if len(result.problems) > _SHOWN:
        print(f"warning: {len(result.problems) - _SHOWN} more like these; see audit.scan_runs",
              file=sys.stderr)
    if result.embedding_problem:
        print(f"warning: {result.embedding_problem}; until then, documents are found by their "
              "words only", file=sys.stderr)


def _register(args: argparse.Namespace) -> int:
    config = _config(args)
    if config is None:
        return 1
    assert config.roles and config.roles.documents and config.company
    knowledge = config.knowledge
    if knowledge is None or args.name not in knowledge.folders:
        known = knowledge.folders if knowledge else []
        _error(f'knowledge.yaml has no folder "{args.name}"{suggestion(args.name, known)}')
        return 2
    root = config.resolve(config.roles.documents.path)
    folder = root / args.name
    entries: list[register.Entry] = []
    try:
        files, _ = files_in(folder, knowledge.register_file)
        if (there := folder / knowledge.register_file).exists():
            entries, _ = register.read(there.read_bytes(), knowledge, [
                *NAMES, *config.tools,
                *(a.id for _, _, a in config.desk.actions())] if config.desk else NAMES)
    except register.Unreadable:
        _error(f"{there} cannot be read, so it would not be complete")
        return 1
    except OSError as e:
        _error(f"cannot read {folder} ({e.strerror or 'it is not there'})")
        return 1
    content = register.start(list(files), entries, knowledge,
                             negotiate(args.lang, config.company.languages))
    if args.out == "-":
        sys.stdout.buffer.write(content)
        return 0
    out = Path(args.out or knowledge.register_file)
    if out.resolve().is_relative_to(root.resolve()):
        _error("the folder of the documents is only read; write it somewhere else, and copy it "
               "there when it is complete")
        return 2
    try:
        with out.open("xb") as file:
            file.write(content)
    except FileExistsError:
        _error(f"{out} is already there; choose another name with --out")
        return 1
    except OSError as e:
        _error(f"cannot write {out} ({e.strerror})")
        return 1
    print(f"{out}: {len(files)} files; complete it, and save it as "
          f"{args.name}/{knowledge.register_file}")
    return 0


def check(config: Config) -> None:
    """For `config check`. Only warnings: a share may not be mounted here."""
    if config.roles is None or config.roles.documents is None:
        return
    root = config.resolve(config.roles.documents.path)
    for name in config.roles.documents.folders:
        try:
            files, _ = files_in(root / name)
        except OSError:
            print(f"warning: roles.yaml: documents: {root / name} cannot be read here",
                  file=sys.stderr)
        else:
            print(f"roles.yaml: documents: {name}: {len(files)} files")
    if config.llm and config.llm.embeddings:
        if problem := Server(config.llm.embeddings).missing():
            print(f"warning: llm.yaml: embeddings: {problem}", file=sys.stderr)
        else:
            print(f"llm.yaml: embeddings: {config.llm.embeddings.model} is there")
