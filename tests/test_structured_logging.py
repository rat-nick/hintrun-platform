"""Logs must never carry student data (D42): the formatter, the allowlist, and the
events the real routes write."""

import io
import json
import logging
import sys
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from conftest import REPO_CONFIG
from flask.testing import FlaskClient
from staff_helpers import (
    enroll,
    make_admin,
    seed_assignment,
    teacher_id_of,
)
from web_helpers import (
    EMAIL,
    PASSWORD,
    USERNAME,
    post_form,
    seed_class,
)

from hintrun.config import LoggingConfig, load_settings
from hintrun.structured_logging import (
    ALLOWED_FIELDS,
    HANDLER_MARK,
    JsonFormatter,
    TextFormatter,
    clean_fields,
    configure_logging,
    log_event,
)

LOGGER = logging.getLogger("hintrun.test")


def make_record(event: str, **fields: Any) -> logging.LogRecord:
    """The record log_event would create, captured instead of printed."""
    captured: list[logging.LogRecord] = []

    class Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            captured.append(record)

    logger = logging.getLogger("hintrun.capture")
    handler = Capture()
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    try:
        log_event(logger, event, **fields)
    finally:
        logger.removeHandler(handler)
    return captured[0]


def as_json(record: logging.LogRecord) -> dict[str, object]:
    line = JsonFormatter().format(record)
    assert "\n" not in line
    parsed = json.loads(line)
    assert isinstance(parsed, dict)
    return parsed


# --- the formatter ---


def test_json_line_has_the_monitoring_keys() -> None:
    entry = as_json(make_record("job_finished", job_id=7, queue_wait_ms=340, passed=4))

    assert entry["event"] == "job_finished"
    assert entry["level"] == "INFO"
    assert entry["job_id"] == 7
    assert entry["queue_wait_ms"] == 340
    assert entry["passed"] == 4
    assert str(entry["ts"]).endswith("+00:00")  # UTC, so lines sort across machines
    assert "dropped" not in entry


def test_json_line_of_a_plain_message_keeps_it_in_msg() -> None:
    record = logging.LogRecord(
        "x", logging.WARNING, __file__, 1, "job %s: lease lost", (5,), None
    )
    entry = as_json(record)
    assert entry["msg"] == "job 5: lease lost"
    assert "event" not in entry


def test_a_newline_in_a_message_cannot_start_a_second_line() -> None:
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "a\nb", (), None)
    # as_json asserts the formatted line has no newline.
    assert as_json(record)["msg"] == "a\nb"


def test_text_line_shows_the_fields() -> None:
    line = TextFormatter("%(levelname)s %(message)s").format(
        make_record("hint_rated", student_id=3, rating="helpful")
    )
    assert line == "INFO hint_rated student_id=3 rating=helpful"


# --- what may be logged ---


@pytest.mark.parametrize(
    "name", ["username", "name", "email", "password", "code", "ip", "hint_text"]
)
def test_a_field_that_is_not_on_the_list_is_dropped_and_flagged(name: str) -> None:
    entry = as_json(make_record("x", **{name: "SECRET_VALUE"}))

    assert "SECRET_VALUE" not in json.dumps(entry)
    assert entry["dropped"] == [name]


@pytest.mark.parametrize(
    "value",
    [
        "print(open('/etc/passwd').read())",  # code
        "Ana Anić",  # a name has a space
        "2526-1a-01 ana",  # a username plus text
        "a" * 65,  # too long to be a token
        "",
        ["list"],
        {"a": 1},
    ],
)
def test_an_allowed_field_with_free_text_is_dropped(value: object) -> None:
    kept, refused = clean_fields({"reason": value})
    assert kept == {}
    assert refused == ["reason"]


@pytest.mark.parametrize("value", ["done", "gpt-4o-mini", "0.0012", "v2", 5, 1.5, True])
def test_tokens_numbers_and_booleans_pass(value: object) -> None:
    assert clean_fields({"reason": value}) == ({"reason": value}, [])


def test_a_list_field_keeps_a_list_of_tokens_and_prints_it_with_commas() -> None:
    record = make_record("reference_check_finished", case_outcomes=["passed", "tle"])

    assert as_json(record)["case_outcomes"] == ["passed", "tle"]
    assert record.getMessage() == "reference_check_finished case_outcomes=passed,tle"


@pytest.mark.parametrize(
    "value", [["Ana Anić"], ["passed", "print(1)"], [None], ["a" * 65], "passed", [[1]]]
)
def test_a_list_field_with_free_text_or_no_list_is_dropped(value: object) -> None:
    assert clean_fields({"case_outcomes": value}) == ({}, ["case_outcomes"])


def test_the_allowed_names_have_no_name_like_field() -> None:
    # A guard on the list itself: adding one of these should be a conscious decision.
    risky = {"username", "name", "email", "password", "code", "ip", "text"}
    assert not (ALLOWED_FIELDS & risky)


def test_a_traceback_is_never_written_only_the_exception_type() -> None:
    # A database error message can quote row data, e.g. the conflicting username.
    try:
        raise ValueError("Key (username)=(2526-1a-01) already exists")
    except ValueError:
        record = logging.LogRecord(
            "x",
            logging.ERROR,
            __file__,
            1,
            "job 3 failed",
            (),
            sys.exc_info(),
        )

    json_line = JsonFormatter().format(record)
    text_line = TextFormatter("%(message)s").format(record)

    for line in (json_line, text_line):
        assert "2526-1a-01" not in line
        assert "Traceback" not in line
        assert "ValueError" in line


# --- setup ---


@pytest.fixture
def restore_logging() -> Iterator[None]:
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield
    root.handlers[:] = handlers
    root.setLevel(level)


def our_handlers() -> list[logging.Handler]:
    return [h for h in logging.getLogger().handlers if getattr(h, HANDLER_MARK, False)]


def test_configure_twice_leaves_one_handler_and_keeps_foreign_ones(
    restore_logging: None,
) -> None:
    foreign = logging.NullHandler()
    logging.getLogger().addHandler(foreign)

    configure_logging(LoggingConfig(format="json", level="INFO"))
    configure_logging(LoggingConfig(format="text", level="INFO"))

    assert len(our_handlers()) == 1
    assert isinstance(our_handlers()[0].formatter, TextFormatter)
    assert foreign in logging.getLogger().handlers  # pytest's caplog relies on this


def test_configured_json_output_is_one_parsable_line_per_event(
    restore_logging: None,
) -> None:
    configure_logging(LoggingConfig(format="json", level="INFO"))
    buffer = io.StringIO()
    our_handlers()[0].setStream(buffer)  # type: ignore[attr-defined]

    log_event(LOGGER, "a", job_id=1)
    log_event(LOGGER, "b", job_id=2)

    lines = buffer.getvalue().splitlines()
    assert [json.loads(line)["event"] for line in lines] == ["a", "b"]


def test_level_comes_from_the_config(restore_logging: None) -> None:
    configure_logging(LoggingConfig(format="json", level="WARNING"))
    assert logging.getLogger().level == logging.WARNING


def test_request_access_lines_with_ip_addresses_are_silenced(
    restore_logging: None,
) -> None:
    configure_logging(LoggingConfig(format="json", level="INFO"))
    buffer = io.StringIO()
    our_handlers()[0].setStream(buffer)  # type: ignore[attr-defined]

    logging.getLogger("werkzeug").info('203.0.113.9 - - "GET / HTTP/1.1" 200 -')

    assert buffer.getvalue() == ""


def test_format_comes_from_the_committed_config_and_can_be_overridden(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert load_settings(REPO_CONFIG).logging.format == "text"
    monkeypatch.setenv("HINTRUN_LOGGING__FORMAT", "json")
    assert load_settings(REPO_CONFIG).logging.format == "json"


def test_an_unknown_format_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HINTRUN_LOGGING__FORMAT", "xml")
    with pytest.raises(ValueError, match="format"):
        load_settings(REPO_CONFIG)


# --- the events the routes really write ---

NEW_PASSWORD = "brand new pass"
STUDENT_NAME = "Student One"  # the seeded student's name (web_helpers)
TEACHER_NAME = "Teacher One"


def events_logged(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if hasattr(r, "event")]


def test_staff_actions_log_ids_only_and_nothing_is_dropped(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    caplog: pytest.LogCaptureFixture,
) -> None:
    me = teacher_id_of(db, EMAIL)
    make_admin(db, me)
    class_id = seed_class(db, teacher_id=me, code="MINE000001")
    assignment_id = seed_assignment(db, class_id)
    student = db.execute(
        "INSERT INTO students (username, name, password_hash) "
        "VALUES (%s, %s, 'x') RETURNING id",
        (USERNAME, STUDENT_NAME),
    ).fetchone()
    assert student is not None
    enroll(db, student[0], class_id)

    with caplog.at_level(logging.INFO):
        post_form(logged_in_teacher, "/teacher/classes", {"name": "Tajna klasa"})
        post_form(
            logged_in_teacher,
            f"/teacher/assignment/{assignment_id}/open",
            {"open": "0"},
        )
        post_form(
            logged_in_teacher,
            f"/teacher/class/{class_id}/student/{student[0]}/password",
            {"password": NEW_PASSWORD, "confirmation": NEW_PASSWORD, "confirm": "1"},
        )
        post_form(
            logged_in_teacher,
            f"/teacher/assignment/{assignment_id}/archive",
            {"confirm": "1"},
        )
        post_form(logged_in_teacher, f"/teacher/assignment/{assignment_id}/restore")
        post_form(
            logged_in_teacher,
            "/admin/teachers",
            {
                "name": "Nova Nastavnica",
                "email": "nova@example.com",
                "password": NEW_PASSWORD,
                "confirmation": NEW_PASSWORD,
            },
        )

    names = [r.event for r in events_logged(caplog)]  # type: ignore[attr-defined]
    assert names == [
        "class_created",
        "assignment_closed",
        "student_password_reset",
        "assignment_archived",
        "assignment_restored",
        "teacher_created",
    ]
    assert not [r for r in events_logged(caplog) if r.dropped]  # type: ignore[attr-defined]
    for secret in (
        USERNAME,
        STUDENT_NAME,
        TEACHER_NAME,
        EMAIL,
        "nova@example.com",
        "Nova Nastavnica",
        "Tajna klasa",
        NEW_PASSWORD,
        PASSWORD,
    ):
        assert secret not in caplog.text, secret
