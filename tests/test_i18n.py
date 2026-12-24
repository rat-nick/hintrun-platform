"""FR-85 (ticket 072): the shared layout and login in Serbian or English by a cookie."""

import psycopg
from flask.testing import FlaskClient
from staff_helpers import make_admin, teacher_id_of
from web_helpers import EMAIL, post_form

from hintrun.i18n import CATALOG_PATH, LOCALE_DIR, read_catalog, template_texts

TEMPLATES = LOCALE_DIR.parent / "templates"


def test_without_a_choice_the_login_page_is_serbian(anon_client: FlaskClient) -> None:
    html = anon_client.get("/login").get_data(as_text=True)
    assert '<html lang="sr-Latn">' in html
    assert "Prijavi se" in html
    assert "Log in" not in html


def test_the_switch_sets_a_cookie_and_the_page_follows(
    anon_client: FlaskClient,
) -> None:
    html = anon_client.get("/login").get_data(as_text=True)
    assert 'href="/language/en?next=/login"' in html

    response = anon_client.get("/language/en?next=/login")
    assert response.status_code == 302
    assert response.headers["Location"] == "/login"

    english = anon_client.get("/login").get_data(as_text=True)
    assert '<html lang="en">' in english
    assert "Forgot your password?" in english
    assert "Prijavi se" not in english
    assert 'href="/language/sr?next=/login"' in english

    anon_client.get("/language/sr?next=/login")
    assert "Prijavi se" in anon_client.get("/login").get_data(as_text=True)


def test_the_switch_does_not_redirect_off_site(anon_client: FlaskClient) -> None:
    for target in (
        "https://evil.example/",
        "//evil.example/",
        "/\t/evil.example",
        "/\n",
    ):
        response = anon_client.get("/language/en", query_string={"next": target})
        assert response.headers["Location"] == "/"


def test_an_unknown_language_is_not_found(anon_client: FlaskClient) -> None:
    assert anon_client.get("/language/de").status_code == 404


def test_a_teacher_gets_the_english_layout(logged_in_teacher: FlaskClient) -> None:
    logged_in_teacher.get("/language/en")
    page = logged_in_teacher.get("/teacher/").get_data(as_text=True)
    assert '<html lang="en">' in page
    assert "Log out" in page
    assert "Odjavi se" not in page


def test_a_logged_in_student_stays_serbian_without_the_switch(
    logged_in_student: FlaskClient,
) -> None:
    logged_in_student.set_cookie("lang", "en")
    html = logged_in_student.get("/", follow_redirects=True).get_data(as_text=True)
    assert '<html lang="sr-Latn">' in html
    assert "Odjavi se" in html
    assert "/language/" not in html


def test_every_template_string_has_an_english_translation() -> None:
    catalog = read_catalog()
    missing = {
        name: sorted(texts - catalog.keys())
        for name, texts in template_texts(TEMPLATES).items()
        if texts - catalog.keys()
    }
    assert not missing, f"no English translation in {CATALOG_PATH.name}: {missing}"


def test_the_completeness_check_sees_a_string_without_a_translation(
    tmp_path: object,
) -> None:
    from pathlib import Path

    folder = Path(str(tmp_path))
    (folder / "x.html").write_text('<p>{{ _("Nema prevoda") }}</p>', encoding="utf-8")
    assert template_texts(folder) == {"x.html": {"Nema prevoda"}}
    assert "Nema prevoda" not in read_catalog()


def test_a_page_answering_a_post_sends_the_switch_home(
    anon_client: FlaskClient,
) -> None:
    response = post_form(anon_client, "/login", {"username": "x", "password": ""})
    assert 'href="/language/en?next=/"' in response.get_data(as_text=True)


def test_admin_pages_stay_serbian_and_have_no_switch(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    make_admin(db, teacher_id_of(db, EMAIL))
    logged_in_teacher.set_cookie("lang", "en")
    html = logged_in_teacher.get("/admin/").get_data(as_text=True)
    assert '<html lang="sr-Latn">' in html
    assert "/language/" not in html
