"""A web case's run as the draft agent reads it (FR-74, ticket 116).

The verdict and every mark come from `judging.case_verdict`, the call the worker judges
a submission with, so a draft's report and a student's result cannot disagree: nothing
here compares. This module only turns the harness's parsed answer (the line as the
sandbox returned it, never a stored, cut copy) into data the agent can fill
expectations from, and into readable lines for a prompt. Every value is cut to
`drafts.output_max_chars` without breaking a JSON value or a row.
"""

import json
from collections.abc import Callable
from functools import partial
from typing import Any

from hintrun.drafts.contract import CaseRun, StepAnswer, WebAnswer
from hintrun.judging import (
    HarnessAnswer,
    HarnessResponse,
    StepVerdict,
    case_verdict,
    header_values,
)
from hintrun.results import JudgeResult
from hintrun.testcases import DbValue, Expect, HttpCase, HttpStep

TRUNCATED_LINE = (
    "the answers filled the output limit: a body, headers or rows may be missing"
)


def web_case_run(case: HttpCase, result: JudgeResult, max_chars: int) -> CaseRun:
    """One web case of a run: its verdict, and what the app answered as data and as
    lines. `result` is the worker's judged result for `case`."""
    verdict = case_verdict(case, result.output or "")
    web = None
    if verdict.answer is not None:
        web = _web_answer(
            case, verdict.answer, verdict.steps, verdict.db_mark, max_chars
        )
    return CaseRun(
        name=result.name,
        hidden=result.hidden,
        outcome=result.outcome,
        expected=expected_text(case, max_chars),
        actual="" if web is None else actual_text(web, max_chars),
        stderr=(result.stderr_tail or "")[:max_chars],
        web=web,
    )


def _web_answer(
    case: HttpCase,
    answer: HarnessAnswer,
    marks: list[StepVerdict],
    db_mark: str | None,
    max_chars: int,
) -> WebAnswer:
    steps = [
        _step_answer(step, response, mark, max_chars)
        for step, response, mark in zip(
            case.steps, answer.responses, marks, strict=True
        )
    ]
    rows, rows_cut = _whole_rows(answer.db_rows, max_chars)
    return WebAnswer(
        steps=steps,
        db_rows=rows,
        db_rows_cut=rows_cut,
        db_error=None if answer.db_error is None else answer.db_error[:max_chars],
        db_mark=db_mark,
        truncated=answer.truncated,
    )


def _step_answer(
    step: HttpStep, response: HarnessResponse, mark: StepVerdict, max_chars: int
) -> StepAnswer:
    body, is_json = _body(step.expect, response)
    body_cut = len(response.text) > max_chars
    if body_cut:
        # Never half a JSON value: the start of the text, as sent.
        body = response.text[:max_chars]
    named = (step.expect.headers if step.expect is not None else None) or {}
    headers: dict[str, list[str]] = {}
    cut_headers: list[str] = []
    for name in named:
        values = header_values(response, name)
        if any(len(value) > max_chars for value in values):
            cut_headers.append(name)
        headers[name] = [value[:max_chars] for value in values]
    return StepAnswer(
        method=step.method,
        path=step.path,
        status=response.status,
        body=body,
        body_is_json=is_json,
        body_cut=body_cut,
        headers=headers,
        cut_headers=tuple(cut_headers),
        mark=mark.mark,
        differs=mark.differs,
    )


def _body(expect: Expect | None, response: HarnessResponse) -> tuple[Any, bool]:
    """The body as JSON data when the app says it is JSON or the step expects JSON,
    and it parses; else the text."""
    expects_json = expect is not None and expect.expects_json
    if expects_json or _says_json(response):
        try:
            return json.loads(response.text), True
        except (ValueError, RecursionError):
            pass
    return response.text, False


def _says_json(response: HarnessResponse) -> bool:
    for value in header_values(response, "Content-Type"):
        mime = value.split(";", 1)[0].strip().lower()
        if mime == "application/json" or mime.endswith("+json"):
            return True
    return False


def _whole_rows(
    rows: list[list[DbValue]] | None, max_chars: int
) -> tuple[list[list[DbValue]] | None, bool]:
    """The first rows whose JSON, as `_json` writes the list, fits in max_chars, and
    whether any were left out."""
    if rows is None:
        return None, False
    kept: list[list[DbValue]] = []
    size = len(_json([]))
    for row in rows:
        size += len(_json(row)) + (len(_ROW_SEPARATOR) if kept else 0)
        if size > max_chars:
            return kept, True
        kept.append(row)
    return kept, False


# How json.dumps separates list items by default, as `_json` writes them.
_ROW_SEPARATOR = ", "
CUT_MARK = " (cut)"
# A function from the characters a db_check line may take to the line.
DbLine = Callable[[int], str]


def expected_text(case: HttpCase, max_chars: int) -> str:
    """What each step and the db_check expect, one line each, in max_chars."""
    lines = [
        f"step {number} {step.method} {step.path}: {_expectation(step.expect)}"
        for number, step in enumerate(case.steps, start=1)
    ]
    db_line: DbLine | None = None
    if case.db_check is not None:
        rows = case.db_check.rows
        db_line = partial(_rows_line, "db_check rows: ", rows, False)
    return _laid_out(lines, db_line, None, max_chars)


def _laid_out(
    step_lines: list[str], db_line: DbLine | None, note: str | None, max_chars: int
) -> str:
    """The step lines, the db_check line and the note, in max_chars.

    The note (the answer was cut) is always kept. The db_check line gets what the
    steps leave, but at least half of the rest when it needs it, so neither a long
    body nor many rows can push the other out; each is cut on its own.
    """
    room = max_chars
    if note is not None:
        room -= len(note) + len("\n")
        if room <= 0:
            return note[:max_chars]
    steps = "\n".join(step_lines)
    parts = []
    if db_line is None:
        parts.append(steps[:room])
    else:
        db = db_line(max(room // 2, room - len(steps) - len("\n")))
        parts += [steps[: max(room - len(db) - len("\n"), 0)], db]
    if note is not None:
        parts.append(note)
    return "\n".join(part for part in parts if part)[:max_chars]


def _rows_line(prefix: str, rows: list[list[DbValue]], cut: bool, room: int) -> str:
    """`prefix` and the rows in `room` characters: whole rows only, marked when some
    were left out (here or already in the data, `cut`)."""
    whole = prefix + _json(rows) + (CUT_MARK if cut else "")
    if len(whole) <= room:
        return whole
    kept, _ = _whole_rows(rows, room - len(prefix) - len(CUT_MARK))
    return (prefix + _json(kept or []) + CUT_MARK)[:room]


def _text_line(prefix: str, text: str, room: int) -> str:
    """`prefix` and `text` in `room` characters, the text cut and marked if needed."""
    whole = prefix + text
    if len(whole) <= room:
        return whole
    return (prefix + text[: max(room - len(prefix) - len(CUT_MARK), 0)] + CUT_MARK)[
        :room
    ]


def _expectation(expect: Expect | None) -> str:
    if expect is None:
        return "expects nothing"
    parts = []
    if expect.status is not None:
        parts.append(f"status {expect.status}")
    if expect.expects_json:
        parts.append(f"json {_json(expect.json_body)}")
    if expect.text is not None:
        parts.append(f"text {_json(expect.text)}")
    for name, value in (expect.headers or {}).items():
        parts.append(f"header {name}: {value}")
    return ", ".join(parts)


def actual_text(web: WebAnswer, max_chars: int) -> str:
    """What the app answered, one line per step and one for the db_check, each with
    the judge's mark, in max_chars."""
    lines = []
    for number, step in enumerate(web.steps, start=1):
        parts = [f"status {step.status}", _body_text(step)]
        for name, values in step.headers.items():
            sent = ", ".join(values) or (
                "not in the answer" if web.truncated else "not sent"
            )
            cut = CUT_MARK if name in step.cut_headers else ""
            parts.append(f"header {name}: {sent}{cut}")
        lines.append(
            f"step {number} {step.method} {step.path}{_mark(step.mark, step.differs)}: "
            + ", ".join(parts)
        )
    db_line: DbLine | None = None
    db_check = f"db_check{_mark(web.db_mark)}: "
    if web.db_error is not None:
        db_line = partial(_text_line, db_check + "the query failed: ", web.db_error)
    elif web.db_rows is not None:
        db_line = partial(_rows_line, db_check + "rows ", web.db_rows, web.db_rows_cut)
    note = TRUNCATED_LINE if web.truncated else None
    return _laid_out(lines, db_line, note, max_chars)


def _body_text(step: StepAnswer) -> str:
    if step.body_cut:
        kind = "json" if step.body_is_json else "text"
        return f"{kind} (cut, as text) {_json(step.body)}"
    if step.body_is_json:
        return f"json {_json(step.body)}"
    return f"text {_json(step.body)}"


def _mark(mark: str | None, differs: tuple[str, ...] = ()) -> str:
    if mark is None:
        return ""
    if differs:
        return f" [{mark}: {', '.join(differs)}]"
    return f" [{mark}]"


def _json(value: Any) -> str:
    # Not ASCII-escaped, so "Đorđe" stays readable, as the hint prompt shows values.
    return json.dumps(value, ensure_ascii=False)
