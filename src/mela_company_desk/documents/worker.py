"""Reads files in a process of its own, with limits.

A document can come from anybody. One that is damaged, or made to do harm, may take all the
time or memory it gets, or end the process, and the scan goes on with the next one. The process has
no passwords: it starts with an almost empty environment. It answers in JSON, which cannot do
anything to whoever reads it.
"""

from __future__ import annotations

import contextlib
import json
import os
import select
import signal
import subprocess
import sys
import time
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .extract import Block, Content, NotRead, extract

#: LibreOffice alone reserves more than one.
_MEMORY = 6 * 1024**3
_KEPT = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "VIRTUAL_ENV", "PYTHONPATH", "SYSTEMROOT")


class Worker:
    """Use it in a ``with`` block."""

    def __init__(self, seconds: float = 120, seconds_with_ocr: float = 1800) -> None:
        self._seconds, self._with_ocr = seconds, seconds_with_ocr
        self._process: subprocess.Popen[bytes] | None = None

    def __enter__(self) -> Worker:
        return self

    def __exit__(self, *_: object) -> None:
        self._stop()

    def read(self, path: Path, languages: Sequence[str] = ()) -> Content:
        """Raises :class:`NotRead`. ``languages``: also recognize the text in pictures."""
        try:
            answer = self._ask(path, languages)
        except BaseException:
            self._stop()  # nobody will read what it is still working on
            raise
        if answer is None:
            self._stop()
            raise NotRead("damaged")
        if "problem" in answer:
            raise NotRead(answer["problem"])
        content = answer["content"]
        return Content([Block(**block) for block in content.pop("blocks")], **content)

    def _ask(self, path: Path, languages: Sequence[str]) -> dict[str, Any] | None:
        """None: it ended, or took too long."""
        if self._process is None or self._process.poll() is not None:
            self._process = subprocess.Popen(
                [sys.executable, "-m", __name__], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, start_new_session=True,
                env={name: os.environ[name] for name in _KEPT if name in os.environ})
        given, answer = self._process.stdin, self._process.stdout
        assert given and answer
        try:
            given.write(json.dumps([os.fspath(path), list(languages)]).encode() + b"\n")
            given.flush()
        except BrokenPipeError:
            return None
        ends = time.monotonic() + (self._with_ocr if languages else self._seconds)
        parts: list[bytes] = []
        while not (parts and parts[-1].endswith(b"\n")):
            left = ends - time.monotonic()
            if left <= 0 or not select.select([answer], [], [], left)[0]:
                return None
            part = os.read(answer.fileno(), 1 << 20)
            if not part:
                return None
            parts.append(part)
        found: dict[str, Any] = json.loads(b"".join(parts))
        return found

    def _stop(self) -> None:
        if self._process is None:
            return
        # With the programs it started.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(self._process.pid, signal.SIGKILL)
        for pipe in (self._process.stdin, self._process.stdout):
            with contextlib.suppress(OSError):
                if pipe:
                    pipe.close()
        self._process.wait()
        self._process = None


def _serve() -> None:
    import resource

    with contextlib.suppress(ValueError, OSError):  # macOS has no such limit
        resource.setrlimit(resource.RLIMIT_AS, (_MEMORY, _MEMORY))
    # What a library prints must not end up in the answers.
    answers = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    for line in sys.stdin.buffer:
        path, languages = json.loads(line)
        answers.write(json.dumps(_answer(Path(path), languages)).encode() + b"\n")
        answers.flush()


def _answer(path: Path, languages: Sequence[str]) -> dict[str, Any]:
    try:
        return {"content": asdict(extract(path.read_bytes(), path.name, languages))}
    except NotRead as e:
        return {"problem": e.code}
    except Exception:  # whatever a library finds in a damaged file
        return {"problem": "damaged"}


if __name__ == "__main__":
    _serve()
