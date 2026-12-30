"""``desk.yaml``: the buttons people have, by department, and what is shown about one company.

A button runs a tool. Who may use it is in ``roles.yaml`` and nowhere else.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from typing import Annotated, Any, Literal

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


class Entry(Action):
    """What the page of a company shows. Without `side` and `as` it is a table on every page."""

    #: Only for a company that is one, and among what it is as such.
    side: Literal["supplier", "customer"] | None = None
    #: figure: the total of the list, which a click opens. chart: the months, as bars.
    as_: Literal["figure", "table", "chart"] = Field("table", alias="as")


type CompanyButton = Annotated[
    Annotated[Name, Tag("<name>")] | Annotated[Entry, Tag("<action>")],
    Discriminator(_short),
]


#: What the desktop app can draw next to a department. `desktop/ui/icons.js` has the same names.
type Icon = Literal[
    "bank", "box", "cart", "chart", "file", "invoice", "people", "sales", "tools", "truck"]

#: As many letters as fit under an icon.
SHORT = 12
#: As many as fit on three lines of a phone.
QUESTION = 150


def _fits(titles: dict[str, str]) -> dict[str, str]:
    for language, title in titles.items():
        if len(title) > SHORT:
            fail(f"{language}: should have at most {SHORT} characters, it has {len(title)}")
    return titles


class Panel(Model):
    """A button on the page of its department, or of another one, with what it finds."""

    #: The name of a button of the sections.
    show: Name
    #: Where that of the button does not fit, such as "Next to pay".
    title: Titles | None = None
    #: figure: the total of the list, which a click opens. chart: the months, as bars. ranking: the
    #: companies, as bars. table: the first rows.
    as_: Literal["figure", "chart", "ranking", "table"] = Field("table", alias="as")
    #: In the narrow column of a wide window, above the actions.
    beside: bool = False


#: `search`: the large field for the documents. `findings`: what the checks found, of those whose
#: list is a button of this department.
type Part = Annotated[
    Annotated[Literal["search", "findings"], Tag("<name>")] | Annotated[Panel, Tag("<action>")],
    Discriminator(_short),
]


class Section(Model):
    title: Titles
    #: For the narrow bar at the side of the desktop app. Without it, the title.
    short: Annotated[Titles, AfterValidator(_fits)] | None = None
    icon: Icon | None = None
    #: What its page in the desktop app shows besides the actions. Without it, only those.
    page: Annotated[list[Part], Field(max_length=12)] = []
    actions: Annotated[list[Button], Field(min_length=1)]


class Home(Model):
    """What the start page shows above the buttons. Without it there are only buttons."""

    #: Buttons of the sections whose tool has `totals`. Each shows the total of its list.
    figures: Annotated[list[Name], Field(max_length=6)] = []
    #: The large panel: what was spent in the last months, against those before.
    lead: Literal["supplier_spend"] | None = None
    #: The button that a click on its amount opens, with the same months if it asks for them.
    lead_list: Name | None = None


def _asked(titles: dict[str, str]) -> dict[str, str]:
    for language, text in titles.items():
        if len(text) > QUESTION:
            fail(f"{language}: should have at most {QUESTION} characters, it has {len(text)}")
    return titles


class Example(Model):
    """A question to start from. A click writes it in the field; nobody has asked it yet."""

    question: Annotated[Titles, AfterValidator(_asked)]
    icon: Icon | None = None
    #: What answers it: whoever may not use this tool does not see the question.
    tool: Name | None = None


class Desk(Model):
    sections: Annotated[list[Section], Field(min_length=1)]
    #: Queries that take a company, shown on its page with that company filled in.
    company_page: list[CompanyButton] = []
    home: Home | None = None
    #: What the assistant suggests before the first question.
    examples: Annotated[list[Example], Field(max_length=6)] = []

    def actions(self) -> Iterator[tuple[str, int | None, Action]]:
        """Each with its place in the file, and its section (None: the page of a company)."""
        for i, section in enumerate(self.sections):
            for j, button in enumerate(section.actions):
                yield f"sections[{i}].actions[{j}]", i, _action(button)
        for i, button in enumerate(self.company_page):
            yield f"company_page[{i}]", None, (
                Entry(tool=button) if isinstance(button, str) else button)


def _action(button: str | Action) -> Action:
    return Action(tool=button) if isinstance(button, str) else button
