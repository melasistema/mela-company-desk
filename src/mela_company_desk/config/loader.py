"""Loads a company's config folder and reports everything wrong with it in one run.

For each file: parse, look for literal secrets, then validate, which also expands
``${ENV_VAR}``. Expansion happens in parsed values and never in the text of the file, so what a
variable holds cannot add settings. The files are then checked against each other.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import TypeAdapter, ValidationError

from . import env as env_refs
from . import yaml_source
from .base import Context
from .company import Company
from .connectors import Connector, ConnectorBase
from .desk import Desk
from .errors import ConfigError, Problem, format_path, from_pydantic, suggestion
from .identity import Identity
from .instructions import Instructions
from .knowledge import Knowledge
from .llm import Limits, Llm
from .metrics import Metrics
from .notify import Notify
from .roles import Roles
from .schedules import Schedules
from .tools import DeclaredTool

DEFAULT_DIR = "config"
SUFFIX = ".yaml"

REQUIRED: dict[str, Any] = {
    "company": Company,
    "identity": Identity,
    "metrics": Metrics,
    "roles": Roles,
}
OPTIONAL: dict[str, Any] = {
    "llm": Llm,
    "schedules": Schedules,
    "notify": Notify,
    "instructions": Instructions,
    "desk": Desk,
    "knowledge": Knowledge,
}
#: Folders with one file per entry, each named after the `name` in it.
FOLDERS: dict[str, Any] = {"connectors": Connector, "tools": DeclaredTool}
#: Allowed in the folder, and not read as config.
NOT_CONFIG = ("data", "README.md")


@dataclass
class Config:
    """A config folder. An entry is None, or absent, when its file is missing or invalid; a
    folder that loads without errors has every required one."""

    dir: Path
    company: Company | None = None
    identity: Identity | None = None
    metrics: Metrics | None = None
    roles: Roles | None = None
    llm: Llm | None = None
    schedules: Schedules | None = None
    notify: Notify | None = None
    instructions: Instructions | None = None
    desk: Desk | None = None
    knowledge: Knowledge | None = None
    connectors: dict[str, ConnectorBase] = field(default_factory=dict)
    tools: dict[str, DeclaredTool] = field(default_factory=dict)

    @property
    def limits(self) -> Limits:
        return self.llm.limits if self.llm else Limits()

    @property
    def zone(self) -> ZoneInfo:
        """Where the times of every schedule are meant."""
        assert self.company is not None
        return ZoneInfo((self.schedules and self.schedules.timezone) or self.company.timezone)

    def resolve(self, path: str) -> Path:
        """A path from a config file: a relative one starts at the config folder."""
        return self.dir / path


def config_dir(given: str | None = None, env: Mapping[str, str] = os.environ) -> Path:
    return Path(given or env.get("MELA_CONFIG_DIR") or DEFAULT_DIR)


def inspect(
    folder: Path, env: Mapping[str, str] = os.environ, offline: bool = False
) -> tuple[Config, list[Problem]]:
    """The config as far as it could be read, and every problem found.

    ``offline`` makes an unset variable a warning, for a check with no secrets at hand.
    """
    from .crosscheck import crosscheck

    config = Config(folder)
    if not folder.is_dir():
        return config, [Problem(str(folder), "", "this config folder does not exist")]

    problems = _unexpected(folder)
    file_names: dict[str, set[str]] = {}

    for name, model in {**REQUIRED, **OPTIONAL}.items():
        path = folder / f"{name}{SUFFIX}"
        if path.is_file():
            setattr(config, name, _load(path, path.name, model, env, offline, problems))
        elif name in REQUIRED:
            problems.append(Problem(path.name, "", "this file is required"))

    for name, model in FOLDERS.items():
        entries: dict[str, Any] = getattr(config, name)
        file_names[name] = set()
        for path in sorted((folder / name).glob(f"[!.]*{SUFFIX}")):
            file_names[name].add(path.stem)
            shown = f"{name}/{path.name}"
            entry = _load(path, shown, model, env, offline, problems)
            if entry is None:
                continue
            if entry.name != path.stem:
                problems.append(Problem(
                    shown, "name", f'should be "{path.stem}", the same as the file name'))
            entries[path.stem] = entry

    problems += crosscheck(config, file_names["connectors"], file_names["tools"])
    return config, problems


def load(folder: Path, env: Mapping[str, str] = os.environ) -> Config:
    """The config, ready to use, or :class:`ConfigError`."""
    config, problems = inspect(folder, env)
    if errors := [p for p in problems if p.level == "error"]:
        raise ConfigError(errors)
    return config


def _unexpected(folder: Path) -> list[Problem]:
    files = [f"{name}{SUFFIX}" for name in (*REQUIRED, *OPTIONAL)]
    problems = []
    for path in sorted(folder.iterdir()):
        if path.name.startswith(".") or path.name in NOT_CONFIG:
            continue
        known: list[str] = list(FOLDERS) if path.is_dir() else files
        if path.name not in known:
            what = "folder" if path.is_dir() else "file"
            problems.append(Problem(path.name, "", f"unknown {what}{suggestion(path.name, known)}"))
    for name in FOLDERS:
        if not (folder / name).is_dir():
            continue
        for path in sorted((folder / name).iterdir()):
            if not path.name.startswith(".") and (path.is_dir() or path.suffix != SUFFIX):
                problems.append(Problem(
                    f"{name}/{path.name}", "", f"only {SUFFIX} files are read here"))
    return problems


def _load(
    path: Path, name: str, model: Any, env: Mapping[str, str], offline: bool,
    problems: list[Problem],
) -> Any:
    # Imported here: the connectors are built on the config models.
    from ..connectors.base import SourceError
    from ..connectors.registry import plugin_settings

    data, unreadable = yaml_source.read(path, name)
    if unreadable:
        problems += unreadable
        return None

    if model is Connector:
        # A kind that an installed plugin brings has settings of its own.
        try:
            model = plugin_settings(data.get("kind")) or model
        except SourceError as e:
            problems.append(Problem(name, "kind", str(e)))
            return None

    found = yaml_source.literal_secrets(data, name)
    context = Context(env)
    entry = None
    try:
        entry = TypeAdapter(model).validate_python(data, context=context)
    except ValidationError as e:
        reported = {p.path for p in found}
        for error in e.errors(include_url=False):
            problem = from_pydantic(name, error, data, context.known_keys)
            if problem.path not in reported:
                found.append(problem)

    # A connector that never runs does not need its credentials.
    if data.get("enabled") is not False:
        found += _unset_variables(data, name, env, offline)
    problems += found
    return None if any(p.level == "error" for p in found) else entry


def _unset_variables(
    data: Any, name: str, env: Mapping[str, str], offline: bool
) -> list[Problem]:
    return [
        Problem(
            name, format_path(loc),
            f"the environment variable {variable} is not set"
            + ("" if offline else "; set it, or remove what needs it"),
            "warning" if offline else "error",
            variable,
        )
        for loc, text in yaml_source.strings(data)
        for variable in env_refs.references(text)
        if not env.get(variable)
    ]
