"""FR-62: backticked fragments in a hint are shown as code; everything stays escaped."""

import psycopg
import pytest
from flask.testing import FlaskClient
from staff_helpers import (
    add_hint,
    seed_assignment,
    seed_class_with_student,
    seed_submission,
    teacher_id_of,
)
from web_helpers import EMAIL

from hintrun.hint_view import hint_html

CODE = '<code class="hr-inline-code">'


def test_a_backticked_fragment_becomes_inline_code_without_backticks() -> None:
    html = str(hint_html("Proveri `range(n)` u petlji, pa `x` opet."))
    assert html == (f"Proveri {CODE}range(n)</code> u petlji, pa {CODE}x</code> opet.")


@pytest.mark.parametrize(
    "text",
    ["jedan ` zaostao", "`prvi\ndrugi`", "`` prazno"],
)
def test_unmatched_backticks_stay_as_they_are(text: str) -> None:
    assert "<code" not in str(hint_html(text))
    assert "`" in str(hint_html(text))


def test_html_outside_backticks_is_escaped() -> None:
    html = str(hint_html("<script>alert(1)</script> & \"q\" 's'"))
    assert "<script>" not in html
    assert "&lt;script&gt;" in html and "&amp;" in html and "&#34;q&#34;" in html


def test_html_inside_backticks_is_escaped_and_still_code() -> None:
    html = str(hint_html("vidi `<script>alert(1)</script>` i `a & b`"))
    assert "<script>" not in html
    assert f"{CODE}&lt;script&gt;alert(1)&lt;/script&gt;</code>" in html
    assert f"{CODE}a &amp; b</code>" in html


def test_a_backtick_cannot_open_an_attribute_or_tag() -> None:
    html = str(hint_html('`"><img src=x onerror=alert(1)>`'))
    assert "<img" not in html


TEXT = "Pogledaj `range(n)` i <script>alert(1)</script>."


def test_teacher_pages_show_the_fragment_as_code_and_escape_the_rest(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    class_id, student = seed_class_with_student(
        db, teacher_id_of(db, EMAIL), "MINE000001", "alma-01"
    )
    assignment = seed_assignment(db, class_id)
    submission = seed_submission(db, assignment, student, {"visible one": "failed"})
    hint = add_hint(db, submission, "shown", text=TEXT)

    pages = [
        f"/teacher/submission/{submission}",
        f"/teacher/assignment/{assignment}/hints",
        f"/teacher/hint/{hint}/better",
    ]
    for url in pages:
        body = logged_in_teacher.get(url).data.decode()
        assert f"{CODE}range(n)</code>" in body, url
        assert "`range(n)`" not in body, url
        assert "<script>alert(1)" not in body, url
        assert "&lt;script&gt;" in body, url
