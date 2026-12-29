"""A small valid config folder that each test breaks in one place."""

import copy

import pytest
import yaml

from mela_company_desk.config import inspect

VALID = {
    "company.yaml": {
        "name": "Test Co", "country": "IT", "vat_id": "IT00000000000", "currency": "EUR",
        "timezone": "Europe/Rome", "languages": ["it"],
    },
    "identity.yaml": {
        "match": [
            {"key": "vat_id", "confidence": 1.0},
            {"key": "name", "min_similarity": 0.85, "confidence": 0.7},
        ],
        "prefer_source": ["erp"],
    },
    "metrics.yaml": {
        "supplier_spend": {
            "description": "Spend.", "from": "invoices", "where": {"direction": "received"},
            "sign": {"credit_note": -1}, "date": "invoice_date",
            "measures": ["net", "vat", "gross"], "group_by": ["company"],
        },
        "customer_revenue": {
            "description": "Revenue.", "from": "invoices", "where": {"direction": "issued"},
            "sign": {"credit_note": -1}, "date": "invoice_date",
            "measures": ["net", "vat", "gross"], "group_by": ["company"],
        },
    },
    "roles.yaml": {
        "documents": {"path": "docs", "folders": {"finance": ["finance", "management"]}},
        "api_keys": {"3f9a1c2b7d4e": ["management"]},
        "default_roles": ["finance"],
    },
    "llm.yaml": {
        "default": "local",
        "providers": {
            "local": {
                "kind": "openai_compat", "base_url": "http://localhost:8000/v1",
                "api_key": "${LLM_KEY}", "model": "m",
            },
            "claude": {"kind": "anthropic", "api_key": "${CLAUDE_KEY}", "model": "c"},
        },
    },
    "schedules.yaml": {
        "briefing": {"when": "mon 07:00", "languages": ["it"], "provider": "local"},
        "alert": {"when": "daily 06:30"},
        "documents_scan": "every 5m",
    },
    "notify.yaml": {
        "webhooks": [
            {"url": "${HOOK_URL}", "roles": ["management"], "languages": ["it"],
             "events": ["shared_iban"]},
        ],
    },
    "instructions.yaml": {
        "business": "We make things.",
        "vocabulary": {"commessa": "a sales order"},
        "guidance": [{"when": "it is about months", "use": "by_month"}],
        "tools": {"disabled": [], "descriptions": {"by_month": "Spend by month."}},
    },
    "desk.yaml": {
        "sections": [{"title": {"it": "Acquisti"}, "actions": [
            "by_month",
            {"tool": "top_suppliers", "title": {"it": "Primi"}, "args": {"months_back": 12}}]}],
        "company_page": [
            {"tool": "supplier_spend", "title": {"it": "Spesa"}, "args": {"months_back": 12}}],
    },
    "connectors/erp.yaml": {
        "name": "erp", "kind": "sql", "connection": "${ERP_URL}", "schedule": "every 15m",
        "entities": {
            "companies": {
                "table": "suppliers", "id": "code", "watermark": "updated_at",
                "fields": {
                    "name": "name",
                    "vat_id": {"from": "vat", "transform": ["trim", "upper"]},
                },
            },
            "purchase_orders": {
                "table": "orders", "id": "no",
                "fields": {
                    "company": "supplier",
                    "order_date": {"from": "d", "transform": {"date": "%d/%m/%Y"}},
                    "total_net": "total",
                },
            },
        },
    },
    "connectors/crm.yaml": {
        "name": "crm", "kind": "rest", "base_url": "https://crm.example.com",
        "auth": {"type": "bearer", "token": "${CRM_TOKEN}"},
        "pagination": {"type": "page", "size_param": "n", "size": 50},
        "entities": {"accounts": {"path": "/a", "id": "id", "fields": {"name": "name"}}},
    },
    "connectors/exports.yaml": {
        "name": "exports", "kind": "file", "format": "csv", "path": "data",
        "refers_to": "erp",
        "entities": {"contacts": {
            "file": "c*.csv", "id": "id", "fields": {"company": "co", "name": "name"}}},
    },
    "connectors/sdi.yaml": {
        "name": "sdi", "kind": "einvoice", "format": "fatturapa", "path": "/mnt/sdi",
        "direction": "received",
    },
    "tools/by_month.yaml": {
        "name": "by_month", "title": {"it": "Per mese"}, "description": "Spend by month.",
        "params": {"months": {"type": "integer", "min": 1, "max": 36, "default": 3,
                              "title": {"it": "Mesi"}}},
        "sql": "SELECT net::text, currency FROM core.v_supplier_spend "
               "WHERE m < :months AND x <> ':no'",
    },
}

ENV = {
    "LLM_KEY": "llm-value", "CLAUDE_KEY": "claude-value", "HOOK_URL": "https://hook.example.com",
    "ERP_URL": "postgresql://u:hunter2@h/db", "CRM_TOKEN": "crm-value",
}

DELETE = object()


class Folder:
    def __init__(self, root):
        self.root = root
        self.files = copy.deepcopy(VALID)
        for name in self.files:
            self.save(name)

    def save(self, name):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(self.files[name], sort_keys=False), encoding="utf-8")

    def set(self, name, *keys_and_value):
        """`set(file, "a", 0, "b", value)`; `DELETE` removes the key."""
        *keys, last, value = keys_and_value
        data = self.files[name]
        for key in keys:
            data = data[key]
        if value is DELETE:
            del data[last]
        elif isinstance(data, list) and last == len(data):
            data.append(value)
        else:
            data[last] = value
        self.save(name)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def check(self, env=ENV, offline=False):
        return inspect(self.root, env, offline)

    def errors(self, **kwargs):
        return [str(p) for p in self.check(**kwargs)[1] if p.level == "error"]

    def warnings(self, **kwargs):
        return [str(p) for p in self.check(**kwargs)[1] if p.level == "warning"]


@pytest.fixture
def folder(tmp_path):
    return Folder(tmp_path)
