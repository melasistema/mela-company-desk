"""Where the database is, and who connects to it.

``DATABASE_URL`` if it is set, otherwise the ``POSTGRES_*`` variables. Both name the owner, who
only runs migrations. Every other part of the software connects as its own role, to the same
server and database.
"""

from __future__ import annotations

import os
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field

import psycopg
from psycopg import conninfo

#: Each role, and the variable that holds its password.
ROLES: Mapping[str, str] = {
    "staging_writer": "STAGING_WRITER_PASSWORD",
    "core_writer": "CORE_WRITER_PASSWORD",
    "tool_reader": "TOOL_READER_PASSWORD",
    "audit_writer": "AUDIT_WRITER_PASSWORD",
    "doc_writer": "DOC_WRITER_PASSWORD",
    "doc_reader": "DOC_READER_PASSWORD",
}


class DatabaseError(Exception):
    """Something a person has to fix. The message never holds a password."""


@dataclass(frozen=True)
class Database:
    host: str
    port: str
    name: str
    owner: str
    #: What the owner's password was read from. Empty: there is none here.
    source: str
    #: Everything libpq needs, the owner's password included if there is one.
    params: Mapping[str, str] = field(repr=False)
    passwords: Mapping[str, str] = field(repr=False)

    def __str__(self) -> str:
        return f"{self.name} at {self.host}:{self.port}"

    def connect(self, role: str | None = None) -> psycopg.Connection:
        """A connection as ``role``, or as the owner. Autocommit: a transaction is explicit."""
        params = dict(self.params)
        variable = self.source
        if role is not None:
            variable = ROLES[role]
            if role not in self.passwords:
                raise DatabaseError(f"{variable} is not set, so {role} cannot connect")
            params |= {"user": role, "password": self.passwords[role]}
        elif not self.source:
            raise DatabaseError("this part of the software does not connect as the owner")
        params.setdefault("connect_timeout", "10")
        params.setdefault("application_name", "mela-company-desk")
        try:
            return psycopg.connect(**params, autocommit=True)  # type: ignore[arg-type]
        except psycopg.OperationalError as e:
            reason = " ".join(str(e).split())
            raise DatabaseError(
                f"cannot connect to {self} as {role or self.owner}; "
                f"check {variable} and that the server is running ({reason})") from None


def database(env: Mapping[str, str] = os.environ,
             only: Collection[str] | None = None) -> Database:
    """``only``: the roles that this process may be. It then has no use for the owner's password,
    and does not keep it, nor that of another role."""
    if url := env.get("DATABASE_URL"):
        source = "DATABASE_URL"
        try:
            params = {k: str(v) for k, v in conninfo.conninfo_to_dict(url).items()}
        except psycopg.Error:  # its message repeats part of the URL
            params = {}
        # An "@" left in the host means a password with an unescaped "@": say nothing of it.
        if not params.get("host") or "@" in params["host"] or not params.get("user"):
            raise DatabaseError(
                "DATABASE_URL should be postgresql://user:password@host:port/database, "
                "with special characters in the password written as %XX")
    elif (password := env.get("POSTGRES_PASSWORD")) or only is not None:
        source = "POSTGRES_PASSWORD"
        params = {"host": env.get("POSTGRES_HOST") or "127.0.0.1",
                  "port": env.get("POSTGRES_PORT") or "5432",
                  "dbname": env.get("POSTGRES_DB") or "company",
                  "user": env.get("POSTGRES_USER") or "app_owner",
                  "password": password or ""}
    else:
        raise DatabaseError("no database is configured; set DATABASE_URL or POSTGRES_PASSWORD")
    params.setdefault("port", "5432")
    params.setdefault("dbname", params["user"])
    owner = params["user"]
    if only is not None:
        source = ""
        params = {k: v for k, v in params.items() if k not in ("user", "password")}
    return Database(
        params["host"], params["port"], params["dbname"], owner, source, params,
        {role: env[variable] for role, variable in ROLES.items()
         if env.get(variable) and (only is None or role in only)})
