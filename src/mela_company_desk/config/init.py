"""``config init``: a company's folder from ready-made starters.

A starter is a folder laid out like a config folder. Its files are copied and then belong to
the company: nothing refers back to the starter, so a later version of it changes no one's
figures.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .errors import suggestion
from .schema import SCHEMA_DIR, write_schemas

STARTERS = Path(__file__).parent.parent / "starters"
GROUPS = ("business", "system")


class StarterError(Exception):
    """A starter that does not exist, or two that want the same file."""


@dataclass
class Result:
    created: list[str] = field(default_factory=list)
    #: Already there, and left alone.
    kept: list[str] = field(default_factory=list)


def available(group: str) -> list[str]:
    return sorted(p.name for p in (STARTERS / group).iterdir() if p.is_dir())


def init(folder: Path, business: str | None, systems: list[str]) -> Result:
    chosen = [("business", business)] if business else []
    chosen += [("system", name) for name in dict.fromkeys(systems)]

    sources = [STARTERS / "common"] if business else []
    for group, name in chosen:
        if name not in (known := available(group)):
            raise StarterError(
                f'there is no {group} starter "{name}"{suggestion(name, known)} '
                f"(one of: {', '.join(known)})")
        sources.append(STARTERS / group / name)

    # Everything is decided before the first file is written.
    files: dict[str, Path] = {}
    for source in sources:
        for path in sorted(source.rglob("*.yaml")):
            target = path.relative_to(source).as_posix()
            if target in files:
                raise StarterError(
                    f"{files[target].relative_to(STARTERS)} and {path.relative_to(STARTERS)} "
                    f"both create {target}; choose one of them")
            files[target] = path

    result = Result()
    for target, path in files.items():
        destination = folder / target
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            with destination.open("x", encoding="utf-8") as f:
                f.write(path.read_text(encoding="utf-8"))
            result.created.append(target)
        except FileExistsError:
            result.kept.append(target)
    # Generated, so always brought up to date.
    write_schemas(folder / SCHEMA_DIR)
    return result
