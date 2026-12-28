"""Checks between the files of one config folder."""

from __future__ import annotations

from collections.abc import Iterable, Iterator

from .errors import Problem, suggestion
from .loader import Config


def crosscheck(config: Config, connectors: set[str], tools: set[str]) -> list[Problem]:
    """``connectors`` and ``tools`` are the names of all files, invalid ones included, so that
    one mistake in a file is not reported again wherever the file is named."""
    return [
        *_identity(config, connectors),
        *_providers(config),
        *_languages(config),
        *_roles(config),
        *_instructions(config, tools),
    ]


def _unknown(what: str, name: str, known: Iterable[str]) -> str:
    return f'there is no {what} "{name}"{suggestion(name, known)}'


def _identity(config: Config, connectors: set[str]) -> Iterator[Problem]:
    if config.identity is None:
        return
    for i, name in enumerate(config.identity.prefer_source):
        if name not in connectors:
            yield Problem("identity.yaml", f"prefer_source[{i}]",
                          _unknown("connector", name, connectors))
    for i, rule in enumerate(config.identity.match):
        if rule.key == "name" and rule.confidence >= config.identity.auto_link_above:
            yield Problem(
                "identity.yaml", f"match[{i}].confidence",
                "similar names alone will link two records with nobody confirming it",
                "warning",
            )


def _providers(config: Config) -> Iterator[Problem]:
    if config.llm is None:
        return
    providers = config.llm.providers
    if config.llm.default not in providers:
        yield Problem("llm.yaml", "default", _unknown("provider", config.llm.default, providers))
    briefing = config.schedules.briefing if config.schedules else None
    if briefing and briefing.provider and briefing.provider not in providers:
        yield Problem("schedules.yaml", "briefing.provider",
                      _unknown("provider", briefing.provider, providers))


def _languages(config: Config) -> Iterator[Problem]:
    if config.company is None:
        return
    used: list[tuple[str, str, list[str]]] = []
    if config.schedules and config.schedules.briefing:
        used.append(("schedules.yaml", "briefing.languages",
                     list(config.schedules.briefing.languages or [])))
    if config.notify:
        used += [("notify.yaml", f"webhooks[{i}].languages", list(hook.languages or []))
                 for i, hook in enumerate(config.notify.webhooks)]
    for file, path, languages in used:
        for language in languages:
            if language not in config.company.languages:
                yield Problem(file, path,
                              f'"{language}" is not one of the languages in company.yaml')


def _roles(config: Config) -> Iterator[Problem]:
    # A misspelt role would hide documents from people without a word.
    if config.roles is None or config.roles.documents is None:
        return
    known = {role for roles in config.roles.documents.folders.values() for role in roles}
    given = [("default_roles", config.roles.default_roles)]
    given += [(f"api_keys.{key}", roles) for key, roles in config.roles.api_keys.items()]
    for path, roles in given:
        for role in roles:
            if role not in known:
                yield Problem("roles.yaml", path,
                              f'no folder gives access to the role "{role}"'
                              f"{suggestion(role, known)}")


def _instructions(config: Config, tools: set[str]) -> Iterator[Problem]:
    if config.instructions is None:
        return
    choices = config.instructions.tools
    named = [(f"guidance[{i}].use", g.use) for i, g in enumerate(config.instructions.guidance)]
    for path, name in named:
        if name in choices.disabled:
            yield Problem("instructions.yaml", path, f'the tool "{name}" is disabled below')
    named += [(f"tools.disabled[{i}]", name) for i, name in enumerate(choices.disabled)]
    named += [(f"tools.descriptions.{name}", name) for name in choices.descriptions]
    for path, name in named:
        if name not in tools:
            # A warning, not an error: it may be a built-in tool.
            yield Problem("instructions.yaml", path,
                          f'"{name}" is not declared in tools/, so its name was not checked'
                          f"{suggestion(name, tools)}", "warning")
