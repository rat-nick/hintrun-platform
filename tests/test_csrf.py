import psycopg
from flask import Flask
from flask.testing import FlaskClient
from web_helpers import csrf_token_for, read_session, seed_student


def test_login_without_token_returns_400(
    anon_client: FlaskClient, db: psycopg.Connection
) -> None:
    seed_student(db, username="test", password="test")
    response = anon_client.post(
        "/login", data={"username": "test", "password": "test"}
    )  # Should fail because no CSRF token is provided even though the student exists in the database

    assert response.status_code == 400
    assert read_session(anon_client) == {}


def test_login_with_wrong_token_returns_400(
    anon_client: FlaskClient, db: psycopg.Connection
) -> None:
    seed_student(db, username="test", password="test")
    anon_client.get("/login")  # This would normally set the CSRF token in the session
    response = anon_client.post(
        "/login",
        data={"username": "test", "password": "test", "csrf_token": "wrong_token"},
    )

    assert response.status_code == 400
    # The GET above issued a token, so the session is not empty; nobody is logged in.
    assert "user_id" not in read_session(anon_client)


# --- what must still work ---
#
# The tests above stop at "reject". These pin the other half, so a check that rejects
# every POST cannot pass.


def test_login_with_the_right_token_goes_through(
    anon_client: FlaskClient, db: psycopg.Connection
) -> None:
    student_id = seed_student(db, username="test", password="test")
    token = csrf_token_for(anon_client)

    response = anon_client.post(
        "/login",
        data={"username": "test", "password": "test", "csrf_token": token},
    )

    assert response.status_code == 302
    session = read_session(anon_client)
    assert session["user_id"] == student_id
    assert session["user_role"] == "student"


def test_wrong_password_with_the_right_token_is_a_login_failure_not_a_csrf_error(
    anon_client: FlaskClient, db: psycopg.Connection
) -> None:
    # 401 means the request got past the token check and reached authenticate().
    seed_student(db, username="test", password="test")
    token = csrf_token_for(anon_client)

    response = anon_client.post(
        "/login",
        data={"username": "test", "password": "wrong", "csrf_token": token},
    )

    assert response.status_code == 401


def test_login_form_carries_the_session_token(anon_client: FlaskClient) -> None:
    # The check is useless if the form does not send the token back.
    response = anon_client.get("/login")

    token = read_session(anon_client)["csrf_token"]
    assert isinstance(token, str)
    assert f'name="csrf_token" value="{token}"'.encode() in response.data


def test_roster_form_carries_the_session_token(logged_in_teacher: FlaskClient) -> None:
    response = logged_in_teacher.get("/roster/import")

    token = read_session(logged_in_teacher)["csrf_token"]
    assert isinstance(token, str)
    assert f'name="csrf_token" value="{token}"'.encode() in response.data


def test_token_does_not_change_between_pages_of_one_session(
    anon_client: FlaskClient,
) -> None:
    # A form opened in one tab must still work after another page is loaded.
    first = csrf_token_for(anon_client)
    second = csrf_token_for(anon_client)

    assert first == second


def test_two_sessions_get_different_tokens(app: Flask) -> None:
    first = csrf_token_for(app.test_client())
    second = csrf_token_for(app.test_client())

    assert first != second
    assert len(first) >= 32  # long enough that guessing it is not an option


def test_form_re_rendered_after_a_failed_login_still_carries_the_token(
    anon_client: FlaskClient, db: psycopg.Connection
) -> None:
    # Re-rendering the form after a failed login must still carry a usable token.
    seed_student(db, username="test", password="test")
    token = csrf_token_for(anon_client)

    response = anon_client.post(
        "/login",
        data={"username": "test", "password": "wrong", "csrf_token": token},
    )

    assert response.status_code == 401
    assert f'name="csrf_token" value="{token}"'.encode() in response.data


# --- no endpoint is exempt ---


def test_no_post_route_reaches_its_view_without_the_right_token(
    logged_in_student: FlaskClient, app: Flask
) -> None:
    # The views are replaced, so a 400 can only come from the token check: a view that
    # answers 400 itself cannot hide an exemption. JSON too: until ticket 047 a JSON
    # endpoint was exempt.
    csrf_token_for(logged_in_student)  # the session holds a token; the posts do not
    rules = [
        rule for rule in app.url_map.iter_rules() if "POST" in (rule.methods or ())
    ]
    assert rules
    for rule in rules:
        app.view_functions[rule.endpoint] = lambda **_: ("view reached", 200)
    adapter = app.url_map.bind("localhost")
    for rule in rules:
        url = adapter.build(rule.endpoint, dict.fromkeys(rule.arguments, 1), "POST")
        for body in ({"json": {"code": "x"}}, {"data": {"csrf_token": "wrong"}}):
            response = logged_in_student.post(url, **body)
            assert response.status_code == 400, url
            assert b"view reached" not in response.data, url
