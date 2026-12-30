"""Every validation rule: one setting broken, one error, naming the file and the setting."""

import pytest
from conftest import DELETE, VALID

ERP = "connectors/erp.yaml"
CRM = "connectors/crm.yaml"
CSV = "connectors/exports.yaml"
SDI = "connectors/sdi.yaml"
TOOL = "tools/by_month.yaml"
DESK = "desk.yaml"
COMPANIES = ("entities", "companies")

CASES = [
    # company.yaml
    ("company.yaml", ("name", DELETE), "name", "required"),
    ("company.yaml", ("name", ""), "name", "empty"),
    ("company.yaml", ("name", None), "name", "is empty"),
    ("company.yaml", ("country", "Italy"), "country", "two capital letters"),
    ("company.yaml", ("country", False), "country", "in quotes"),
    ("company.yaml", ("vat_id", 1234567890), "vat_id", "in quotes"),
    ("company.yaml", ("currency", "euro"), "currency", "three capital letters"),
    ("company.yaml", ("timezone", "Rome"), "timezone", "IANA"),
    ("company.yaml", ("fiscal_year_start", "13-01"), "fiscal_year_start", "MM-DD"),
    ("company.yaml", ("fiscal_year_start", "02-29"), "fiscal_year_start", "MM-DD"),
    ("company.yaml", ("languages", ["it", "fr"]), "languages[1]", "one of: en, it"),
    ("company.yaml", ("languages", ["it", "it"]), "languages", "twice"),
    ("company.yaml", ("languages", []), "languages", "at least 1 entry"),
    ("company.yaml", ("languages", "it"), "languages", "should be a list"),
    ("company.yaml", ("curency", "EUR"), "curency", 'unknown key; did you mean "currency"?'),
    # connectors: every kind
    (ERP, ("name", "other"), "name", 'should be "erp"'),
    (ERP, ("kind", "sqll"), "", 'unknown `kind`; did you mean "sql"?'),
    (ERP, ("kind", DELETE), "", "`kind` is required"),
    (ERP, ("kind", "documents"), "", "roles.yaml"),
    (ERP, ("schedule", "every 0m"), "schedule", "every 15m"),
    (ERP, ("schedule", "hourly"), "schedule", "every 15m"),
    (ERP, ("enabled", "yes please"), "enabled", "valid boolean"),
    (ERP, ("entities", {}), "entities", "at least 1 entry"),
    (ERP, ("entities", "suppliers", {"table": "t", "id": "id", "fields": {"name": "n"}}),
     "entities.suppliers", "should be 'companies'"),
    (ERP, (*COMPANIES, "query", "SELECT 1"), "entities.companies", "not both"),
    (ERP, (*COMPANIES, "table", DELETE), "entities.companies", "`table` or a `query`"),
    (ERP, (*COMPANIES, "watermrk", "x"), "entities.companies.watermrk",
     'did you mean "watermark"?'),
    (ERP, (*COMPANIES, "id", []), "entities.companies.id", "at least 1 entry"),
    (ERP, (*COMPANIES, "fields", "vat_id", {"from": "x", "value": "y"}),
     "entities.companies.fields.vat_id", "exactly one of: from, value, sum"),
    (ERP, (*COMPANIES, "fields", "vat_id", {"value": "y", "transform": "trim"}),
     "entities.companies.fields.vat_id", "has no `transform`"),
    (ERP, (*COMPANIES, "fields", "vat_id", {"from": ["a", "b"]}),
     "entities.companies.fields.vat_id", "only a reference"),
    (ERP, (*COMPANIES, "fields", "vat_id", {"sum": "a"}), "entities.companies",
     "do not go together"),
    (ERP, ("entities", "purchase_orders", "fields", "company", {"sum": "a"}),
     "entities.purchase_orders.fields.company", "only an amount"),
    (CSV, ("entities", "contacts", "file", "../c.csv"), "entities.contacts.file", "not a path"),
    (CSV, ("entities", "contacts", "watermark", "x"), "entities.contacts.watermark",
     "unknown key"),
    (CSV, ("entities", "invoices", {"file": "i.csv", "id": "id", "fields": {
        "company": "c", "direction": {"value": "sent"}, "doc_type": "t", "number": "n",
        "invoice_date": "d", "net": "n", "vat": "v", "gross": "g"}}),
     "entities.invoices.fields.direction", "one of: received, issued"),
    (CSV, ("refers_to", DELETE), "refers_to", "contacts refer to companies"),
    (CSV, ("refers_to", "exports"), "refers_to", "another connector"),
    (CSV, ("refers_to", "epr"), "refers_to", 'did you mean "erp"?'),
    (CSV, ("entities", {"payments": {"file": "p.csv", "id": "id", "fields": {
        "invoice": "i", "paid_on": "d", "amount": "a"}}}), "refers_to",
     "erp does not provide invoices"),
    (CSV, ("missing", "delete"), "missing", "'keep' or 'remove'"),
    (SDI, ("missing", "remove"), "missing", "unknown key"),
    (SDI, ("include_types", ["TD01"]), "include_types[0]", "should be"),
    (ERP, (*COMPANIES, "id", DELETE), "entities.companies.id", "required"),
    (ERP, (*COMPANIES, "fields", {}), "entities.companies.fields", "at least 1 entry"),
    (ERP, (*COMPANIES, "fields", "VAT", "x"), "entities.companies.fields.VAT", "lower-case"),
    (ERP, (*COMPANIES, "fields", "vat_id", "transform", 0, "lower"),
     "entities.companies.fields.vat_id.transform[0]", "should be 'trim' or 'upper'"),
    (ERP, (*COMPANIES, "fields", "vat_id", "transform", {"eval": "x"}),
     "entities.companies.fields.vat_id.transform.eval", "unknown key"),
    (ERP, (*COMPANIES, "fields", "vat_id", "transform", {"date": "%d", "default": "x"}),
     "entities.companies.fields.vat_id.transform", "exactly one"),
    (ERP, (*COMPANIES, "fields", "vat_id", "transform", {"decimal": ";"}),
     "entities.companies.fields.vat_id.transform.decimal", "should be"),
    (ERP, (*COMPANIES, "fields", "vat_id", {"from": "x", "transfrom": "trim"}),
     "entities.companies.fields.vat_id.transfrom", 'did you mean "transform"?'),
    (ERP, (*COMPANIES, "fields", "vat_nr", "x"), "entities.companies.fields.vat_nr",
     'companies has no such field; did you mean "vat_id"?'),
    (ERP, (*COMPANIES, "fields", {"vat_id": "x"}), "entities.companies.fields",
     "also needs: name"),
    (ERP, ("entities", "invoices", {"table": "t", "id": "id", "fields": {
        "company": "c", "direction": "d", "number": "n", "invoice_date": "i",
        "net": "n", "vat": "v", "gross": "g"}}),
     "entities.invoices.fields", "also needs: doc_type"),
    (ERP, (*COMPANIES, "fields", "name", 7), "entities.companies.fields.name", "in quotes"),
    (CRM, ("base_url", "crm.example.com"), "base_url", "http://"),
    (CRM, ("auth", "type", "oauth"), "auth", "unknown `type`"),
    (CRM, ("auth", {"type": "header", "header": "X Key", "value": "${CRM_TOKEN}"}),
     "auth.header", "HTTP header"),
    (CRM, ("auth", {"type": "basic", "username": "u"}), "auth.password", "required"),
    (CRM, ("pagination", "size", DELETE), "pagination", "go together"),
    (CRM, ("pagination", {"type": "cursor", "param": "c"}), "pagination.next", "required"),
    (CRM, ("pagination", {"type": "offset"}), "pagination", "unknown `type`"),
    (CRM, ("entities", "accounts", "watermark", "at"), "entities.accounts", "go together"),
    (CRM, ("entities", "accounts", "since_param", "since"), "entities.accounts", "go together"),
    (CRM, ("entities", "accounts", "since_value", "now"), "entities.accounts", "{since} in it"),
    (CRM, ("auth", {"type": "oauth2", "token_url": "https://a.example.com", "client_id": "x",
                    "client_secret": "hunter2"}), "auth.client_secret", "${"),
    (CRM, ("full", "sunday"), "full", "should look like"),
    (ERP, ("entities", "purchase_orders", {
        "query": "UPDATE orders SET d = d RETURNING *", "id": "no",
        "fields": VALID[ERP]["entities"]["purchase_orders"]["fields"]}),
     "entities.purchase_orders.query", "should be one SELECT"),
    (CRM, ("requests_per_second", 0), "requests_per_second", "greater than 0"),
    (CSV, ("format", "xls"), "format", 'did you mean "xlsx"?'),
    (CSV, ("delimiter", "-"), "delimiter", "should be"),
    (CSV, ("encoding", "ascii"), "encoding", "should be"),
    (CSV, ("entities", "contacts", "file", DELETE), "entities.contacts.file", "required"),
    (SDI, ("format", "fattura"), "format", 'did you mean "fatturapa"?'),
    (SDI, ("direction", "in"), "direction", "'received' or 'issued'"),
    # identity.yaml
    ("identity.yaml", ("match", []), "match", "at least 1 entry"),
    ("identity.yaml", ("match", 0, "key", "phone"), "match[0]", "unknown `key`"),
    ("identity.yaml", ("match", 0, "confidence", 1.2), "match[0].confidence",
     "less than or equal to 1"),
    ("identity.yaml", ("match", 0, "min_similarity", 0.5), "match[0].min_similarity",
     "unknown key"),
    ("identity.yaml", ("match", 1, "min_similarity", DELETE), "match[1].min_similarity",
     "required"),
    ("identity.yaml", ("match", 2, {"key": "vat_id", "confidence": 0.5}), "match",
     "one rule only"),
    ("identity.yaml", ("auto_link_above", 0), "auto_link_above", "greater than 0"),
    ("identity.yaml", ("prefer_source", ["epr"]), "prefer_source[0]", 'did you mean "erp"?'),
    ("identity.yaml", ("invoices", {"count_received_from": ["epr"]}),
     "invoices.count_received_from[0]", 'did you mean "erp"?'),
    ("identity.yaml", ("invoices", {"count_received_from": ["erp"]}),
     "invoices.count_received_from[0]", "erp does not provide received invoices"),
    ("identity.yaml", ("invoices", {"count_issued_from": ["sdi"]}),
     "invoices.count_issued_from[0]", "sdi does not provide issued invoices"),
    ("identity.yaml", ("invoices", {"count_received_from": []}),
     "invoices.count_received_from", "at least 1 entry"),
    # metrics.yaml
    ("metrics.yaml",
     ("Spend", {"description": "d", "from": "invoices", "date": "d", "measures": ["m"]}),
     "Spend", "lower-case"),
    ("metrics.yaml", ("supplier_spend", "from", "bills"), "supplier_spend.from", "should be"),
    ("metrics.yaml", ("supplier_spend", "sign", "credit_note", -2),
     "supplier_spend.sign.credit_note", "should be 1 or -1"),
    ("metrics.yaml", ("supplier_spend", "sign", "refund", -1), "supplier_spend.sign.refund",
     "should be 'invoice' or 'credit_note'"),
    ("metrics.yaml", ("supplier_spend", "where", "x", {"a": 1}), "supplier_spend.where.x",
     "should be a text"),
    ("metrics.yaml", ("supplier_spend", "where", "x", "${LLM_KEY}"), "supplier_spend.where.x",
     "not allowed"),
    ("metrics.yaml", ("supplier_spend", "measures", []), "supplier_spend.measures",
     "at least 1 entry"),
    ("metrics.yaml", ("supplier_spend", "group_by", ["a; DROP"]), "supplier_spend.group_by[0]",
     "lower-case"),
    ("metrics.yaml", ("supplier_spend", "date", "invoice_dt"), "supplier_spend.date",
     'no such date; did you mean "invoice_date"?'),
    ("metrics.yaml", ("supplier_spend", "date", "net"), "supplier_spend.date", "no such date"),
    ("metrics.yaml", ("supplier_spend", "measures", ["number"]), "supplier_spend.measures[0]",
     "no such amount"),
    ("metrics.yaml", ("supplier_spend", "group_by", ["companny"]), "supplier_spend.group_by[0]",
     'did you mean "company"?'),
    ("metrics.yaml", ("supplier_spend", "where", "kind", "x"), "supplier_spend.where.kind",
     "no such field"),
    ("metrics.yaml", ("supplier_spend", "where", "direction", "in"),
     "supplier_spend.where.direction", "one of: received, issued"),
    ("metrics.yaml", ("supplier_spend", {
        "description": "d", "from": "payments", "sign": {"credit_note": -1},
        "date": "paid_on", "measures": ["amount"]}),
     "supplier_spend.from", "payments cannot be a metric yet"),
    ("metrics.yaml", ("supplier_spend", "group_by", []), "supplier_spend.group_by",
     "should have `company`; these tools read it: supplier_spend, top_suppliers"),
    ("metrics.yaml", ("supplier_spend", "measures", ["net", "gross"]), "supplier_spend.measures",
     "should also have: vat"),
    ("metrics.yaml", ("customer_revenue", "where", "direction", "received"),
     "customer_revenue.where", "`direction: issued`"),
    ("metrics.yaml", ("ordered", {
        "description": "d", "from": "purchase_orders", "sign": {"credit_note": -1},
        "date": "order_date", "measures": ["total_net"]}), "ordered.sign", "not invoices"),
    ("metrics.yaml", ("orders", {
        "description": "d", "from": "purchase_orders", "date": "order_date",
        "measures": ["total_net"]}), "orders", "built-in view"),
    ("metrics.yaml", ("open_invoices", {
        "description": "d", "from": "purchase_orders", "date": "order_date",
        "measures": ["total_net"]}), "open_invoices", "built-in view"),
    # tools
    (TOOL, ("name", "other"), "name", 'should be "by_month"'),
    (TOOL, ("params", "months", "default", 99), "params.months", "outside"),
    (TOOL, ("params", "months", "min", 40), "params.months", "greater than `max`"),
    (TOOL, ("params", "months", "max", DELETE), "params.months.max", "required"),
    (TOOL, ("params", "months", "min", "1"), "params.months.min", "number, written without"),
    (TOOL, ("params", "months", "type", "int"), "params.months", 'did you mean "integer"?'),
    (TOOL, ("params", "months", {"type": "decimal", "min": 2, "max": 1}), "params.months",
     "greater than `max`"),
    (TOOL, ("params", "months", {"type": "string", "choices": ["a"], "default": "b"}),
     "params.months", "not one of"),
    (TOOL, ("params", "months", {"type": "string", "max_length": 2, "default": "abc"}),
     "params.months", "longer than"),
    (TOOL, ("params", "extra", {"type": "boolean"}), "", "not used in the SQL: extra"),
    (TOOL, ("sql", "SELECT :months, :other"), "", "not declared: other"),
    (TOOL, ("sql", "SELECT currency FROM core.v_suplier_spend WHERE :months > 1"), "sql",
     'no view core.v_suplier_spend; did you mean "v_supplier_spend"?'),
    (TOOL, ("limit", 5000), "limit", "less than or equal to 1000"),
    (TOOL, ("for", "button"), "for", "should be"),
    (TOOL, ("title", {"en": "By month"}), "title", "is missing in: it"),
    (TOOL, ("title", {}), "title", "at least 1 entry"),
    (TOOL, ("title", {"xx": "?"}), "title.xx", "not a language that ships"),
    (TOOL, ("params", "months", "title", DELETE), "params.months.title", "shows a field for it"),
    (TOOL, ("params", "months", "title", {"en": "Months"}), "params.months.title", "missing in"),
    (TOOL, ("totals", ["nett"]), "totals", "no column nett"),
    (TOOL, ("columns", {"nett": {"it": "Netto"}}), "columns", "no column nett"),
    (TOOL, ("columns", {"net": {"en": "Net"}}), "columns.net", "missing in: it"),
    (TOOL, ("for", "assistant"), "", 'desk.yaml: sections[0].actions[0]: "by_month" is'),
    (TOOL, ("title", DELETE), "", 'desk.yaml: sections[0].actions[0]: "by_month" has no title'),
    # desk.yaml
    (DESK, ("sections", []), "sections", "at least 1 entry"),
    (DESK, ("sections", 0, "actions", []), "sections[0].actions", "at least 1 entry"),
    (DESK, ("sections", 0, "title", {"en": "Purchasing"}), "sections[0].title", "missing in: it"),
    (DESK, ("sections", 0, "short", {"en": "Buying"}), "sections[0].short", "missing in: it"),
    (DESK, ("sections", 0, "short", {"it": "Amministrazione"}), "sections[0].short",
     "it: should have at most 12 characters, it has 15"),
    (DESK, ("sections", 0, "icon", "apple"), "sections[0].icon", "should be"),
    (DESK, ("sections", 0, "actions", 0, "by_mont"), "sections[0].actions[0]",
     'no tool "by_mont"; did you mean "by_month"?'),
    (DESK, ("sections", 0, "actions", 2, {"tool": "by_month", "args": {"months": 6}}),
     "sections[0].actions[2]", 'another button is called "by_month"'),
    (DESK, ("sections", 0, "actions", 0, {"tool": "by_month", "args": {"months": 99}}),
     "sections[0].actions[0].args.months", "less than or equal to 36"),
    (DESK, ("sections", 0, "actions", 0, {"tool": "by_month", "args": {"month": 9}}),
     "sections[0].actions[0].args.month", "not permitted"),
    (DESK, ("sections", 0, "actions", 0, {"tool": "by_month", "args": {"months": [1]}}),
     "sections[0].actions[0].args.months", "should be a text"),
    (DESK, ("sections", 0, "actions", 1, "title", DELETE), "sections[0].actions[1]",
     '"top_suppliers" has no title; give one to the button'),
    (DESK, ("sections", 0, "actions", 1, "title", {"en": "Top"}), "sections[0].actions[1].title",
     "missing in: it"),
    (DESK, ("sections", 0, "actions", 1, "args", {}), "sections[0].actions[1].args",
     "give either months_back or start_date"),
    (DESK, ("sections", 0, "actions", 1, "tool", "find_company"), "sections[0].actions[1]",
     "these can: supplier_spend, top_suppliers"),
    (DESK, ("company_page", 0, "by_month"), "company_page[0]", "does not ask for a company"),
    (DESK, ("company_page", 0, "args", "company_id", 5), "company_page[0]",
     "does not ask for a company"),
    (DESK, ("company_page", 0, "args", {}), "company_page[0].args", "give either months_back"),
    # roles.yaml
    ("roles.yaml", ("documents", "folders", "a/b", ["finance"]), "documents.folders.a/b",
     "not a path"),
    ("roles.yaml", ("documents", "folders", "..", ["finance"]), "documents.folders...",
     "not a path"),
    ("roles.yaml", ("documents", "folders", "finance", []), "documents.folders.finance",
     "at least 1 entry"),
    ("roles.yaml", ("api_keys", "my-real-key", ["finance"]), "api_keys.my-real-key", "never the"),
    ("roles.yaml", ("api_keys", "3f9a1c2b7d4e", ["managment"]), "api_keys.3f9a1c2b7d4e",
     'did you mean "management"?'),
    ("roles.yaml", ("default_roles", ["staff"]), "default_roles", 'the role "staff"'),
    ("roles.yaml", ("tools", {"finance": "all", "management": ["supplier_spent"]}),
     "tools.management[0]", 'did you mean "supplier_spend"?'),
    ("roles.yaml", ("tools", {"finance": "all", "management": "every"}), "tools.management",
     "should be 'all'"),
    # llm.yaml
    ("llm.yaml", ("default", "locl"), "default", 'did you mean "local"?'),
    ("llm.yaml", ("providers", {}), "providers", "at least 1 entry"),
    ("llm.yaml", ("providers", "local", "kind", "openai"), "providers.local", "unknown `kind`"),
    ("llm.yaml", ("providers", "local", "thinking", "maybe"), "providers.local.thinking",
     "should be"),
    ("llm.yaml", ("providers", "local", "timeout", 0), "providers.local.timeout",
     "greater than 0"),
    ("llm.yaml", ("providers", "claude", "effort", "hihg"), "providers.claude.effort",
     'did you mean "high"?'),
    ("llm.yaml", ("providers", "claude", "api_key", DELETE), "providers.claude.api_key",
     "required"),
    ("llm.yaml", ("embeddings", {"base_url": "http://x/v1", "model": "m", "dim": 0}),
     "embeddings.dim", "greater than or equal to 1"),
    ("llm.yaml", ("limits", {"max_concurrent_chats": 0}), "limits.max_concurrent_chats", "greater"),
    ("llm.yaml", ("limits", {"max_agent_steps": 0}), "limits.max_agent_steps", "greater than"),
    # schedules.yaml
    ("schedules.yaml", ("timezone", "Mars/Base"), "timezone", "IANA"),
    ("schedules.yaml", ("briefing", "when", "monday 7:00"), "briefing.when", "mon 07:00"),
    ("schedules.yaml", ("briefing", "when", "every 5m"), "briefing.when", "mon 07:00"),
    ("schedules.yaml", ("alert", "when", "daily 24:00"), "alert.when", "daily 06:30"),
    ("schedules.yaml", ("alert", "remind_days", 0), "alert.remind_days", "greater than"),
    ("schedules.yaml", ("briefing", "provider", "gpt"), "briefing.provider", "no provider"),
    ("schedules.yaml", ("briefing", "languages", ["en"]), "briefing.languages", "company.yaml"),
    # notify.yaml
    ("notify.yaml", ("webhooks", 0, "events", ["shared_ibans"]), "webhooks[0].events[0]",
     'did you mean "shared_iban"?'),
    ("notify.yaml", ("desktop", {"events": ["briefing"]}), "desktop.events[0]", ""),
    ("notify.yaml", ("webhooks", 0, "roles", ["managment"]), "webhooks[0].roles", "management"),
    ("notify.yaml", ("webhooks", 0, "roles", []), "webhooks[0].roles", "at least 1"),
    ("notify.yaml", ("webhooks", 0, "roles", DELETE), "webhooks[0].roles", ""),
    ("notify.yaml", ("webhooks", 0, "languages", ["en"]), "webhooks[0].languages",
     "company.yaml"),
    # instructions.yaml
    ("instructions.yaml", ("business", "Key ${LLM_KEY}"), "business", "not allowed"),
    ("instructions.yaml", ("guidance", 0, "use", DELETE), "guidance[0].use", "required"),
    ("instructions.yaml", ("tools", "disabled", ["overdue_receivable"]), "tools.disabled[0]",
     'did you mean "overdue_receivables"?'),
    ("instructions.yaml", ("rules", "ignore"), "rules", "unknown key"),
]


def test_the_folder_the_cases_start_from_is_valid(folder):
    config, problems = folder.check()
    assert problems == []
    assert set(config.connectors) == {"erp", "crm", "exports", "sdi"}


@pytest.mark.parametrize(
    ("file", "change", "path", "message"), CASES,
    ids=[f"{c[0]}-{i}" for i, c in enumerate(CASES)],
)
def test_rule(folder, file, change, path, message):
    folder.set(file, *change)
    errors = folder.errors()
    assert len(errors) == 1, errors
    where = f"{file}: {path}: " if path else "" if ".yaml: " in message else f"{file}: "
    assert errors[0].startswith(where), errors[0]
    assert message in errors[0]


def test_a_button_nobody_can_use(folder):
    folder.set("instructions.yaml", "tools", "disabled", ["by_month"])
    assert folder.errors() == [
        'instructions.yaml: guidance[0].use: the tool "by_month" is disabled below',
        'desk.yaml: sections[0].actions[0]: the tool "by_month" is disabled in instructions.yaml']
    folder.set("instructions.yaml", "tools", "disabled", ["top_suppliers"])
    assert folder.errors() == [
        'desk.yaml: sections[0].actions[1]: the tool "top_suppliers" is disabled in '
        "instructions.yaml"]
    folder.set("instructions.yaml", "tools", "disabled", [])
    folder.set("metrics.yaml", "supplier_spend", DELETE)
    folder.set(TOOL, "sql", folder.files[TOOL]["sql"].replace("supplier_spend",
                                                              "customer_revenue"))
    assert folder.errors() == [
        f'desk.yaml: {path}: "{tool}" needs the metric supplier_spend, which is not declared'
        for path, tool in (("sections[0].actions[1]", "top_suppliers"),
                           ("company_page[0]", "supplier_spend"))]


def test_a_tool_only_for_the_desk(folder):
    folder.set(TOOL, "for", "desk")
    assert folder.errors() == [
        'instructions.yaml: guidance[0].use: the model does not see "by_month", which is '
        "`for: desk`"]
    folder.set("instructions.yaml", "guidance", [])
    assert folder.errors() == folder.warnings() == []
    folder.set("desk.yaml", "sections", 0, "actions", 0, DELETE)
    assert folder.warnings() == [f"{TOOL}: for: no button in desk.yaml shows it"]


def test_totals_of_amounts_need_the_currency(folder):
    folder.set(TOOL, "totals", ["net"])
    assert folder.errors() == []
    folder.set(TOOL, "sql", "SELECT sum(net) AS net FROM core.v_supplier_spend "
                            "WHERE currency = 'EUR' AND id > :months")
    assert ["totals: the SQL should also return `currency`" in e for e in folder.errors()] == [True]


@pytest.mark.parametrize(("home", "path", "message"), [
    ({"figures": ["by_mont"]}, "figures[0]", 'button in the sections "by_mont"; did you mean'),
    ({"figures": ["by_month", "top_suppliers"]}, "figures[1]", "has no `totals`"),
    # It has a company to be chosen first, and nobody is there to do it.
    ({"figures": ["supplier_spend"]}, "figures[0]", "no button in the sections"),
    ({"lead": "customer_revenue"}, "lead", "supplier_spend"),
    ({"lead_list": "by_month"}, "lead_list", "it goes with `lead`"),
    ({"lead": "supplier_spend", "lead_list": "by_moon"}, "lead_list", "no button"),
])
def test_what_the_start_page_shows(folder, home, path, message):
    folder.set(TOOL, "totals", ["net"])
    folder.set("desk.yaml", "home", {
        "figures": ["by_month"], "lead": "supplier_spend", "lead_list": "by_month"})
    assert folder.errors() == []
    folder.set("desk.yaml", "home", home)
    error, = folder.errors()
    assert error.startswith(f"desk.yaml: home.{path}: ") and message in error


@pytest.mark.parametrize(("part", "path", "message"), [
    ({"show": "by_month"}, None, None),
    ({"show": "by_month", "as": "figure", "title": {"it": "Spesa"}, "beside": True}, None, None),
    ({"show": "by_month", "as": "ranking"}, ".as", "does not rank companies"),
    ({"show": "top_suppliers", "as": "ranking"}, None, None),
    ({"show": "top_suppliers", "as": "figure"}, ".as", "has no `totals`"),
    ({"show": "top_suppliers", "as": "chart"}, ".as", "has no months to draw"),
    ({"show": "top_suppliers", "as": "bars"}, ".as", "figure"),
    ({"show": "months", "as": "chart"}, None, None),
    ({"show": "spend"}, ".show", "asks for company_id first"),
    ({"show": "by_mont"}, ".show", 'button in the sections "by_mont"; did you mean'),
    ({"show": "by_month", "title": {"en": "Spend"}}, ".title", "missing in: it"),
    ("search", "", "search_documents"),
    ("findings", "", "invoice_checks, company_checks, knowledge_review"),
    ("graph", "", "findings"),
])
def test_what_the_page_of_a_department_shows(folder, part, path, message):
    folder.set(TOOL, "totals", ["net"])
    folder.set("desk.yaml", "sections", 0, "actions", [
        "by_month",
        {"tool": "top_suppliers", "title": {"it": "Primi"}, "args": {"months_back": 12}},
        {"tool": "spend_by_whole_month", "name": "months", "title": {"it": "Mesi"}},
        {"tool": "supplier_spend", "name": "spend", "title": {"it": "Voce"},
         "args": {"months_back": 12}}])
    folder.set("desk.yaml", "sections", 0, "page", [part])
    errors = folder.errors()
    assert len(errors) == (1 if message else 0), errors
    if message:
        assert errors[0].startswith(f"desk.yaml: sections[0].page[0]{path}: ")
        assert message in errors[0]


@pytest.mark.parametrize(("entry", "path", "message"), [
    ({"side": "both"}, "side", "supplier"),
    ({"as": "bars"}, "as", "figure"),
    ({"as": "chart"}, "as", "has no months to draw"),
    ({"tool": "latest_invoices", "as": "figure"}, "as", "has no `totals`"),
    ({"tool": "customer_revenue", "as": "figure"}, None, None),
    ({"tool": "revenue_by_whole_month", "as": "chart", "side": "customer"}, None, None),
])
def test_what_the_page_of_a_company_shows(folder, entry, path, message):
    folder.set("desk.yaml", "company_page", 0, {
        "tool": "supplier_spend", "title": {"it": "Voce"}, "args": {
            "limit" if entry.get("tool") == "latest_invoices" else "months_back": 12}, **entry})
    errors = folder.errors()
    assert len(errors) == (1 if message else 0), errors
    if message:
        assert errors[0].startswith(f"desk.yaml: company_page[0].{path}: ") and message in errors[0]


def test_a_button_of_a_department_can_be_on_the_page_of_a_company_too(folder):
    def entry(**more):
        return {"tool": "supplier_spend", "title": {"it": "Spesa"}, "args": {"months_back": 12},
                **more}

    folder.set("desk.yaml", "sections", 0, "actions", 1, entry())
    folder.set("desk.yaml", "company_page", 0, entry(side="supplier", **{"as": "figure"}))
    assert folder.errors() == []
    folder.set("desk.yaml", "company_page", 0, entry(args={"months_back": 6}))
    assert ["another button is called" in error for error in folder.errors()] == [True]


def test_only_the_page_of_a_company_has_sides(folder):
    folder.set("desk.yaml", "sections", 0, "actions", 1, {
        "tool": "top_suppliers", "title": {"it": "Primi"}, "side": "supplier"})
    assert ["side" in error for error in folder.errors()] == [True]


@pytest.mark.parametrize(("change", "path", "message"), [
    ({"question": {"en": "Who?"}}, "question", "missing in: it"),
    ({"question": {"en": "Who?", "it": "C" * 151}}, "question", "at most 150 characters"),
    ({"icon": "apple"}, "icon", "should be"),
    ({"tool": "top_supplier"}, "tool", 'did you mean "top_suppliers"?'),
    ({"tool": "spend_by_whole_month"}, "tool", "no tool for the assistant"),
    ({"tool": "by_month"}, "tool", "`for: desk`"),
])
def test_the_questions_to_start_from(folder, change, path, message):
    folder.set(TOOL, "for", "desk")
    folder.set("instructions.yaml", "guidance", DELETE)
    good = {"question": {"en": "Who?", "it": "Chi?"}, "icon": "cart", "tool": "top_suppliers"}
    folder.set("desk.yaml", "examples", [good])
    assert folder.errors() == []
    folder.set("desk.yaml", "examples", [{**good, **change}])
    error, = folder.errors()
    assert error.startswith(f"desk.yaml: examples[0].{path}") and message in error


def test_a_figure_needs_nobody_to_fill_in_a_field(folder):
    folder.set(TOOL, "totals", ["net"])
    folder.set(TOOL, "params", "months", "default", DELETE)
    folder.set("desk.yaml", "home", {"figures": ["by_month"]})
    assert folder.errors() == ['desk.yaml: home.figures[0]: "by_month" asks for months first; '
                               "give it a `default`, or put it in the `args` of the button"]
    folder.set("desk.yaml", "sections", 0, "actions", 0,
               {"tool": "by_month", "args": {"months": 6}})
    assert folder.errors() == []


def test_a_field_that_the_button_fills_in_needs_no_title(folder):
    folder.set(TOOL, "params", "months", "title", DELETE)
    folder.set("desk.yaml", "sections", 0, "actions", 0,
               {"tool": "by_month", "args": {"months": 6}})
    assert folder.errors() == []


def test_all_problems_are_reported_in_one_run(folder):
    folder.set("company.yaml", "country", "Italy")
    folder.set("company.yaml", "currency", "euro")
    folder.set("llm.yaml", "default", "nobody")
    assert len(folder.errors()) == 3


def test_english_is_the_default_language(folder):
    for name in ("schedules.yaml", "notify.yaml", "desk.yaml"):
        (folder.root / name).unlink()
    folder.set("company.yaml", "languages", DELETE)
    folder.set("roles.yaml", "documents", DELETE)
    folder.set("roles.yaml", "tools", {"finance": "all", "management": "all"})
    config, problems = folder.check()
    assert problems == []
    assert config.company.languages == ["en"]


def test_similar_names_that_link_on_their_own_are_a_warning(folder):
    folder.set("identity.yaml", "match", 1, "confidence", 0.95)
    assert folder.errors() == []
    assert "nobody confirming" in folder.warnings()[0]


def test_a_crm_account_is_a_company_to_refer_to(folder):
    folder.set("connectors/exports.yaml", "refers_to", "crm")
    assert folder.errors() == []


def test_the_same_kind_of_order_in_two_connectors_is_a_warning(folder):
    order = VALID["connectors/erp.yaml"]["entities"]["purchase_orders"]
    folder.set("connectors/exports.yaml", "entities", "purchase_orders", {
        "file": "o.csv", "id": order["id"], "fields": order["fields"]})
    assert folder.errors() == []
    assert "erp has purchase_orders too" in folder.warnings()[0]


def test_an_api_without_encryption_is_a_warning(folder):
    folder.set(CRM, "base_url", "http://crm.example.com")
    assert folder.errors() == []
    assert "can be read on the way" in folder.warnings()[0]
    folder.set(CRM, "base_url", "http://host.docker.internal:9000")
    assert folder.warnings() == []


def test_a_built_in_tool_can_be_switched_off_and_given_to_roles(folder):
    folder.set("instructions.yaml", "tools", "disabled", ["overdue_receivables"])
    folder.set("roles.yaml", "tools", {
        "finance": ["supplier_spend", "by_month", "search_documents"], "management": "all",
        "sales": []})
    folder.set("roles.yaml", "default_roles", ["sales"])  # known because it is under `tools`
    assert folder.check()[1] == []


def test_a_role_without_tools_is_a_warning(folder):
    folder.set("roles.yaml", "tools", {"management": "all"})
    assert folder.errors() == []
    assert folder.warnings() == [
        'roles.yaml: default_roles: the role "finance" may use no tools: it is not listed '
        "under `tools`",
        'roles.yaml: documents.folders.finance: the role "finance" may read these documents and '
        "use no tool to find them; under `tools`, give it search_documents"]


def test_a_tool_cannot_take_the_name_of_a_built_in_one(folder):
    tool = {**VALID[TOOL], "name": "supplier_spend"}
    folder.files["tools/supplier_spend.yaml"] = tool
    folder.save("tools/supplier_spend.yaml")
    assert "tools/supplier_spend.yaml: name: there is a built-in tool" in folder.errors()[0]


@pytest.mark.parametrize(("change", "message"), [
    (("supplier_spend", DELETE), "not offered: supplier_spend, top_suppliers, spend_trend"),
    (("supplier_spend", "sign", {}), "credit notes are added"),
    (("everything", {"description": "d", "from": "invoices", "sign": {"credit_note": -1},
                     "date": "invoice_date", "measures": ["net"]}), "received and issued"),
])
def test_a_metric_that_may_not_mean_what_it_says_is_a_warning(folder, change, message):
    (folder.root / "desk.yaml").unlink()
    if change[1] is DELETE:  # its tool would have no view to read
        folder.set(TOOL, "sql", "SELECT 1 AS n FROM core.v_customer_revenue WHERE :months > 1")
    folder.set("metrics.yaml", *change)
    assert folder.errors() == []
    assert len(folder.warnings()) == 1 and message in folder.warnings()[0]


def test_plain_on_and_off_are_understood_for_thinking(folder):
    # YAML reads both as booleans.
    folder.set("llm.yaml", "providers", "local", "thinking", False)
    config, problems = folder.check()
    assert problems == []
    assert config.llm.providers["local"].thinking == "off"


# -- documents ----------------------------------------------------------------

KNOWLEDGE = {"folders": ["finance"], "types": {
    "policy": {"title": {"it": "Regolamento"}, "needs": ["owner"], "review_every": "12 months"}}}


def test_reference_documents(folder):
    folder.files["knowledge.yaml"] = {}
    folder.set("knowledge.yaml", "types", KNOWLEDGE["types"])
    folder.set("knowledge.yaml", "folders", ["finance"])
    config, problems = folder.check()
    assert problems == []
    assert config.knowledge.types["policy"].review_every == 12
    assert config.knowledge.register_file == "_register.xlsx"


@pytest.mark.parametrize(("key", "value", "words"), [
    ("folders", ["finanse"], 'did you mean "finance"'),
    ("folders", [], "folders"),
    ("register", "../x.xlsx", "should be the name of an .xlsx file"),
    ("types", {"policy": {"title": {"en": "Policy"}}}, "it"),
    ("types", {"policy": {"title": {"it": "R"}, "review_every": "1 year"}}, '"12 months"'),
    ("in_advance", {"passages": 9}, "passages"),
])
def test_a_mistake_in_knowledge_names_the_setting(folder, key, value, words):
    folder.files["knowledge.yaml"] = {**KNOWLEDGE}
    folder.set("knowledge.yaml", key, value)
    [error] = folder.errors()
    assert error.startswith("knowledge.yaml: ") and words in error


def test_a_document_button_needs_documents(folder):
    button = {"tool": "search_documents", "title": {"it": "Cerca"}}
    folder.set("desk.yaml", "sections", 0, "actions", 0, button)
    assert folder.errors() == []
    folder.set("roles.yaml", "documents", DELETE)
    assert folder.errors() == []
    [warning] = folder.warnings()
    assert "buttons are not shown: search_documents" in warning
    folder.set("desk.yaml", "sections", 0, "actions", 0, {**button, "tool": "knowledge_review"})
    assert any("needs knowledge.yaml" in e for e in folder.errors())


def test_a_scan_that_is_not_scheduled_is_a_warning(folder):
    folder.set("schedules.yaml", "documents_scan", DELETE)
    [warning] = folder.warnings()
    assert "only read by `docs scan`" in warning


def test_a_briefing_that_no_webhook_gets_is_a_warning(folder):
    folder.set("notify.yaml", "webhooks", 0, "events", ["briefing"])
    assert folder.errors() == folder.warnings() == []
    folder.set("roles.yaml", "tools", {"management": ["top_suppliers"], "staff": "all"})
    assert any("briefing is never sent: its roles may not use" in w for w in folder.warnings())
    folder.set("roles.yaml", "tools", DELETE)
    folder.set("schedules.yaml", "briefing", DELETE)
    assert any("schedules.yaml has no `briefing`" in w for w in folder.warnings())
