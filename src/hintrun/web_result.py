"""A web case as the result pages show it (FR-77): each request, what it expected and
what the app answered, with the differing part marked.

Nothing here decides whether something matches: the marks and the differing parts come
from judging.case_verdict, the same call the worker judges with, so a page and a
verdict cannot disagree. This module only turns them into text for the templates.
Visibility is not decided here either: the routes call it only for a case the viewer
may see (testcases.visible_case for a student, every case for the teacher).
"""

import json
from dataclasses import dataclass
from typing import Any

from hintrun.judging import (
    HarnessAnswer,
    HarnessResponse,
    Mark,
    StepVerdict,
    case_verdict,
)
from hintrun.results import stored_text
from hintrun.testcases import Expect, HttpCase, HttpStep
from hintrun.texts import tr

# Message ids for tr(): shown where the answer has no value for a part the page always shows.
NOT_SENT = "nije poslato"
NOT_IN_ANSWER = "nije u odgovoru, ispis je možda skraćen"


@dataclass(frozen=True)
class PartView:
    """One compared part of a response: status, the body, or one named header."""

    label: str
    # None when the step does not check this part.
    expected: str | None
    # None when the app's answer is not shown (the case did not get one).
    returned: str | None
    differs: bool


@dataclass(frozen=True)
class StepView:
    number: int
    method: str
    path: str
    # (label, text) of what was sent besides method and path: query, headers, form, json.
    request: list[tuple[str, str]]
    # None for a step without `expect` and for a case that is shown as sent only.
    mark: Mark | None
    # Empty when the case is shown as sent only.
    parts: list[PartView]


@dataclass(frozen=True)
class DbView:
    query: str
    expected: str
    # None when there is no answer to show; db_note then says why, if it can.
    returned: str | None
    mark: Mark | None
    note: str | None


@dataclass(frozen=True)
class WebCaseView:
    steps: list[StepView]
    db: DbView | None
    # True when the case was edited since the run: its steps are shown as sent, because
    # the stored answer was judged against other steps.
    changed: bool
    # True when a body or a row list was shortened to the page's limit.
    cut: bool


class _Trimmer:
    """Shortens long values to the page's limit, whitespace kept, as stdin outputs are."""

    def __init__(self, max_chars: int) -> None:
        self.max_chars = max_chars
        self.cut = False

    def __call__(self, text: str) -> str:
        # The stored answer line keeps a NUL as a JSON escape, so the parsed text has
        # it raw; the page shows it as the symbol the stdin outputs are stored with.
        text = stored_text(text)
        if len(text) <= self.max_chars:
            return text
        self.cut = True
        return text[: self.max_chars]


def _as_json(value: Any) -> str:
    # Not ASCII-escaped, so "Đorđe" stays readable. Indented, keys in the teacher's order.
    return json.dumps(value, ensure_ascii=False, indent=2)


def _rows_json(rows: Any) -> str:
    """Rows of a db_check, one row per line: indenting every value would take a line
    each and bury the rows."""
    if not rows:
        return json.dumps(rows, ensure_ascii=False)
    lines = [json.dumps(row, ensure_ascii=False) for row in rows]
    return "[\n  " + ",\n  ".join(lines) + "\n]"


def _returned_body(expect: Expect, response: HarnessResponse) -> str:
    """The body as returned; indented only when the step expects JSON and it parses."""
    if expect.expects_json:
        try:
            return _as_json(json.loads(response.text))
        except (ValueError, RecursionError):
            pass
    return response.text


def web_case_view(
    case: HttpCase, outcome: str, output: str | None, max_chars: int
) -> WebCaseView:
    """The case with its marks. `outcome` and `output` are the stored result's.

    Only a passed or failed result was compared; any other outcome (a crash, a limit)
    shows the steps as sent. A passed or failed result the judge no longer agrees with
    (the teacher changed the case after the run) is shown as sent, and says so.
    """
    trim = _Trimmer(max_chars)
    verdict = case_verdict(case, output or "")
    answer = verdict.answer
    # correct_mle: right answers over the memory limit; the judge compared them.
    was_compared = outcome in ("passed", "failed", "correct_mle")
    # A compared result with no readable answer, or one the judge no longer reads the
    # same way, was judged against other steps.
    changed = was_compared and (
        answer is None
        or verdict.verdict != ("wrong" if outcome == "failed" else "right")
    )
    if answer is None or not was_compared or changed:
        steps = [
            _step_view(n, step, None, None, trim)
            for n, step in enumerate(case.steps, 1)
        ]
        return WebCaseView(steps, _db_view(case, None, None, trim), changed, trim.cut)
    steps = [
        _step_view(
            number,
            step,
            answer.responses[number - 1],
            verdict.steps[number - 1],
            trim,
            answer.truncated,
        )
        for number, step in enumerate(case.steps, start=1)
    ]
    db = _db_view(case, answer, verdict.db_mark, trim)
    return WebCaseView(steps, db, False, trim.cut)


def _step_view(
    number: int,
    step: HttpStep,
    response: HarnessResponse | None,
    verdict: StepVerdict | None,
    trim: _Trimmer,
    truncated: bool = False,
) -> StepView:
    parts: list[PartView] = []
    if step.expect is not None:
        parts = _parts(step.expect, response, verdict, trim, truncated)
    return StepView(
        number=number,
        method=step.method,
        path=step.path,
        request=_request(step, trim),
        mark=verdict.mark if verdict else None,
        parts=parts,
    )


def _request(step: HttpStep, trim: _Trimmer) -> list[tuple[str, str]]:
    request: list[tuple[str, str]] = []
    for label, values in (
        (tr("Parametri upita"), step.query),
        (tr("Zaglavlja zahteva"), step.headers),
        (tr("Polja forme"), step.form),
    ):
        if values:
            request.append((label, trim(_as_json(values))))
    if step.json_body is not None:
        request.append((tr("JSON telo"), trim(_as_json(step.json_body))))
    return request


def _parts(
    expect: Expect,
    response: HarnessResponse | None,
    verdict: StepVerdict | None,
    trim: _Trimmer,
    truncated: bool,
) -> list[PartView]:
    """The parts a step compares. With an answer the status and the body are always
    shown (what the app returned matters even where the test names nothing); without
    one, only what the test expects."""
    differs = set(verdict.differs) if verdict else set()
    parts: list[PartView] = []
    if expect.status is not None or response is not None:
        returned = None if response is None else str(response.status)
        expected = None if expect.status is None else str(expect.status)
        parts.append(PartView(tr("Status"), expected, returned, "status" in differs))
    body_expected: str | None = None
    label, key = tr("Telo"), "text"
    if expect.expects_json:
        label, key = tr("Telo (JSON)"), "json"
        body_expected = trim(_as_json(expect.json_body))
    elif expect.text is not None:
        body_expected = trim(expect.text)
    if body_expected is not None or response is not None:
        returned = None if response is None else trim(_returned_body(expect, response))
        parts.append(PartView(label, body_expected, returned, key in differs))
    for name, value in (expect.headers or {}).items():
        returned = (
            None if response is None else _header_text(response, name, truncated, trim)
        )
        parts.append(
            PartView(
                tr("Zaglavlje %(name)s", name=name),
                value,
                returned,
                f"header:{name.lower()}" in differs,
            )
        )
    return parts


def _header_text(
    response: HarnessResponse, name: str, truncated: bool, trim: _Trimmer
) -> str:
    sent = [
        value
        for sent_name, values in response.headers.items()
        if sent_name.lower() == name.lower()
        for value in values
    ]
    if sent:
        return trim(", ".join(sent))
    # A cut answer may have left headers out: not the same as "not sent".
    return tr(NOT_IN_ANSWER if truncated else NOT_SENT)


def web_example_view(case: HttpCase, max_chars: int) -> WebCaseView:
    """The example on the assignment page (FR-31): the steps and what they expect."""
    trim = _Trimmer(max_chars)
    steps = [
        _step_view(number, step, None, None, trim)
        for number, step in enumerate(case.steps, start=1)
    ]
    return WebCaseView(steps, _db_view(case, None, None, trim), False, trim.cut)


def _db_view(
    case: HttpCase, answer: HarnessAnswer | None, mark: Mark | None, trim: _Trimmer
) -> DbView | None:
    check = case.db_check
    if check is None:
        return None
    expected = trim(_rows_json(check.rows))
    if answer is None:
        return DbView(check.query.strip(), expected, None, None, None)
    if answer.truncated:
        # Rows are cut last: a cut list would read as missing rows.
        note = tr(
            "Odgovori su popunili dozvoljeni ispis, pa vraćeni redovi mogu biti nepotpuni."
        )
        return DbView(check.query.strip(), expected, None, mark, note)
    if answer.db_error is not None:
        return DbView(
            check.query.strip(),
            expected,
            None,
            mark,
            tr("Upit nije uspeo: %(error)s", error=trim(answer.db_error)),
        )
    returned = None if answer.db_rows is None else trim(_rows_json(answer.db_rows))
    return DbView(check.query.strip(), expected, returned, mark, None)
