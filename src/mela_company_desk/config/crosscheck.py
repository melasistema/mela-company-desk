"""Checks between the files of one config folder."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator, Mapping
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from ..db.canonical import ENTITIES, MEASURES, Field
from ..demo import SOURCE as DEMO
from .connectors import (
    ConnectorBase,
    EinvoiceConnector,
    EntityMapping,
    FieldSource,
    MappedConnector,
    OAuth2,
    RestConnector,
    SqlConnector,
    TransformStep,
)
from .desk import Action, Entry, Panel
from .errors import Problem, suggestion
from .loader import Config
from .metrics import Metric
from .notify import CHECKS
from .tools import CompanyParam

if TYPE_CHECKING:
    from ..tools.registry import Tool

#: The metrics that built-in tools read: the direction of their invoices, and those tools.
BUILT_ON = {
    "supplier_spend": ("received", ("supplier_spend", "top_suppliers", "spend_trend")),
    "customer_revenue": ("issued", ("customer_revenue", "top_customers")),
}
RESERVED = ("open_invoices", "companies", "orders")


def crosscheck(config: Config, connectors: set[str], tools: set[str]) -> list[Problem]:
    """``connectors`` and ``tools`` are the names of all files, invalid ones included, so that
    one mistake in a file is not reported again wherever the file is named."""
    # Imported here: the tools are built on the config models.
    from ..tools import NAMES

    return [
        *_mappings(config),
        *_sources(config),
        *_references(config, connectors),
        *_orders(config),
        *_metrics(config),
        *_identity(config, connectors),
        *_providers(config),
        *_languages(config),
        *_webhooks(config),
        *_roles(config, tools | NAMES),
        *_documents(config),
        *_tools(config, NAMES),
        *_instructions(config, tools | NAMES),
        *_desk(config, tools),
    ]


def _unknown(what: str, name: str, known: Iterable[str]) -> str:
    return f'there is no {what} "{name}"{suggestion(name, known)}'


def _mappings(config: Config) -> Iterator[Problem]:
    """Every mapping names fields of the canonical model, and leaves out none that it needs."""
    for name, connector in config.connectors.items():
        if name == DEMO:
            yield Problem(f"connectors/{name}.yaml", "name",
                          "this name marks the rows of the demo data; choose another")
        if isinstance(connector, EinvoiceConnector):  # its format says where everything is
            if config.company and not (config.company.vat_id or config.company.tax_id):
                yield Problem("company.yaml", "vat_id",
                              f"without it or `tax_id`, nothing checks that the invoices of "
                              f"connectors/{name}.yaml are the company's own", "warning")
            continue
        entities: dict[str, EntityMapping] = getattr(connector, "entities", {})
        for entity, mapping in entities.items():
            fields = ENTITIES[entity]
            path = f"entities.{entity}.fields"
            file = f"connectors/{name}.yaml"
            for given in mapping.fields:
                if given not in fields:
                    yield Problem(file, f"{path}.{given}",
                                  f"{entity} has no such field{suggestion(given, fields)}")
                elif isinstance(source := mapping.fields[given], FieldSource):
                    for message in _source(source, fields[given]):
                        yield Problem(file, f"{path}.{given}", message)
            missing = [f for f, field in fields.items()
                       if field.must_be_mapped and f not in mapping.fields]
            if missing:
                yield Problem(file, path, f"{entity} also needs: {', '.join(missing)}")


#: This machine, also as a container sees it.
_HERE = ("localhost", "127.0.0.1", "::1", "host.docker.internal")


def _sources(config: Config) -> Iterator[Problem]:
    """What a database or an API is asked."""
    for name, connector in config.connectors.items():
        file = f"connectors/{name}.yaml"
        if isinstance(connector, SqlConnector):
            from ..connectors.sql import problem

            for entity, mapping in connector.entities.items():
                if mapping.query and (message := problem(mapping.query, bool(mapping.watermark))):
                    yield Problem(file, f"entities.{entity}.query", message)
        if isinstance(connector, RestConnector):
            urls = {"base_url": connector.base_url}
            if isinstance(connector.auth, OAuth2):
                urls["auth.token_url"] = connector.auth.token_url
            for path, url in urls.items():
                parts = urlsplit(url)
                if parts.scheme == "http" and parts.hostname not in _HERE:
                    yield Problem(file, path, "is http and not https, so its credentials and data "
                                              "can be read on the way", "warning")


#: A company is also known by its CRM account.
_FOUND_IN = {"companies": ("companies", "accounts")}


def _provides(connector: ConnectorBase) -> set[str]:
    if isinstance(connector, EinvoiceConnector):
        return {"companies", "invoices", "invoice_lines"}
    return set(getattr(connector, "entities", {}))


def _references(config: Config, connectors: set[str]) -> Iterator[Problem]:
    """A record that refers to another one says whose ids it uses, if they are not its own."""
    for name, connector in config.connectors.items():
        if not isinstance(connector, MappedConnector):
            continue
        file, own = f"connectors/{name}.yaml", _provides(connector)
        needed: dict[str, str] = {}
        for entity in getattr(connector, "entities", {}):
            for field in ENTITIES[entity].values():
                if (field.entity and field.must_be_mapped
                        and not own.intersection(_FOUND_IN.get(field.entity, (field.entity,)))):
                    needed.setdefault(field.entity, entity)
        other = connector.refers_to
        if other is None:
            for target, entity in needed.items():
                yield Problem(file, "refers_to",
                              f"is required: {entity} refer to {target}, which this connector does "
                              "not provide; name the connector whose ids they are")
        elif other == name:
            yield Problem(file, "refers_to", "should be another connector")
        elif other not in connectors:
            yield Problem(file, "refers_to", _unknown("connector", other, connectors))
        elif other in config.connectors:
            theirs = _provides(config.connectors[other])
            for target in needed:
                if theirs and not theirs.intersection(_FOUND_IN.get(target, (target,))):
                    yield Problem(file, "refers_to", f"{other} does not provide {target}")


def _orders(config: Config) -> Iterator[Problem]:
    for entity in ("purchase_orders", "sales_orders"):
        names = [name for name, c in config.connectors.items()
                 if c.enabled and entity in _provides(c)]
        for name in names[1:]:
            yield Problem(f"connectors/{name}.yaml", f"entities.{entity}",
                          f"{names[0]} has {entity} too; the same order in both would count twice",
                          "warning")


def _source(source: FieldSource, field: Field) -> Iterator[str]:
    if isinstance(source.from_, list) and field.type != "reference":
        yield "only a reference to another record can come from several columns"
    if source.sum is not None and field.type not in MEASURES:
        yield "only an amount or a quantity can be added up"
    steps = source.transform if isinstance(source.transform, list) else [source.transform]
    results = [source.value] if source.value is not None else []
    for step in steps:
        if isinstance(step, TransformStep):
            results += [*(step.map or {}).values(), *([step.default] if step.default else [])]
    if field.choices and any(result not in field.choices for result in results):
        yield f"should become one of: {', '.join(field.choices)}"


def _metrics(config: Config) -> Iterator[Problem]:
    if config.metrics is None:
        return
    for name, metric in config.metrics.root.items():
        found = list(_metric(name, metric))
        yield from found
        if not found:  # one mistake is enough to read at a time
            yield from _meaning(name, metric)
    for name, (_, tools) in BUILT_ON.items():
        if name not in config.metrics.root:
            yield Problem("metrics.yaml", name,
                          f"is not declared, so these tools are not offered: {', '.join(tools)}",
                          "warning")


def _metric(name: str, metric: Metric) -> Iterator[Problem]:
    if name in RESERVED:
        yield Problem("metrics.yaml", name, "this name is taken by a built-in view")
    fields = ENTITIES[metric.from_]
    if metric.from_ == "payments":
        yield Problem("metrics.yaml", f"{name}.from",
                      "payments cannot be a metric yet: a payment does not say whether the "
                      "money came in or went out")
        return
    dates = [f for f, field in fields.items() if field.type == "date"]
    numbers = [f for f, field in fields.items() if field.type in MEASURES]

    named = [("date", metric.date, dates, "date")]
    named += [(f"measures[{i}]", m, numbers, "amount")
              for i, m in enumerate(metric.measures)]
    named += [(f"group_by[{i}]", g, list(fields), "field")
              for i, g in enumerate(metric.group_by)]
    named += [(f"where.{w}", w, list(fields), "field") for w in metric.where]
    for path, given, known, what in named:
        if given not in known:
            yield Problem("metrics.yaml", f"{name}.{path}",
                          f"{metric.from_} has no such {what}{suggestion(given, known)}")

    for given, wanted in metric.where.items():
        choices = fields[given].choices if given in fields else ()
        values = wanted if isinstance(wanted, list) else [wanted]
        if choices and any(value not in choices for value in values):
            yield Problem("metrics.yaml", f"{name}.where.{given}",
                          f"should be one of: {', '.join(choices)}")
    if metric.sign and "doc_type" not in fields:
        yield Problem("metrics.yaml", f"{name}.sign",
                      f"{metric.from_} are not invoices or credit notes")


def _meaning(name: str, metric: Metric) -> Iterator[Problem]:
    """A metric that can be compiled, and would still give a figure nobody means."""
    if name in BUILT_ON:
        direction, tools = BUILT_ON[name]
        missing = [m for m in ("net", "vat", "gross") if m not in metric.measures]
        for path, wrong, message in (
                ("from", metric.from_ != "invoices", "should be invoices"),
                ("where", metric.where.get("direction") not in (direction, [direction]),
                 f"should have `direction: {direction}`"),
                ("measures", bool(missing), f"should also have: {', '.join(missing)}"),
                ("group_by", "company" not in metric.group_by, "should have `company`")):
            if wrong:
                yield Problem("metrics.yaml", f"{name}.{path}",
                              f"{message}; these tools read it: {', '.join(tools)}")
                return
    if metric.from_ != "invoices":
        return
    if "direction" not in metric.where:
        yield Problem("metrics.yaml", f"{name}.where",
                      "has no `direction`, so it adds received and issued invoices together",
                      "warning")
    if metric.sign.get("credit_note") != -1 and "doc_type" not in metric.where:
        yield Problem("metrics.yaml", f"{name}.sign",
                      "credit notes are added and not subtracted; usually it is "
                      "{ credit_note: -1 }", "warning")


def _identity(config: Config, connectors: set[str]) -> Iterator[Problem]:
    if config.identity is None:
        return
    for i, name in enumerate(config.identity.prefer_source):
        if name not in connectors:
            yield Problem("identity.yaml", f"prefer_source[{i}]",
                          _unknown("connector", name, connectors))
    for direction in ("received", "issued"):
        path = f"invoices.count_{direction}_from"
        for i, name in enumerate(config.identity.invoices.counted(direction) or []):
            if name not in connectors:
                yield Problem("identity.yaml", f"{path}[{i}]",
                              _unknown("connector", name, connectors))
                continue
            connector = config.connectors.get(name)
            provides = _provides(connector) if connector else set()
            if (provides and "invoices" not in provides) or (
                    getattr(connector, "direction", direction) != direction):
                yield Problem("identity.yaml", f"{path}[{i}]",
                              f"{name} does not provide {direction} invoices")
    for i, rule in enumerate(config.identity.match):
        if rule.key == "name" and rule.confidence >= config.identity.auto_link_above:
            yield Problem(
                "identity.yaml", f"match[{i}].confidence",
                "similar names alone will link two records with nobody confirming it",
                "warning",
            )


def _providers(config: Config) -> Iterator[Problem]:
    briefing = config.schedules.briefing if config.schedules else None
    if config.llm is None:
        # One that is there and not valid has its own problems.
        if briefing and briefing.provider and not (config.dir / "llm.yaml").is_file():
            yield Problem("schedules.yaml", "briefing.provider",
                          "there is no llm.yaml, so there is no provider to name")
        return
    providers = config.llm.providers
    if config.llm.default not in providers:
        yield Problem("llm.yaml", "default", _unknown("provider", config.llm.default, providers))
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


def _webhooks(config: Config) -> Iterator[Problem]:
    from ..tools.documents import TOOLS

    hooks = config.notify.webhooks if config.notify else []
    disabled = config.instructions.tools.disabled if config.instructions else []
    documents = {tool.name for tool in TOOLS}
    for i, hook in enumerate(hooks):
        parts = urlsplit(hook.url.get_secret_value())
        if parts.scheme == "http" and parts.hostname not in _HERE:
            yield Problem("notify.yaml", f"webhooks[{i}].url", "is http and not https, so its "
                          "messages can be read on the way", "warning")
        if config.roles is None:
            continue
        known = config.roles.names()
        for role in hook.roles:
            if known and role not in known:
                yield Problem("notify.yaml", f"webhooks[{i}].roles",
                              _unknown("role", role, known) + " in roles.yaml")
        roles = frozenset(hook.roles)
        if "briefing" in hook.events and (why := _no_briefing(config, roles, disabled)):
            yield Problem("notify.yaml", f"webhooks[{i}].events",
                          f"briefing is never sent: {why}", "warning")
        for event in hook.checks:
            tool = CHECKS[event]
            why = None
            if tool in disabled:
                why = f"{tool} is disabled in instructions.yaml"
            elif not config.roles.may_use(tool, roles):
                why = f"its roles may not use {tool}"
            elif tool in documents and not (config.knowledge and config.roles.may_read(roles)):
                why = "there are no reference documents that its roles may read"
            if why:
                yield Problem("notify.yaml", f"webhooks[{i}].events",
                              f"{event} is never sent: {why}", "warning")


def _no_briefing(config: Config, roles: frozenset[str], disabled: Collection[str]) -> str | None:
    from ..briefing.facts import TOOLS
    from ..tools import BUILT_IN

    assert config.roles
    if not (config.schedules and config.schedules.briefing):
        return "schedules.yaml has no `briefing`"
    metrics = config.metrics.root if config.metrics else {}
    for tool in BUILT_IN:
        # What the company does not have is no part of it.
        if tool.name in TOOLS and tool.name not in disabled and all(
                name in metrics for name in tool.metrics) and (
                not config.roles.may_use(tool.name, roles)):
            return f"its roles may not use {tool.name}"
    return None


def _roles(config: Config, tools: set[str]) -> Iterator[Problem]:
    # A misspelt role would hide documents or tools from people without a word.
    if config.roles is None:
        return
    allowed = config.roles.tools
    known = config.roles.names()
    given = [("default_roles", config.roles.default_roles)]
    given += [(f"api_keys.{key}", roles) for key, roles in config.roles.api_keys.items()]
    for path, roles in given:
        for role in roles:
            if known and role not in known:
                yield Problem("roles.yaml", path,
                              f'no folder and no tools are given to the role "{role}"'
                              f"{suggestion(role, known)}")
            elif allowed is not None and role not in allowed:
                yield Problem("roles.yaml", path,
                              f'the role "{role}" may use no tools: it is not listed under `tools`',
                              "warning")
    for role, names in (allowed or {}).items():
        for i, name in enumerate([] if names == "all" else names):
            if name not in tools:
                yield Problem("roles.yaml", f"tools.{role}[{i}]", _unknown("tool", name, tools))


def _documents(config: Config) -> Iterator[Problem]:
    from ..tools.documents import TOOLS

    folders = config.roles.documents if config.roles else None
    if folders is None:
        names = {tool.name for tool in TOOLS}
        buttons = [action.id for _, _, action in config.desk.actions() if action.tool in names
                   ] if config.desk else []
        if config.roles and (config.knowledge or buttons):
            yield Problem("roles.yaml", "documents",
                          "is not set, which says where the documents are and who may read them; "
                          "until then they cannot be searched"
                          + (f", and these buttons are not shown: {', '.join(buttons)}"
                             if buttons else ""), "warning")
        return
    assert config.roles
    for i, name in enumerate(config.knowledge.folders if config.knowledge else ()):
        if name not in folders.folders:
            yield Problem("knowledge.yaml", f"folders[{i}]",
                          _unknown("folder", name, folders.folders) + " in roles.yaml")
    for name, roles in folders.folders.items():
        for role in roles:
            if not any(config.roles.may_use(tool.name, frozenset([role])) for tool in TOOLS):
                yield Problem("roles.yaml", f"documents.folders.{name}",
                              f'the role "{role}" may read these documents and use no tool to find '
                              f"them; under `tools`, give it {TOOLS[0].name}", "warning")
    if not (config.schedules and config.schedules.documents_scan):
        yield Problem("schedules.yaml", "documents_scan",
                      "is not set, so the folders are only read by `docs scan`", "warning")
    if config.knowledge:
        for kind, settings in config.knowledge.types.items():
            yield from _titles(config, "knowledge.yaml", f"types.{kind}.title", settings.title)


def _tools(config: Config, built_in: frozenset[str]) -> Iterator[Problem]:
    # Imported here: only a folder with tools needs the SQL parser.
    from ..metrics.views import AMOUNTS, BUILT_IN, view
    from ..tools.sql_check import problems, returned

    metrics = config.metrics.root if config.metrics else None
    views = None if metrics is None else {*map(view, metrics), *BUILT_IN}
    amounts = AMOUNTS.union(*(metric.measures for metric in (metrics or {}).values()))
    for name, tool in config.tools.items():
        file = f"tools/{name}.yaml"
        if name in built_in:
            yield Problem(file, "name", "there is a built-in tool with this name; choose another")
        found = list(problems(tool.sql, views, amounts))
        for level, message in found:
            yield Problem(file, "sql", message, level)
        if any(level == "error" for level, _ in found):
            continue
        columns = returned(tool.sql)
        if columns is not None:
            for path, names in (("totals", tool.totals), ("columns", tool.columns)):
                for name in names:
                    if name not in columns:
                        yield Problem(file, path, f"the SQL returns no column {name}"
                                                  f"{suggestion(name, columns)}")
            if amounts.intersection(tool.totals) and "currency" not in columns:
                yield Problem(file, "totals", "the SQL should also return `currency`, or amounts "
                                              "in different currencies would be added up")


def _instructions(config: Config, tools: set[str]) -> Iterator[Problem]:
    if config.instructions is None:
        return
    choices = config.instructions.tools
    named = [(f"guidance[{i}].use", g.use) for i, g in enumerate(config.instructions.guidance)]
    for path, name in named:
        if name in choices.disabled:
            yield Problem("instructions.yaml", path, f'the tool "{name}" is disabled below')
        elif name in config.tools and config.tools[name].for_ == "desk":
            yield Problem("instructions.yaml", path,
                          f'the model does not see "{name}", which is `for: desk`')
    named += [(f"tools.disabled[{i}]", name) for i, name in enumerate(choices.disabled)]
    named += [(f"tools.descriptions.{name}", name) for name in choices.descriptions]
    for path, name in named:
        if name not in tools:
            yield Problem("instructions.yaml", path, _unknown("tool", name, tools))


def _desk(config: Config, tools: set[str]) -> Iterator[Problem]:
    from ..tools import BUILT_IN as BUILT_IN_TOOLS
    from ..tools import declared
    from ..tools.desk import wrong_args

    actions = list(config.desk.actions()) if config.desk else []
    used = {action.tool for _, _, action in actions}
    for name, own in config.tools.items():
        if own.for_ == "desk" and name not in used:
            yield Problem(f"tools/{name}.yaml", "for", "no button in desk.yaml shows it", "warning")
    if config.desk is None:
        return

    for i, section in enumerate(config.desk.sections):
        yield from _titles(config, "desk.yaml", f"sections[{i}].title", section.title)
        if section.short:
            yield from _titles(config, "desk.yaml", f"sections[{i}].short", section.short)

    built_in = {tool.name: tool for tool in BUILT_IN_TOOLS}
    disabled = config.instructions.tools.disabled if config.instructions else []
    metrics = config.metrics.root if config.metrics else None
    seen: dict[str, object] = {}
    checked: set[str] = set()
    for path, place, action in actions:
        name = action.tool
        # The same button may be in a department and on the page of a company.
        same = (name, action.title, action.args)
        if seen.setdefault(action.id, same) != same:
            yield Problem("desk.yaml", path, f'another button is called "{action.id}"; give this '
                                             "one a `name` of its own")
        if name in disabled:
            yield Problem("desk.yaml", path, f'the tool "{name}" is disabled in instructions.yaml')
        if name in config.tools:
            own = config.tools[name]
            tool: Tool[Any] | None = declared.tool(own) if _readable(own.sql) else None
            if own.for_ == "assistant":
                yield Problem("desk.yaml", path, f'"{name}" is `for: assistant`, not for a button')
            if name not in checked:
                checked.add(name)
                fixed = {arg for _, _, a in actions if a.tool == name for arg in a.args}
                yield from _own_titles(config, name, fixed)
            title = action.title or own.title
        elif name in tools:
            continue  # what is wrong with its file was said
        elif name in built_in:
            tool, title = built_in[name], action.title
            if built_in[name].table is None:
                known = [t.name for t in BUILT_IN_TOOLS if t.table]
                yield Problem("desk.yaml", path, f'the result of "{name}" is not one list, so it '
                                                 f"cannot be a button (of the built-in tools, "
                                                 f"these can: {', '.join(known)})")
                continue
            needs = built_in[name].needs
            if needs and not needs(config):
                yield Problem("desk.yaml", path, f'"{name}" needs knowledge.yaml')
            for metric in built_in[name].metrics:
                if metrics is not None and metric not in metrics:
                    yield Problem("desk.yaml", path,
                                  f'"{name}" needs the metric {metric}, which is not declared')
        else:
            yield Problem("desk.yaml", path, _unknown("tool", name, {*tools, *built_in}))
            continue
        if title is None:
            yield Problem("desk.yaml", path, f'"{name}" has no title; give one to the button'
                          + (" or the tool" if name in config.tools else ""))
        elif action.title:
            yield from _titles(config, "desk.yaml", f"{path}.title", action.title)
        if tool is None:
            continue
        if place is None and (tool.company is None or tool.company in action.args):
            yield Problem("desk.yaml", path,
                          f'"{name}" does not ask for a company, so it cannot be on its page')
        if isinstance(action, Entry):
            yield from _drawn(path, action, tool)
        for arg, message in wrong_args(action, tool):
            yield Problem("desk.yaml", f"{path}.args" + (f".{arg}" if arg else ""), message)
    yield from _home(config, metrics)
    yield from _pages(config, built_in)
    asked = {tool.name for tool in BUILT_IN_TOOLS if not tool.only_a_button}
    asked |= {name for name, own in config.tools.items() if own.for_ != "desk"}
    for i, example in enumerate(config.desk.examples):
        path = f"examples[{i}]"
        yield from _titles(config, "desk.yaml", f"{path}.question", example.question)
        if example.tool in disabled:
            yield Problem("desk.yaml", f"{path}.tool",
                          f'the tool "{example.tool}" is disabled in instructions.yaml')
        elif example.tool and example.tool not in tools | asked:
            yield Problem("desk.yaml", f"{path}.tool",
                          _unknown("tool for the assistant", example.tool, asked))
        elif example.tool and example.tool not in asked and example.tool in config.tools:
            yield Problem("desk.yaml", f"{path}.tool",
                          f'the assistant does not see "{example.tool}", which is `for: desk`')


def _drawn(path: str, entry: Entry, tool: Tool[Any]) -> Iterator[Problem]:
    """Whether what is on the page of a company can be drawn as it should."""
    if entry.as_ == "chart" and tool.table != "months":
        yield Problem("desk.yaml", f"{path}.as",
                      f'"{entry.tool}" has no months to draw; a chart is for spend_by_whole_month '
                      "or revenue_by_whole_month")
    if entry.as_ != "figure":
        return
    if tool.before is None and not (tool.declared and tool.declared.totals):
        yield Problem("desk.yaml", f"{path}.as",
                      f'the tool "{entry.tool}" has no `totals`, so there is no figure to show')
    for param, settings in (tool.declared.params if tool.declared else {}).items():
        if not isinstance(settings, CompanyParam) and settings.default is None and (
                param not in entry.args):
            yield Problem("desk.yaml", f"{path}.as",
                          f'"{entry.id}" asks for {param} first; give it a `default`, or put it '
                          "in the `args`")


def _home(config: Config, metrics: Collection[str] | None) -> Iterator[Problem]:
    """The figures of the start page: each has to be there without anybody filling in a field."""
    assert config.desk
    home = config.desk.home
    if home is None:
        return
    buttons = {action.id: action for _, place, action in config.desk.actions()
               if place is not None}
    for i, name in enumerate(home.figures):
        path = f"home.figures[{i}]"
        if name not in buttons:
            yield Problem("desk.yaml", path, _unknown("button in the sections", name, set(buttons)))
            continue
        action = buttons[name]
        tool = config.tools.get(action.tool)
        if tool is None or not tool.totals:
            yield Problem("desk.yaml", path, f'the tool "{action.tool}" has no `totals`, so there '
                                             "is no figure to show")
            continue
        for param, settings in tool.params.items():
            optional = settings.optional if isinstance(settings, CompanyParam) else (
                settings.default is not None)
            if not optional and param not in action.args:
                yield Problem("desk.yaml", path, f'"{name}" asks for {param} first; give it a '
                                                 "`default`, or put it in the `args` of the button")
    if home.lead and metrics is not None and home.lead not in metrics:
        yield Problem("desk.yaml", "home.lead",
                      f"it needs the metric {home.lead}, which is not declared")
    if home.lead_list and home.lead is None:
        yield Problem("desk.yaml", "home.lead_list", "it goes with `lead`")
    if home.lead_list and home.lead_list not in buttons:
        yield Problem("desk.yaml", "home.lead_list",
                      _unknown("button in the sections", home.lead_list, set(buttons)))


def _pages(config: Config, built_in: Mapping[str, Tool[Any]]) -> Iterator[Problem]:
    """The panels of the departments: each names a button, which nobody has to fill in first."""
    assert config.desk
    buttons = {action.id: action for _, place, action in config.desk.actions()
               if place is not None}
    for i, section in enumerate(config.desk.sections):
        own = {b if isinstance(b, str) else b.tool for b in section.actions}
        for j, part in enumerate(section.page):
            path = f"sections[{i}].page[{j}]"
            if part == "search":
                if "search_documents" not in buttons:
                    yield Problem("desk.yaml", path, "needs the button search_documents in one of "
                                                     "the sections")
            elif part == "findings":
                if not own.intersection(CHECKS.values()):
                    yield Problem("desk.yaml", path, "has nothing to show: none of the actions of "
                                                     "this department is one of these: "
                                                     f"{', '.join(CHECKS.values())}")
            elif isinstance(part, Panel):
                if part.title:
                    yield from _titles(config, "desk.yaml", f"{path}.title", part.title)
                if part.show not in buttons:
                    yield Problem("desk.yaml", f"{path}.show",
                                  _unknown("button in the sections", part.show, set(buttons)))
                elif tool := _tool_of(config, buttons[part.show], built_in):
                    yield from _panel(path, part, buttons[part.show], tool)


def _tool_of(config: Config, action: Action, built_in: Mapping[str, Tool[Any]]) -> Tool[Any] | None:
    """None: it is unknown or cannot be read, which was said."""
    from ..tools import declared

    if own := config.tools.get(action.tool):
        return declared.tool(own) if _readable(own.sql) else None
    return built_in.get(action.tool)


def _panel(path: str, part: Panel, action: Action, tool: Tool[Any]) -> Iterator[Problem]:
    from ..tools.desk import asked_first
    from ..tools.sql_check import returned

    sums = tool.declared.totals if tool.declared else []
    if part.as_ == "figure" and not sums:
        yield Problem("desk.yaml", f"{path}.as", f'the tool "{action.tool}" has no `totals`, so '
                                                 "there is no figure to show")
    elif part.as_ == "chart" and tool.table != "months":
        yield Problem("desk.yaml", f"{path}.as",
                      f'"{action.tool}" has no months to draw; a chart is for spend_by_whole_month '
                      "or revenue_by_whole_month")
    elif part.as_ == "ranking" and not (
            sums and "company" in (returned(tool.declared.sql) or ["company"]) if tool.declared
            else tool.table == "companies"):
        yield Problem("desk.yaml", f"{path}.as",
                      f'"{action.tool}" does not rank companies; a ranking is for top_suppliers, '
                      "top_customers, or a tool with `totals` that returns `company`")
    for name in asked_first(action, tool):
        yield Problem("desk.yaml", f"{path}.show",
                      f'"{part.show}" asks for {name} first; put it in the `args` of the button')


def _readable(sql: str) -> bool:
    from ..tools.sql_check import problems

    return not any(level == "error" for level, _ in problems(sql, None, ()))


def _own_titles(config: Config, name: str, fixed: set[str]) -> Iterator[Problem]:
    """The titles in the file of a tool that is a button."""
    tool, file = config.tools[name], f"tools/{name}.yaml"
    if tool.title:
        yield from _titles(config, file, "title", tool.title)
    for column, titles in tool.columns.items():
        yield from _titles(config, file, f"columns.{column}", titles)
    for param, settings in tool.params.items():
        path = f"params.{param}.title"
        if settings.title:
            yield from _titles(config, file, path, settings.title)
        elif settings.type != "company" and param not in fixed:
            yield Problem(file, path, "is required, because a button shows a field for it")


def _titles(config: Config, file: str, path: str, titles: Mapping[str, str]) -> Iterator[Problem]:
    wanted = config.company.languages if config.company else []
    if missing := [language for language in wanted if language not in titles]:
        yield Problem(file, path, f"is missing in: {', '.join(missing)}")
