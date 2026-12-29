"""The tools: each answers one kind of question, with fixed SQL.

The ones built in are listed here. A company declares its own in ``tools/*.yaml``.
"""

from typing import Any

from . import checks, companies, documents, invoices, spend
from .registry import Tool

BUILT_IN: tuple[Tool[Any], ...] = (*companies.TOOLS, *spend.TOOLS, *invoices.TOOLS,
                                   *checks.TOOLS, *documents.TOOLS)
NAMES = frozenset(tool.name for tool in BUILT_IN)
