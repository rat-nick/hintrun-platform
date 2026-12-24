"""Every page shows which role the user is in (base.html): a body class that colors the
header, and a labeled badge so color is never the only signal."""

import psycopg
from flask.testing import FlaskClient
from staff_helpers import make_admin, teacher_id_of
from web_helpers import EMAIL


def test_logged_out_pages_show_no_role(anon_client: FlaskClient) -> None:
    body = anon_client.get("/login").data.decode()
    assert 'class="role-' not in body
    assert "Prijavljeni ste kao" not in body


def test_student_pages_say_student(logged_in_student: FlaskClient) -> None:
    body = logged_in_student.get("/dashboard").data.decode()
    assert '<body hx-boost="true" class="role-student">' in body
    assert "Učenik" in body


def test_teacher_pages_say_teacher(logged_in_teacher: FlaskClient) -> None:
    for url in ("/teacher/", "/roster/import"):
        body = logged_in_teacher.get(url).data.decode()
        assert '<body hx-boost="true" class="role-teacher">' in body, url
        assert "Nastavnik" in body, url
        # The nav block reads the role variables set at the top of base.html; moving
        # them into a block would silently drop the logout button.
        assert "Odjavi se" in body, url


def test_admin_is_admin_on_every_staff_page(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    # The role follows the account: on teacher pages the admin still sees all classes.
    make_admin(db, teacher_id_of(db, EMAIL))
    for url in ("/teacher/", "/roster/import", "/admin/"):
        body = logged_in_teacher.get(url).data.decode()
        assert '<body hx-boost="true" class="role-admin">' in body, url
        assert "Administrator" in body, url
