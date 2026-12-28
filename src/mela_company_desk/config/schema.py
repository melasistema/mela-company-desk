"""The JSON Schema of each config file, for editors to autocomplete from."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

from .loader import FOLDERS, OPTIONAL, REQUIRED

SCHEMA_DIR = ".schema"


def schemas() -> dict[str, str]:
    """File name → contents."""
    # "connectors" holds one connector per file, so its schema is "connector".
    models: dict[str, Any] = {
        **REQUIRED, **OPTIONAL, **{name.removesuffix("s"): m for name, m in FOLDERS.items()}
    }
    out = {}
    for name, model in models.items():
        schema = {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            **TypeAdapter(model).json_schema(),
        }
        out[f"{name}.schema.json"] = json.dumps(schema, indent=2, ensure_ascii=False) + "\n"
    return out


def write_schemas(folder: Path) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    written = []
    for name, text in schemas().items():
        path = folder / name
        path.write_text(text, encoding="utf-8")
        written.append(path)
    return written
