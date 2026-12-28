"""Checks between the files of one config folder."""

from __future__ import annotations

from collections.abc import Iterable, Iterator

from ..db.canonical import ENTITIES, MEASURES, Field
from ..demo import SOURCE as DEMO
from .connectors import (
    ConnectorBase,
    EinvoiceConnector,
    EntityMapping,
    FieldSource,
    MappedConnector,
    TransformStep,
)
from .errors import Problem, suggestion
from .loader import Config
from .metrics import Metric

#: The metrics that built-in tools read: the direction of their invoices, and those tools.
BUILT_ON = {
    "supplier_spend": ("received", ("supplier_spend", "top_suppliers", "spend_trend")),
    "customer_revenue": ("issued", ("customer_revenue", "top_customers")),
}
RESERVED = ("open_invoices",)


def crosscheck(config: Config, connectors: set[str], tools: set[str]) -> list[Problem]:
    """``connectors`` and ``tools`` are the names of all files, invalid ones included, so that
    one mistake in a file is not reported again wherever the file is named."""
    # Imported here: the tools are built on the config models.
    from ..tools import NAMES

    return [
        *_mappings(config),
        *_references(config, connectors),
        *_orders(config),
        *_metrics(config),
        *_identity(config, connectors),
        *_providers(config),
        *_languages(config),
        *_roles(config, tools | NAMES),
        *_tools(config, NAMES),
        *_instructions(config, tools | NAMES),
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


def _tools(config: Config, built_in: frozenset[str]) -> Iterator[Problem]:
    # Imported here: only a folder with tools needs the SQL parser.
    from ..metrics.views import OPEN_AMOUNTS, OPEN_INVOICES, view
    from ..tools.sql_check import problems

    metrics = config.metrics.root if config.metrics else None
    views = None if metrics is None else {*map(view, metrics), OPEN_INVOICES}
    amounts = OPEN_AMOUNTS.union(*(metric.measures for metric in (metrics or {}).values()))
    for name, tool in config.tools.items():
        file = f"tools/{name}.yaml"
        if name in built_in:
            yield Problem(file, "name", "there is a built-in tool with this name; choose another")
        for level, message in problems(tool.sql, views, amounts):
            yield Problem(file, "sql", message, level)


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
            yield Problem("instructions.yaml", path, _unknown("tool", name, tools))
