"""``roles.yaml``: who sees which documents, and who may use which tools."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import Discriminator, Field, Tag

from .base import Model, Name, Text, UniqueList, matching

FolderName = Annotated[
    str,
    *matching(r"[^/\\.${}][^/\\${}]*", "should be the name of one folder, not a path"),
]
KeyId = Annotated[
    str,
    *matching(
        r"[0-9a-f]{12}",
        "should be a key id: the 12 characters (0-9, a-f) shown at GET /me, never the key",
    ),
]
type RoleList = Annotated[UniqueList[Name], Field(min_length=1)]


def _all_or_list(value: Any) -> str:
    return "<all>" if isinstance(value, str) else "<list>"


#: The tools of a role: some of them, or `all`.
type ToolList = Annotated[
    Annotated[Literal["all"], Tag("<all>")] | Annotated[UniqueList[Name], Tag("<list>")],
    Discriminator(_all_or_list),
]


class DocumentFolders(Model):
    #: Read-only. A relative path starts at the config folder.
    path: Text
    folders: Annotated[dict[FolderName, RoleList], Field(min_length=1)]
    #: A larger file is found by its name only.
    max_mb: int = Field(50, ge=1, le=1000)


class Roles(Model):
    documents: DocumentFolders | None = None
    #: Without it every role may use every tool. With it, a role not listed may use none.
    tools: dict[Name, ToolList] | None = None
    api_keys: dict[KeyId, RoleList] = {}
    #: For keys not listed above. Empty: they read no documents, and use no tools if `tools` is set.
    default_roles: UniqueList[Name] = []

    def names(self) -> set[str]:
        """Every role that something is given to."""
        folders = self.documents.folders.values() if self.documents else ()
        return {*(role for roles in folders for role in roles), *(self.tools or {})}

    def may_read(self, roles: frozenset[str] | None) -> list[str]:
        """The folders whose documents somebody with these roles may read. None: every folder."""
        folders = self.documents.folders if self.documents else {}
        return [name for name, given in folders.items()
                if roles is None or not roles.isdisjoint(given)]

    def may_use(self, tool: str, roles: frozenset[str]) -> bool:
        if self.tools is None:
            return True
        given = [self.tools[role] for role in roles if role in self.tools]
        return any(tools == "all" or tool in tools for tools in given)
