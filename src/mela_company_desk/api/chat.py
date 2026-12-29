"""A question at work in a thread of its own, and what its caller hears of it meanwhile.

With ``Accept: application/x-ndjson`` the answer is one JSON object per line: the steps as they
happen, and last `answer` or `error`. Otherwise it is the answer alone. No line ever holds a text
of the model before its figures are checked.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import AsyncIterator, Callable
from typing import Any

from fastapi import Request
from fastapi.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from ..agent.loop import Answer, Cancelled, Progress
from ..tools.registry import Caller, as_json
from . import errors

log = logging.getLogger(__name__)

LINES = "application/x-ndjson"
#: Seconds without news after which `alive` is sent, so that nobody on the way takes a slow model
#: for a dead connection.
ALIVE = 10.0
#: How often somebody who waits for the answer alone is looked after.
LOOK = 1.0


class Work:
    """Runs ``ask`` until it ends, or until nobody waits any more. ``done`` is called at the
    very end, when the model is free for somebody else."""

    def __init__(self, ask: Callable[[Progress], Answer], done: Callable[[], None]) -> None:
        self._ask, self._done = ask, done
        self._gone = threading.Event()
        self._loop = asyncio.get_running_loop()
        self._news: asyncio.Queue[dict[str, Any] | Answer | Exception] = asyncio.Queue()
        # Not one of the pool, which the lists need: this can take minutes. A daemon, so that a
        # slow model does not keep the server from stopping.
        threading.Thread(target=self._run, name="chat", daemon=True).start()

    def _run(self) -> None:
        last: Answer | Exception
        try:
            last = self._ask(self._progress)
        except Exception as e:
            last = e
        finally:
            self._done()
        self._tell(last)

    def _progress(self, event: dict[str, str]) -> None:
        if self._gone.is_set():
            raise Cancelled
        self._tell(event)

    def _tell(self, news: dict[str, Any] | Answer | Exception) -> None:
        try:
            self._loop.call_soon_threadsafe(self._news.put_nowait, news)
        except RuntimeError:  # the server is stopping
            self._gone.set()

    def leave(self) -> None:
        """The question stops before its next step."""
        self._gone.set()

    async def next(self, seconds: float) -> dict[str, Any] | Answer | Exception | None:
        try:
            return await asyncio.wait_for(self._news.get(), seconds)
        except TimeoutError:
            return None

    async def answer(self, request: Request) -> Answer:
        """The answer alone. Raises what went wrong."""
        try:
            while True:
                news = await self.next(LOOK)
                if isinstance(news, Answer):
                    return news
                if isinstance(news, Exception):
                    raise news
                if await request.is_disconnected():
                    raise errors.Refused("cancelled")
        finally:
            self.leave()


class Lines(StreamingResponse):
    def __init__(self, work: Work, caller: Caller) -> None:
        super().__init__(self._lines(work, caller), media_type=LINES,
                         # A proxy such as nginx would keep the lines until the end.
                         headers={"X-Accel-Buffering": "no"})
        self._work = work

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._work.leave()

    @staticmethod
    async def _lines(work: Work, caller: Caller) -> AsyncIterator[str]:
        while True:
            news = await work.next(ALIVE)
            if isinstance(news, Answer):
                yield _line({"event": "answer", "answer": news.as_dict()})
                return
            if isinstance(news, Exception):
                yield _line({"event": "error", **errors.said(caller, news)})
                return
            yield _line(news or {"event": "alive"})


def _line(value: dict[str, Any]) -> str:
    return as_json(value) + "\n"


def wants_lines(accept: str) -> bool:
    return any(part.split(";")[0].strip().lower() == LINES for part in accept.split(","))
