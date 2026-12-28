"""Scores a model on fixed questions, so that one is chosen, and the prompt changed, on evidence.

A case says what a good answer needs. Every check is code; no model grades another. The figures
are not in the cases but come from the tool results, so the cases stay right as the dates move.
"""

from __future__ import annotations

import json
import re
import statistics
import time
from collections import Counter
from collections.abc import Callable, Collection, Sequence
from dataclasses import asdict, dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .agent import figures, language
from .agent.loop import Answer
from .providers.base import ProviderError


class CasesError(Exception):
    pass


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class Value(_Strict):
    """A value in the result of a tool, such as ``companies.0.net``."""

    tool: str
    path: str


class Case(_Strict):
    id: str
    question: str
    #: Why it is here.
    note: str = ""
    #: The language of the answer.
    lang: str | None = None
    #: Instead of --as.
    roles: list[str] = []
    #: Called, and with a result.
    tools: list[str] = []
    #: Some call of the tool had these arguments.
    args: dict[str, dict[str, Any]] = {}
    #: In the answer: a figure in any notation, a date, or a name.
    reports: list[Value] = []
    #: In the answer: one of each group.
    words: list[Annotated[list[str], Field(min_length=1)]] = []
    forbid_words: list[str] = []
    #: At least so many different amounts, whichever tool they came from.
    amounts: int = 0


class _Cases(_Strict):
    about: str = ""
    cases: Annotated[list[Case], Field(min_length=1)]


@dataclass(frozen=True)
class Run:
    id: str
    question: str
    #: What was wrong. Empty: passed.
    failed: tuple[str, ...]
    seconds: float
    answer: dict[str, Any] | None

    @property
    def passed(self) -> bool:
        return not self.failed


def read(path: Path, only: Collection[str] | None = None) -> list[Case]:
    try:
        cases = _Cases.model_validate_json(path.read_text(encoding="utf-8")).cases
    except OSError as e:
        raise CasesError(f"cannot read {path} ({e.strerror}); name the file with --cases") from None
    except ValidationError as e:
        first = e.errors()[0]
        where = ".".join(map(str, first["loc"]))
        raise CasesError(f"{path}: {where}: {first['msg']}") from None
    ids = [case.id for case in cases]
    if twice := [id for id, count in Counter(ids).items() if count > 1]:
        raise CasesError(f"{path}: two cases have the id {twice[0]}")
    if unknown := set(only or ()) - set(ids):
        raise CasesError(f"{path} has no case {', '.join(sorted(unknown))}")
    return [case for case in cases if not only or case.id in only]


def run(case: Case, ask: Callable[[Case], Answer]) -> Run:
    """A model that is slow or fails once is a failed case. One that nobody can reach ends it."""
    start = time.monotonic()
    try:
        answer = ask(case)
    except ProviderError as e:
        if e.kind not in ("slow", "failed"):
            raise
        return Run(case.id, case.question, (str(e),), time.monotonic() - start, None)
    return Run(case.id, case.question, tuple(score(case, answer)), time.monotonic() - start,
               answer.as_dict())


def score(case: Case, answer: Answer) -> list[str]:
    """What is wrong with the answer."""
    if not answer.ok:
        return [f"no answer: {answer.stop}"]
    text = answer.text
    done = [call for call in answer.calls if call.ok]
    wrong = [f"{tool} was not called" for tool in case.tools
             if tool not in {call.tool for call in done}]
    for tool, wanted in case.args.items():
        if not any(call.tool == tool and wanted.items() <= _arguments(call.arguments).items()
                   for call in done):
            wrong.append(f"{tool} was not called with {json.dumps(wanted)}")
    for value in case.reports:
        found = [_at(json.loads(call.result), value.path) for call in done
                 if call.tool == value.tool]
        found = [item for item in found if item is not None]
        if not found:
            wrong.append(f"{value.tool} returned no {value.path}")
        elif not any(mentions(text, item) for item in found):
            wrong.append(f"does not say {value.path}: {found[-1]}")
    wrong += [f"does not say {' or '.join(group)}" for group in case.words
              if not any(word.lower() in text.lower() for word in group)]
    wrong += [f"says {word}" for word in case.forbid_words if word.lower() in text.lower()]
    amounts = {f.readings[0].value for f in figures.find(text) if f.money}
    if len(amounts) < case.amounts:
        wrong.append(f"has {len(amounts)} amounts, not {case.amounts}")
    if case.lang and (written := language.detect(text)) != case.lang:
        wrong.append(f"is in {written or 'no clear language'}, not {case.lang}")
    if answer.check.unknown:
        wrong.append(f"flagged: {'; '.join(answer.check.unknown)}")
    return wrong


def _arguments(arguments: object) -> dict[str, Any]:
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            return {}
    return arguments if isinstance(arguments, dict) else {}


def _at(data: Any, path: str) -> Any:
    for part in path.split("."):
        if isinstance(data, list) and part.isdecimal() and int(part) < len(data):
            data = data[int(part)]
        elif isinstance(data, dict) and part in data:
            data = data[part]
        else:
            return None
    return data


_LEGAL_FORM = re.compile(r"[\s,]+(?:S\.\S+|GmbH|Inc\.?|Ltd\.?)$")


def mentions(text: str, value: object) -> bool:
    shown = str(value)
    if re.fullmatch(r"\d{4}-\d\d-\d\d", shown):
        return bool(figures.dates(text) & {date.fromisoformat(shown)})
    if re.fullmatch(r"-?\d+(?:\.\d+)?", shown):
        number = abs(Decimal(shown))
        # Rounded is fine, but "2" is not 2.06.
        return any(reading.value == number
                   or (reading.value / reading.unit >= 100 and reading.fits(number))
                   for figure in figures.find(text) for reading in figure.readings)
    return _LEGAL_FORM.sub("", shown).lower() in text.lower()


# -- the report ---------------------------------------------------------------


def line(run: Run) -> str:
    steps = f", {run.answer['steps']} steps" if run.answer else ""
    corrected = ", corrected" if run.answer and run.answer["corrected"] else ""
    head = f"{'pass' if run.passed else 'FAIL'}  {run.id}  ({run.seconds:.0f} s{steps}{corrected})"
    return "\n".join([head, *(f"      {why}" for why in run.failed)])


def summary(runs: Sequence[Run]) -> str:
    seconds = sorted(run.seconds for run in runs)
    answers = [run.answer for run in runs if run.answer]
    return "\n".join([
        f"passed     {sum(run.passed for run in runs)} of {len(runs)}",
        f"corrected  {sum(bool(a['corrected']) for a in answers)}",
        f"flagged    {sum(bool(a['check']['figures'] or a['check']['dates']) for a in answers)}",
        f"seconds    median {statistics.median(seconds):.0f}, longest {seconds[-1]:.0f}",
        f"tokens     {sum(a['tokens_in'] for a in answers)} read, "
        f"{sum(a['tokens_out'] for a in answers)} written"])


def save(folder: Path, runs: Sequence[Run], about: dict[str, Any]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    now = datetime.now()
    model = re.sub(r"[^\w.-]+", "-", str(about.get("model")))
    path = folder / f"{now:%Y%m%d-%H%M%S}_{model}.json"
    path.write_text(json.dumps(
        {**about, "at": now.isoformat(timespec="seconds"),
         "passed": sum(run.passed for run in runs), "of": len(runs),
         "runs": [asdict(run) for run in runs]}, indent=2, ensure_ascii=False), encoding="utf-8")
    return path
