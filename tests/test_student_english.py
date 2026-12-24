"""FR-85 (ticket 074): a student's pages and the messages about their code in English.

Until ticket 073 the class decides nothing, so these tests force English the way the
class rule will: by replacing the one decision function.
"""

import ast
import re
import signal
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg
import pytest
from flask import Flask
from flask.testing import FlaskClient
from test_student_pages import (
    _seed_assignment,
    _seed_result,
    _seed_submission,
    enrolled,  # noqa: F401  (fixture)
)

from hintrun import i18n
from hintrun.i18n import read_catalog
from hintrun.measures import mb_text
from hintrun.runner import KillReason
from hintrun.student_routes import (
    attempts_label,
    lines_label,
    thousands,
    visible_error_messages,
    when_text,
)
from hintrun.tracebacks import (
    _BUILD_STOPPED,
    _SIGILL_EXAMPLES,
    _SIGNAL_MEANINGS,
    NO_ANSWER_MESSAGE,
    CrashNotes,
    exit_message,
    translate_own_notes,
)

SERBIAN_LETTERS = re.compile("[čćžšđČĆŽŠĐ]")
SERBIAN_WORDS = re.compile(
    r"\b(pokušaj\w*|Predaj\w*|rešenj\w*|Rezultat|Savet|testov\w*|zadatak|zadatk\w*)\b"
)
SRC = Path(__file__).resolve().parent.parent / "src" / "hintrun"
TEST_FILE = """\
cases:
  - name: one number
    input: |
      5
    expected_output: |
      5
"""


@pytest.fixture
def english(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(i18n, "_decide_language", lambda: "en")


def _visible_text(html: str) -> str:
    """The page without the parts that are not wording (markup, code, teacher text)."""
    html = re.sub(r"<(script|style|pre)\b.*?</\1>", "", html, flags=re.DOTALL)
    return re.sub(r"<[^>]+>", " ", html)


def _assert_english(html: str) -> None:
    text = _visible_text(html)
    assert not SERBIAN_LETTERS.search(text), SERBIAN_LETTERS.search(text)
    assert not SERBIAN_WORDS.search(text), SERBIAN_WORDS.search(text)


def test_a_failing_attempt_reads_in_english_on_every_student_page(
    english: None,
    enrolled: FlaskClient,  # noqa: F811
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)
    class_row = db.execute(
        "SELECT class_id FROM assignments WHERE id = %s", (assignment_id,)
    ).fetchone()
    assert class_row is not None
    class_id = class_row[0]
    db.execute(
        "UPDATE assignments SET test_file = %s WHERE id = %s",
        (TEST_FILE, assignment_id),
    )
    submission_id = _seed_submission(db, assignment_id, student_id)
    _seed_result(db, submission_id, "one number", "failed", output="6\n")
    db.execute(
        "INSERT INTO test_results (submission_id, test_name, outcome, output, "
        "duration_ms, stderr_tail, hidden) VALUES (%s, 'crash', 'error', '', 5, %s, FALSE)",
        (
            submission_id,
            (
                'Traceback (most recent call last):\n  File "solution.py", line 1\n'
                "ValueError: x\nProgram je završio rad sa izlaznim kodom 1 umesto 0.\n"
            ),
        ),
    )
    db.commit()

    pages = {
        "dashboard": enrolled.get("/dashboard", follow_redirects=True),
        "class": enrolled.get(f"/class/{class_id}"),
        "assignment": enrolled.get(f"/assignment/{assignment_id}"),
        "attempts": enrolled.get(f"/assignment/{assignment_id}/attempts"),
        "result": enrolled.get(f"/results/{submission_id}"),
    }
    for name, response in pages.items():
        assert response.status_code == 200, name
        html = response.get_data(as_text=True)
        assert '<html lang="en">' in html, name
        _assert_english(html)

    result = pages["result"].get_data(as_text=True)
    assert "tests passed" in result
    assert "The program finished with exit code 1 instead of 0." in result
    assert "Ask for a hint" in result or "Fix this solution" in result
    assignment = pages["assignment"].get_data(as_text=True)
    assert "Submit solution" in assignment
    # The editor's own texts follow the page language (static JavaScript reads these).
    assert 'data-exit-text="Press Tab to leave the editor."' in assignment
    assert 'data-count-text="{n} / {max} characters"' in assignment
    assert 'data-number-locale="en-US"' in assignment
    assert 'data-copied-text="Copied"' in assignment or "data-copy" not in assignment


def test_serbian_pages_keep_their_texts(
    enrolled: FlaskClient,  # noqa: F811
    valid_class_code: str,
    db: psycopg.Connection,
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)
    html = enrolled.get(f"/assignment/{assignment_id}").get_data(as_text=True)
    assert 'data-exit-text="Pritisni Tab da izađeš iz editora."' in html
    assert 'data-count-text="{n} / {max} znakova"' in html
    assert 'data-number-locale="sr-Latn-RS"' in html
    assert "Predaj rešenje" in html


def test_every_own_note_of_the_worker_has_an_english_line() -> None:
    serbian_notes = [
        exit_message(3, "", ""),
        exit_message(-99, "", ""),
        exit_message(-signal.SIGUSR1, "", ""),
        exit_message(
            -signal.SIGABRT,
            "terminate called after throwing an instance of 'std::out_of_range'\n",
            "c",
        ),
        NO_ANSWER_MESSAGE,
        *_BUILD_STOPPED.values(),
    ]
    crash_notes: tuple[CrashNotes, ...] = ("", "assembly", "c")
    for killed_by in _SIGNAL_MEANINGS:
        for notes in crash_notes:
            serbian_notes.append(exit_message(-killed_by, "", notes))
    assert set(_SIGILL_EXAMPLES) == set(crash_notes)
    for note in serbian_notes:
        assert note is not None
        english = translate_own_notes(note)
        assert english != note
        assert not SERBIAN_LETTERS.search(english), english
        assert "Program je" not in english, english
        assert "izuzetak" not in english, english
    assert (
        translate_own_notes("Program je završio rad sa izlaznim kodom 2 umesto 0.")
        == "The program finished with exit code 2 instead of 0."
    )
    assert translate_own_notes(
        "terminate called\nProgram je prekinut signalom SIGABRT: izuzetak std::out_of_range"
        " je bačen, a nijedan try/catch ga nije uhvatio."
    ).endswith(
        "The program was stopped by the signal SIGABRT: the exception std::out_of_range"
        " was thrown and no try/catch caught it."
    )


def test_a_compiler_position_reads_line_not_red() -> None:
    assert (
        translate_own_notes("red 6: error: invalid combination")
        == "line 6: error: invalid combination"
    )


def test_attribute_texts_of_the_assignment_page_are_english_too(
    english: None,
    enrolled: FlaskClient,  # noqa: F811
    valid_class_code: str,
    db: psycopg.Connection,
) -> None:
    assignment_id = _seed_assignment(db, valid_class_code)
    html = enrolled.get(f"/assignment/{assignment_id}").get_data(as_text=True)
    attributes = " ".join(
        re.findall(r'(?:aria-label|title|data-[a-z-]*text)="([^"]*)"', html)
    )
    assert not SERBIAN_LETTERS.search(attributes), attributes
    assert "Kopiraj" not in attributes and "Putanja" not in attributes


def test_a_python_traceback_is_left_as_it_is() -> None:
    traceback = (
        'Traceback (most recent call last):\n  File "solution.py", line 2\nNameError: x'
    )
    assert translate_own_notes(traceback) == traceback


def test_build_stopped_reasons_are_all_covered() -> None:
    reasons: tuple[KillReason, ...] = ("time", "memory", "output")
    assert set(_BUILD_STOPPED) == set(reasons)


def test_counts_times_and_numbers_follow_the_page_language(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    moment = datetime(2020, 11, 16, 12, 5, tzinfo=UTC)
    zone = ZoneInfo("Europe/Belgrade")
    with app.test_request_context("/"):
        assert lines_label("a\nb\n") == "2 reda"
        assert attempts_label(1) == "1 pokušaj"
        assert thousands(20000) == "20.000"
        assert mb_text(8432) == "8,2"
        assert when_text(moment, zone) == "16. 11. u 13:05"
    monkeypatch.setattr(i18n, "_decide_language", lambda: "en")
    with app.test_request_context("/"):
        assert lines_label("a\nb\n") == "2 lines"
        assert lines_label("a\n") == "1 line"
        assert attempts_label(1) == "1 attempt"
        assert attempts_label(3) == "3 attempts"
        assert thousands(20000) == "20,000"
        assert mb_text(8432) == "8.2"
        assert when_text(moment, zone) == "Nov 16 at 13:05"


def test_error_message_flags_do_not_depend_on_the_language(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hintrun.results import JudgeResult

    note = "Program je prekinut signalom SIGKILL: program je nasilno zaustavljen."
    result = JudgeResult(
        name="a",
        outcome="error",
        output="",
        duration_ms=1,
        stderr_tail=note,
        hidden=False,
    )
    monkeypatch.setattr(i18n, "_decide_language", lambda: "en")
    with app.test_request_context("/"):
        messages = visible_error_messages([result])
        message = messages[0] if messages else None
    assert message is not None
    assert message.text.startswith("The program was stopped by the signal SIGKILL")
    assert message.from_tool is False


def _literal_tr_messages() -> Iterator[tuple[str, str]]:
    for path in SRC.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "tr"
                and node.args
                and isinstance(node.args[0], ast.Constant)
            ):
                yield path.name, str(node.args[0].value)


def test_every_message_python_translates_has_an_english_text() -> None:
    catalog = read_catalog()
    messages = list(_literal_tr_messages())
    assert messages, "no tr() calls found"
    missing = [(file, text) for file, text in messages if text not in catalog]
    assert not missing, missing
    # The two the web labels pick between by a variable.
    from hintrun.web_result import NOT_IN_ANSWER, NOT_SENT

    assert NOT_SENT in catalog and NOT_IN_ANSWER in catalog
