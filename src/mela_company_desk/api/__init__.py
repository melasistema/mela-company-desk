"""The HTTP API: the desk, the tools and the questions, for the desktop app and other systems.

It has no logic of its own. Each endpoint calls what the command line calls, with the roles of
the caller's key, so the limits and the audit are the same.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager

import anyio.to_thread
import uvicorn
from fastapi import FastAPI

from .. import __version__
from ..config.llm import Llm
from ..config.loader import Config
from ..db.settings import Database
from ..providers import Provider, provider
from . import errors
from .auth import MAX_BODY, Door, Key
from .routes import build

#: The database roles it may be. None of them can change the company's data.
ROLES = ("tool_reader", "audit_writer", "doc_reader")

#: Requests at work at once; the others wait. Each has up to two connections to the database,
#: which takes 100 from everybody.
THREADS = 20


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    anyio.to_thread.current_default_thread_limiter().total_tokens = THREADS
    yield


def create(config: Config, db: Database, keys: Mapping[str, Key],
           model: Callable[[Llm], Provider] = provider) -> Door:
    app = FastAPI(
        title="Mela Company Desk", version=__version__, lifespan=_lifespan,
        # Its pages would load scripts from elsewhere. /openapi.json is there, with a key.
        docs_url=None, redoc_url=None, redirect_slashes=False, max_body_size=MAX_BODY,
        # It sends nothing by itself, but variables in the environment could make it.
        telemetry={"tracing": False, "metrics": False, "logs": False, "operation_spans": False,
                   "auto_configure": False})
    errors.install(app)
    app.include_router(build(config, db, model))
    assert config.company
    return Door(app, keys, config.company.languages)


def serve(app: Door, host: str, port: int) -> None:
    """Until it is stopped."""
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger(__name__).setLevel(logging.INFO)
    # The door writes the access log: it knows the key and the request id.
    uvicorn.run(app, host=host, port=port, access_log=False, server_header=False,
                timeout_graceful_shutdown=10)
