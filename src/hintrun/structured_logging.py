"""Structured logging for monitoring (D42).

Why this exists: students are minors, so a log line must never be able to carry their
code, names, usernames or IP addresses, even by a careless call. Three rules make that
structural instead of a matter of discipline:

1. Events carry only fields whose names are in ALLOWED_FIELDS (ids, counts, timings),
   and a text value must be a short token (LIST_FIELDS: a list of them). Anything else is dropped and flagged.
2. Tracebacks are never written, only the exception's type. An exception message can
   quote row data (a database error names the conflicting username).
3. Request access lines (which contain IP addresses) are switched off.

Output is text for a terminal or one JSON object per line for monitoring, chosen by
config (`logging.format`). The JSON keys are a contract for dashboards and alerts:
change an event or field name only on purpose.
"""

import json
import logging
import re
import sys
from datetime import UTC, datetime
from typing import Any

from hintrun.config import LoggingConfig

# Internal ids, counts, timings and fixed vocabularies. Never a name, a username, an
# email, a password, code or free text. Add a field here only after asking whether it
# can identify a student.
ALLOWED_FIELDS = frozenset(
    {
        # who and what (internal ids)
        "submission_id",
        "assignment_id",
        "source_assignment_id",  # the assignment a copy was made from (FR-38)
        "class_id",
        "student_id",
        "teacher_id",
        "actor_id",  # the teacher or admin who did something
        "hint_id",
        "rating_id",
        "job_id",
        "check_id",  # a reference check (FR-82)
        "draft_id",  # an assignment draft (FR-90)
        "run_id",  # an assignment AI run (FR-115)
        "change_id",  # an accepted AI change that was undone (FR-118)
        "entry_id",  # a waitlist entry (FR-95); never its email, name or institution
        # counts and timings
        "attempts",
        "removed",
        "added",  # generated tests added to an assignment (FR-116)
        "added_visible",
        "kept",  # tests kept and switched off by "Sačuvaj testove" (FR-116)
        "switched_off",
        "students_total",  # roster import (FR-29)
        "students_created",
        "students_to_create",  # roster preview (FR-112)
        "classes_selected",
        "enrollments_added",
        "entries",  # how many waitlist entries an admin export held (FR-95)
        "concurrency",  # job threads in the worker (D45)
        "signal",  # what stopped the worker (SIGTERM, SIGINT; worker_stopping)
        "ready_container",  # whether run_ms ran in a container started earlier (NFR-18)
        "hint_threads",  # hint threads in the worker (D45)
        "passed",
        "total",
        "queue_wait_ms",
        "run_ms",
        "slowest_case_ms",
        "total_ms",
        "steps",  # a draft's recorded LLM and tool calls (FR-90)
        "duration_ms",
        "case_index",  # a case's position in the test file, never its name (D39)
        "exit_code",  # how a case's program ended
        "latency_ms",
        "input_tokens",
        "output_tokens",
        # money, as a decimal string (a float would pick up binary rounding error)
        "cost",
        "currency",
        # fixed vocabularies
        "thread",  # a worker job thread's name, "job-0" .. (D45)
        "status",
        "outcome",
        "reason",
        "rating",
        "action",  # an assignment AI run's action (FR-115, `queue.ACTION_NAMES`)
        "choice",  # a hint request's choice: none, visible or hidden, never a name (FR-87)
        "target_differs_from_choice",  # the hint is about another test than the chosen
        "model",
        "prompt_version",
        "temperature",
        "leak_check_passed",
        "verified",  # whether the job confirmed a draft (FR-90)
        "used_reference_solution",
        "test_file_changed",
        "new",  # whether a waitlist signup made a new entry or updated one (FR-95)
        "editor_completion",  # the assignment's completion setting, true/false (FR-93)
        "hints_enabled",  # the assignment's hints setting, true/false (FR-96)
        # an assignment's lesson day, yyyy-mm-dd or none, and whether an edit moved it
        # (FR-103); a class's day, not a student's
        "lesson_date",
        "lesson_date_changed",
        "language",  # a language profile's name from config.toml (FR-51)
        "ui_language",  # a class's page language, "sr" or "en" (FR-85)
        # sandbox version check (NFR-13): the image tag from config, short sha256
        # prefixes of runner.py, and the fixed command that rebuilds the image
        "image",
        "worker_runner",
        "image_runner",
        "fix",
    }
)

# Fields whose value is a list of tokens or numbers, one per case in the test file's
# order: a reference check logs every case on one line (FR-82). Never case names (D39).
LIST_FIELDS = frozenset({"case_outcomes", "case_durations_ms"})

# A text value must look like a fixed token ("done", "gpt-4o-mini", "0.0012"). No
# spaces, so a sentence, a line of code or a full name cannot pass.
_TOKEN = re.compile(r"[A-Za-z0-9_.:\-]{1,64}")

# Added to the root logger by configure_logging, so it can replace its own handler
# without touching handlers it did not install (pytest's caplog, for example).
HANDLER_MARK = "_hintrun_handler"


def clean_fields(fields: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Split `fields` into what may be logged and the names that were refused.

    Only names are reported for refused fields, never their values.
    """
    kept: dict[str, Any] = {}
    refused: list[str] = []
    for name, value in fields.items():
        if name in LIST_FIELDS and _is_list_of_tokens(value):
            kept[name] = list(value)
        elif name in ALLOWED_FIELDS and _is_token(value):
            kept[name] = value
        else:
            refused.append(name)
    return kept, refused


def _is_token(value: object) -> bool:
    return (
        value is None
        or isinstance(value, bool | int | float)
        or (isinstance(value, str) and _TOKEN.fullmatch(value) is not None)
    )


def _is_list_of_tokens(value: object) -> bool:
    return isinstance(value, list | tuple) and all(
        item is not None and _is_token(item) for item in value
    )


def _text_value(value: Any) -> str:
    if isinstance(value, list):
        return ",".join(str(item) for item in value)
    return str(value)


def log_event(
    logger: logging.Logger, event: str, *, level: int = logging.INFO, **fields: Any
) -> None:
    """Log one named event with allowed fields.

    A refused field does not raise (a logging call must never break a request or a
    job). It is dropped, and the line carries `dropped=<names>` so it is noticed; the
    tests fail on any such line.
    """
    kept, refused = clean_fields(fields)
    parts = [event, *(f"{name}={_text_value(value)}" for name, value in kept.items())]
    if refused:
        parts.append(f"dropped={','.join(refused)}")
    logger.log(
        level,
        " ".join(parts),
        extra={"event": event, "fields": kept, "dropped": refused},
    )


def _exception_type(record: logging.LogRecord) -> str | None:
    if record.exc_info and record.exc_info[0] is not None:
        return record.exc_info[0].__name__
    return None


class TextFormatter(logging.Formatter):
    """The default text line, but with the exception's type instead of a traceback."""

    def format(self, record: logging.LogRecord) -> str:
        line = super().format(
            _without_traceback(record),
        )
        exc_type = _exception_type(record)
        return f"{line} exc_type={exc_type}" if exc_type else line


class JsonFormatter(logging.Formatter):
    """One JSON object per line: ts, level, logger, then event and its fields.

    Lines that were not made with log_event keep their text in `msg`. Newlines inside
    any value are escaped by json.dumps, so a value can never start a second line.
    """

    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(
                timespec="milliseconds"
            ),
            "level": record.levelname,
            "logger": record.name,
        }
        event = getattr(record, "event", None)
        if event is None:
            entry["msg"] = record.getMessage()
        else:
            entry["event"] = event
            entry.update(getattr(record, "fields", {}))
            dropped = getattr(record, "dropped", None)
            if dropped:
                entry["dropped"] = dropped
        exc_type = _exception_type(record)
        if exc_type:
            entry["exc_type"] = exc_type
        return json.dumps(entry, ensure_ascii=False, default=str)


def _without_traceback(record: logging.LogRecord) -> logging.LogRecord:
    """A copy of the record with no exception text, so no traceback is formatted."""
    clean = logging.makeLogRecord(record.__dict__)
    clean.exc_info = None
    clean.exc_text = None
    clean.stack_info = None
    return clean


def configure_logging(config: LoggingConfig) -> None:
    """Set up the root logger. Safe to call again: it replaces only its own handler."""
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, HANDLER_MARK, False):
            root.removeHandler(handler)

    handler = logging.StreamHandler(sys.stdout)
    setattr(handler, HANDLER_MARK, True)
    if config.format == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(
            TextFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
        )
    root.addHandler(handler)
    root.setLevel(config.level)

    # Werkzeug logs one INFO line per request with the client's IP address (CLAUDE.md:
    # never log IPs). httpx logs every outgoing request and is only noise.
    for noisy in ("werkzeug", "httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
