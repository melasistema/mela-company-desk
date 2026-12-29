"""The endpoints. The answer to a tool or a button is the JSON that the command line prints."""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .. import __version__
from ..agent.loop import ask
from ..config.llm import Llm
from ..config.loader import Config
from ..connectors.status import status
from ..db.settings import Database
from ..providers import Provider, ProviderError
from ..tools.desk import Desk, Order
from ..tools.registry import Caller, Outcome, Registry, as_json
from .errors import STATUS, Refused

log = logging.getLogger(__name__)


def _caller(request: Request) -> Caller:
    caller: Caller = request.state.caller
    return caller


Who = Annotated[Caller, Depends(_caller)]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Sort(_Body):
    column: str
    descending: bool = False


class Export(_Body):
    #: What the button asks for: `params` in GET /desk.
    arguments: dict[str, Any] = {}
    sort: Sort | None = None

    @property
    def order(self) -> Order | None:
        return Order(self.sort.column, self.sort.descending) if self.sort else None


class Push(Export):
    page: int = Field(1, ge=1)


class Question(_Body):
    question: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


def _json(value: object) -> Response:
    # Amounts stay text, as everywhere.
    return Response(as_json(value), media_type="application/json")


def _content(outcome: Outcome, media_type: str = "application/json") -> Response:
    if outcome.ok:
        return Response(outcome.content, media_type=media_type)
    assert outcome.code
    if STATUS[outcome.code] >= 500:
        log.error("%s %s", outcome.request_id, outcome.reason)
        raise Refused(outcome.code, None, **outcome.values)
    # The words that a model gets: they say no more than this caller may know.
    raise Refused(outcome.code, json.loads(outcome.content)["error"], **outcome.values)


def build(config: Config, db: Database, model: Callable[[Llm], Provider]) -> APIRouter:
    assert config.company
    company = config.company
    registry = Registry(config, db)
    desk = Desk(config, registry)
    chats = threading.BoundedSemaphore(config.limits.max_concurrent_chats)
    router = APIRouter()

    # Not `async`: each runs in a thread of its own, because it waits for the database.

    @router.get("/health")
    def health() -> Response:
        """The server and the database respond."""
        for role in ("tool_reader", "audit_writer"):
            with db.connect(role) as conn:
                conn.execute("SELECT 1")
        return _json({"status": "ok"})

    @router.get("/info")
    def info() -> Response:
        return _json({"version": __version__, "company": company.name,
                      "currency": company.currency, "languages": company.languages,
                      "assistant": config.llm is not None})

    @router.get("/me")
    def me(who: Who) -> Response:
        """The id is what `api_keys` in roles.yaml gives roles to."""
        return _json({"key_id": who.name.removeprefix("key:"), "roles": sorted(who.roles or ())})

    @router.get("/tools")
    def tools(who: Who) -> Response:
        return _json([{"name": tool.name, "description": tool.description, "schema": tool.schema}
                      for tool in registry.tools(who.roles)])

    @router.post("/tools/{name}/invoke")
    def invoke(name: str, who: Who, arguments: dict[str, Any] | None = None) -> Response:
        """The body is the arguments. No model is involved."""
        return _content(registry.call(who, name, arguments or {}))

    @router.get("/desk")
    def layout(who: Who) -> Response:
        """The buttons this caller may use, by department. `companies`: whether it may look up a
        company."""
        return _json(desk.layout(who))

    @router.post("/desk/{button}")
    def push(button: str, who: Who, body: Push | None = None) -> Response:
        """One page of the list, with the count and the totals of all of it."""
        body = body or Push()
        return _content(desk.run(who, button, body.arguments, body.page, body.order))

    @router.post("/desk/{button}/export")
    def export(button: str, who: Who, body: Export | None = None) -> Response:
        """The whole list as CSV."""
        body = body or Export()
        found = _content(desk.export(who, button, body.arguments, body.order), "text/csv")
        # It worked, so the name is one of desk.yaml: letters, digits and _.
        found.headers["Content-Disposition"] = f'attachment; filename="{button}.csv"'
        return found

    @router.get("/companies/{company_id}")
    def one_company(company_id: int, who: Who) -> Response:
        """Who a company is, and the ids it has in each system. For whoever may use
        `find_company`, which gives the id. The lists about it are `company_page` in /desk."""
        return _content(desk.company(who, company_id))

    @router.get("/documents/{document_id}")
    def one_document(document_id: int, who: Who, part: int = 1,
                     with_page: int | None = None) -> Response:
        """The text of a document, in parts if it is long: the one asked for, or the one that
        page `with_page` is in. For whoever may use `get_document` and
        read its folder; for anybody else it is not there."""
        return _content(desk.document(who, document_id, part, with_page))

    @router.get("/sources")
    def sources() -> Response:
        """When each source system was last read, and whether the last try worked."""
        enabled = [settings for settings in config.connectors.values() if settings.enabled]
        return _json(status(db, enabled, company.timezone, config.zone))

    @router.post("/chat")
    def chat(body: Question, who: Who) -> Response:
        """An answer with its check and the tools it used. `stop` says if it is one."""
        if config.llm is None:
            raise Refused("no_model")
        if not chats.acquire(blocking=False):
            raise Refused("busy")
        try:
            answer = ask(body.question, config=config, db=db, registry=registry,
                         provider=model(config.llm), caller=who)
        except ProviderError as e:
            log.error("%s %s", who.request_id, e)
            raise Refused("model_slow" if e.kind == "slow" else "model") from None
        finally:
            chats.release()
        return _json(answer.as_dict())

    return router
