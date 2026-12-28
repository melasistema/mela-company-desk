"""``roles.yaml``: who sees which documents."""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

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


class DocumentFolders(Model):
    #: Read-only. A relative path starts at the config folder.
    path: Text
    folders: Annotated[dict[FolderName, RoleList], Field(min_length=1)]


class Roles(Model):
    documents: DocumentFolders | None = None
    api_keys: dict[KeyId, RoleList] = {}
    #: For keys not listed above. Empty: they read no documents.
    default_roles: UniqueList[Name] = []
