"""``instructions.yaml``: what the agent is told about this business.

It adds to the agent's instructions. The fixed rules (no computed figures, document roles,
read-only access, the audit) are in code, and nothing written here replaces them.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

from .base import Model, Name, Raw, UniqueList


class Guidance(Model):
    when: Raw
    #: The tool to use then.
    use: Name


class ToolChoices(Model):
    disabled: UniqueList[Name] = []
    #: Replaces a tool's description, in the company's own words.
    descriptions: dict[Name, Raw] = {}


class Instructions(Model):
    business: Raw | None = None
    vocabulary: dict[Annotated[str, Field(min_length=1)], Raw] = {}
    guidance: list[Guidance] = []
    tools: ToolChoices = ToolChoices(disabled=[], descriptions={})
