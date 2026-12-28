"""``desk.yaml``: the buttons people have, by department, and what is shown about one company.

A button runs a tool. Who may use it is in ``roles.yaml`` and nowhere else.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from typing import Annotated, Any

from pydantic import AfterValidator, Discriminator, Field, Tag, WithJsonSchema

from .base import Model, Name, Titles, fail


def _value(value: Any) -> Any:
    if not isinstance(value, str | int | float | date):
        fail("should be a text, a number, a date or true/false")
    if isinstance(value, str) and "${" in value:
        fail("${ENV_VAR} is not allowed here")
    return value


Value = Annotated[
    Any, AfterValidator(_value), WithJsonSchema({"type": ["string", "number", "boolean"]})]


class Action(Model):
    tool: Name
    #: Needed when several buttons run the same tool.
    name: Name | None = None
    #: Needed for a built-in tool. A declared one has its own.
    title: Titles | None = None
    #: What is always asked. Nobody sees a field for it.
    args: dict[Name, Value] = {}

    @property
    def id(self) -> str:
        return self.name or self.tool


def _short(value: Any) -> str:
    return "<name>" if isinstance(value, str) else "<action>"


#: The name of a tool, or a tool with settings.
type Button = Annotated[
    Annotated[Name, Tag("<name>")] | Annotated[Action, Tag("<action>")],
    Discriminator(_short),
]


class Section(Model):
    title: Titles
    actions: Annotated[list[Button], Field(min_length=1)]


class Desk(Model):
    sections: Annotated[list[Section], Field(min_length=1)]
    #: Queries that take a company, shown on its page with that company filled in.
    company_page: list[Button] = []

    def actions(self) -> Iterator[tuple[str, int | None, Action]]:
        """Each with its place in the file, and its section (None: the page of a company)."""
        for i, section in enumerate(self.sections):
            for j, button in enumerate(section.actions):
                yield f"sections[{i}].actions[{j}]", i, _action(button)
        for i, button in enumerate(self.company_page):
            yield f"company_page[{i}]", None, _action(button)


def _action(button: str | Action) -> Action:
    return Action(tool=button) if isinstance(button, str) else button
