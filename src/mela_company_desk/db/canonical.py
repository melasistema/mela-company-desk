"""The canonical model: what every source system is mapped to.

Described once. The config check, the staging tables and the loader read it here, and a test
holds the SQL in ``migrations/`` to it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

FieldType = Literal[
    "text", "date", "integer", "money", "quantity", "unit_price", "rate", "currency", "reference",
]

SQL_TYPES: Mapping[FieldType, str] = {
    "text": "text",
    "date": "date",
    "integer": "integer",
    "money": "numeric(14,2)",
    "quantity": "numeric(14,3)",
    "unit_price": "numeric(14,4)",
    "rate": "numeric(5,2)",
    "currency": "text",
    "reference": "bigint",
}
#: What a metric can add up.
MEASURES: frozenset[FieldType] = frozenset({"money", "quantity"})


@dataclass(frozen=True)
class Field:
    type: FieldType = "text"
    #: Never empty in ``core``.
    required: bool = False
    #: Filled in by the software when a source does not provide it.
    automatic: bool = False
    choices: tuple[str, ...] = ()
    #: The entity a reference points to.
    entity: str | None = None

    @property
    def must_be_mapped(self) -> bool:
        return self.required and not self.automatic


def _ref(entity: str, required: bool = True, automatic: bool = False) -> Field:
    return Field("reference", required, automatic, entity=entity)


_NAME = Field(required=True)
_DATE = Field("date", required=True)
_MONEY = Field("money", required=True)
# Unmapped, it is the company's own currency.
_CURRENCY = Field("currency", required=True, automatic=True)

_ORDER = {
    "company": _ref("companies"),
    "number": Field(),
    "order_date": _DATE,
    "total_net": _MONEY,
    "currency": _CURRENCY,
    "status": Field(),
}

#: Field names as a config folder writes them. The column of a reference ends in ``_id``.
ENTITIES: Mapping[str, Mapping[str, Field]] = {
    "companies": {
        "name": _NAME,
        "vat_id": Field(),
        "tax_id": Field(),
        "iban": Field(),
        "country": Field(),
        "city": Field(),
        "email": Field(),
        "phone": Field(),
    },
    "accounts": {
        # An account is a company as the CRM knows it: identity resolution finds which one.
        "company": _ref("companies", automatic=True),
        "name": _NAME,
        "vat_id": Field(),
        "email": Field(),
        "phone": Field(),
        "owner": Field(),
        "segment": Field(),
        "status": Field(),
    },
    "contacts": {
        "company": _ref("companies"),
        "name": _NAME,
        "email": Field(),
        "phone": Field(),
        "job_title": Field(),
    },
    "purchase_orders": _ORDER,
    "sales_orders": _ORDER,
    "invoices": {
        "company": _ref("companies"),
        "direction": Field(required=True, choices=("received", "issued")),
        # Must be mapped: a credit note taken for an invoice would be added, not subtracted.
        "doc_type": Field(required=True, choices=("invoice", "credit_note")),
        "number": _NAME,
        "invoice_date": _DATE,
        "due_date": Field("date"),
        "net": _MONEY,
        "vat": _MONEY,
        "gross": _MONEY,
        "currency": _CURRENCY,
        "cost_center": Field(),
        "purchase_order": _ref("purchase_orders", required=False),
    },
    "invoice_lines": {
        "invoice": _ref("invoices"),
        "line_no": Field("integer", required=True),
        "description": Field(),
        "quantity": Field("quantity"),
        "unit_price": Field("unit_price"),
        "net": _MONEY,
        "vat_rate": Field("rate"),
        "cost_center": Field(),
    },
    "payments": {
        "invoice": _ref("invoices"),
        "paid_on": _DATE,
        "amount": _MONEY,
        "currency": _CURRENCY,
        "method": Field(),
    },
}


def column(name: str, field: Field) -> str:
    return f"{name}_id" if field.type == "reference" else name
