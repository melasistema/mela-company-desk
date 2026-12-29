"""The kinds of connector: those that ship, and those an installed package brings.

A package registers a class under the entry point ``mela_company_desk.connectors``, with the
name of its kind.
"""

from __future__ import annotations

from importlib.metadata import entry_points

from ..config.connectors import KINDS, ConnectorBase
from .base import Connector, Setting, SourceError
from .einvoice import EinvoiceReader
from .file import FileReader
from .rest import RestReader
from .sql import SqlReader

GROUP = "mela_company_desk.connectors"
_BUILT_IN: dict[str, type[Connector]] = {
    "file": FileReader, "einvoice": EinvoiceReader, "sql": SqlReader, "rest": RestReader}


def _plugin(kind: object) -> type[Connector] | None:
    if kind in KINDS:  # a package cannot take the place of a built-in kind
        return None
    for entry in entry_points(group=GROUP):
        if entry.name != kind:
            continue
        try:
            found: type[Connector] = entry.load()
            valid = issubclass(found.settings, ConnectorBase)
        except Exception as e:
            raise SourceError(
                f"the plugin for this kind cannot be loaded ({type(e).__name__})") from None
        if not valid:
            raise SourceError("the plugin for this kind has no usable `settings`")
        return found
    return None


def plugin_settings(kind: object) -> type[ConnectorBase] | None:
    """The settings model of a kind that does not ship, if a package brings it."""
    plugin = _plugin(kind)
    return plugin.settings if plugin else None


def connector(settings: ConnectorBase, setting: Setting) -> Connector:
    kind = str(getattr(settings, "kind", ""))
    found = _BUILT_IN.get(kind) or _plugin(kind)
    if found is None:
        raise SourceError(f"this version cannot read the kind `{kind}` yet; "
                          "set `enabled: false` until it can")
    return found(settings, setting)
