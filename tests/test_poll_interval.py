"""NFR-17: web.poll_interval_s drives every poll of the result pages and the reference
check panel, and the no-JavaScript refresh (ticket 084). 0.4 is not the default, so a
value left in a template would show."""

import psycopg
import pytest
from flask.testing import FlaskClient
from staff_helpers import teacher_id_of
from test_result_polling import enrolled  # noqa: F401  (fixture)
from test_student_pages import _seed_assignment, _seed_submission
from test_teacher_reference_check import _assignment_with_check, _page
from test_teacher_submission_polling import _queued
from web_helpers import EMAIL


@pytest.fixture(autouse=True)
def _fast_polling(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HINTRUN_WEB__POLL_INTERVAL_S", "0.4")


def test_student_result_page_uses_the_configured_interval(
    enrolled: FlaskClient,  # noqa: F811
    valid_class_code: str,
    student_id: int,
    db: psycopg.Connection,
) -> None:
    submission_id = _seed_submission(
        db, _seed_assignment(db, valid_class_code), student_id, status="queued"
    )
    page = enrolled.get(f"/results/{submission_id}").data.decode()
    assert 'hx-trigger="every 0.4s"' in page
    assert "every 1s" not in page and "every 2s" not in page
    assert '<meta http-equiv="refresh" content="1">' in page


def test_teacher_submission_page_uses_the_configured_interval(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    submission_id = _queued(db, teacher_id_of(db, EMAIL))
    page = logged_in_teacher.get(f"/teacher/submission/{submission_id}").data.decode()
    assert 'hx-trigger="every 0.4s"' in page
    assert '<meta http-equiv="refresh" content="1">' in page


def test_reference_check_panel_uses_the_configured_interval(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    assignment_id = _assignment_with_check(db, teacher_id_of(db, EMAIL))
    page = _page(logged_in_teacher, assignment_id)
    assert 'hx-trigger="every 0.4s"' in page
    assert '<meta http-equiv="refresh" content="1">' in page


def test_the_interval_must_be_positive(monkeypatch: pytest.MonkeyPatch) -> None:
    from conftest import REPO_CONFIG

    from hintrun.config import load_settings

    monkeypatch.setenv("HINTRUN_WEB__POLL_INTERVAL_S", "0")
    with pytest.raises(ValueError):
        load_settings(REPO_CONFIG)
