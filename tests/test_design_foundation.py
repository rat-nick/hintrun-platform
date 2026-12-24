"""Design foundation (ticket 001): one stylesheet, self-hosted fonts, the shared
header, and the login and password pages built on them."""

import re
from pathlib import Path

import psycopg
from flask import Flask, url_for
from flask.testing import FlaskClient
from staff_helpers import make_admin, teacher_id_of
from web_helpers import (
    EMAIL,
    PASSWORD,
    USERNAME,
    csrf_token_for,
    log_in,
    post_form,
    seed_student,
)

from hintrun.app import _add_static_version

ROOT = Path(__file__).parent.parent


def header_of(body: str) -> str:
    match = re.search(r'<header class="hr-header">.*?</header>', body, re.DOTALL)
    assert match, "no header on the page"
    return match.group(0)


def test_stylesheet_is_served_with_the_design_tokens(anon_client: FlaskClient) -> None:
    response = anon_client.get("/static/style.css")

    assert response.status_code == 200
    css = response.data.decode()
    assert "--primary:" in css and "--hint-mark:" in css
    assert "prefers-color-scheme: dark" in css
    # Self-hosted only: a request to another host would send students' IPs there.
    assert "@import" not in css
    assert not re.search(r"url\(\s*['\"]?https?:", css)


def assert_fonts_preloaded(client: FlaskClient, path: str) -> None:
    head = client.get(path).data.decode().split('<link rel="stylesheet"')[0]
    for name in (
        "AtkinsonHyperlegibleNext-Variable",
        "AtkinsonHyperlegibleMono-Variable",
    ):
        assert (ROOT / f"src/hintrun/static/fonts/{name}.woff2").exists()
        # Unversioned, like the @font-face URL, or the browser fetches it twice.
        link = (
            '<link rel="preload" as="font" type="font/woff2" crossorigin '
            f'href="/static/fonts/{name}.woff2">'
        )
        assert link in head, (path, name)


def test_fonts_are_preloaded_for_anonymous_visitors(anon_client: FlaskClient) -> None:
    assert_fonts_preloaded(anon_client, "/login")


def test_fonts_are_preloaded_for_a_student_and_never_swap(
    logged_in_student: FlaskClient,
) -> None:
    assert_fonts_preloaded(logged_in_student, "/dashboard")

    css = (ROOT / "src/hintrun/static/style.css").read_text()
    assert "font-display: swap" not in css
    assert css.count("font-display: optional") == 2


def test_both_fonts_and_their_license_are_served(anon_client: FlaskClient) -> None:
    css = anon_client.get("/static/style.css").data.decode()
    names = ("AtkinsonHyperlegibleNext-Variable", "AtkinsonHyperlegibleMono-Variable")
    for name in names:
        assert f"fonts/{name}.woff2" in css
        response = anon_client.get(f"/static/fonts/{name}.woff2")
        assert response.status_code == 200
        assert response.data[:4] == b"wOF2"
    license_url = "/static/fonts/OFL-atkinson-hyperlegible.txt"
    assert anon_client.get(license_url).status_code == 200


def test_pages_declare_serbian_and_load_no_external_resources(
    anon_client: FlaskClient,
) -> None:
    body = anon_client.get("/login").data.decode()

    assert '<html lang="sr-Latn">' in body
    assert 'name="viewport"' in body
    assert not re.search(r'(src|href)="https?://', body)


# --- the header ---


def test_student_header(logged_in_student: FlaskClient) -> None:
    header = header_of(logged_in_student.get("/dashboard").data.decode())

    assert "Učenik" in header  # in the account link's label and tooltip
    assert "Moji predmeti" in header
    assert ">Lozinka</a>" not in header  # moved to Moj nalog (ticket 132)
    assert 'href="/account"' in header
    assert "Kursevi" not in header
    assert "Administracija" not in header
    assert "Admin</span>" not in header
    # Students see their own name and initials (FR-100).
    assert "hr-header__name" in header and "hr-avatar" in header
    assert 'aria-label="Odjavi se"' in header


def test_teacher_header(logged_in_teacher: FlaskClient) -> None:
    header = header_of(logged_in_teacher.get("/teacher/").data.decode())

    assert "Nastavnik" in header
    assert "hr-role--admin" not in header
    assert "Kursevi" in header and "Uvoz učenika" in header
    assert 'aria-current="page"' in header
    assert "Administracija" not in header
    assert "Moji predmeti" not in header
    assert "hr-header__name" in header


def test_admin_header_on_teacher_and_admin_pages(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    make_admin(db, teacher_id_of(db, EMAIL))
    for url in ("/teacher/", "/admin/"):
        header = header_of(logged_in_teacher.get(url).data.decode())
        assert "hr-role--admin" in header, url
        assert "Administrator" in header, url  # in the account link's label
        assert "Administracija" in header, url


def test_logout_is_a_post_form_with_a_csrf_token(
    logged_in_student: FlaskClient,
) -> None:
    header = header_of(logged_in_student.get("/dashboard").data.decode())

    form = re.search(
        r'<form method="post" action="/logout" hx-boost="false">(.*?)</form>',
        header,
        re.DOTALL,
    )
    assert form, "logout must be a POST form"
    assert 'name="csrf_token"' in form.group(1)
    assert "Odjavi se" in form.group(1)
    assert logged_in_student.get("/logout").status_code == 405


def test_logout_without_a_token_is_refused(logged_in_student: FlaskClient) -> None:
    assert logged_in_student.post("/logout").status_code == 400


def test_login_page_header_has_only_the_brand_and_the_language_switch(
    anon_client: FlaskClient,
) -> None:
    # Since FR-85 the header is drawn for visitors, for the language switch.
    body = anon_client.get("/login").data.decode()

    assert "hr-header__inner" in body
    assert "/language/en" in body
    assert "Odjavi se" not in body
    assert "hr-header__nav" not in body


# --- S-1 login ---


def test_failed_login_prefixes_the_title_and_refills_only_the_username(
    anon_client: FlaskClient, db: psycopg.Connection
) -> None:
    seed_student(db)

    response = log_in(anon_client, USERNAME, "wrong password")
    body = response.data.decode()

    assert "<title>Greška: Prijava" in body
    assert 'role="alert"' in body
    assert "Korisničko ime ili lozinka nisu tačni." in body
    assert re.search(rf'name="username"[^>]*value="{USERNAME}"', body)
    assert "wrong password" not in body


def test_login_page_title_has_no_error_prefix_on_first_load(
    anon_client: FlaskClient,
) -> None:
    assert "<title>Prijava" in anon_client.get("/login").data.decode()


# --- S-2 password change ---


def test_password_page_shows_the_rules_before_typing(
    logged_in_student: FlaskClient,
) -> None:
    body = logged_in_student.get("/password").data.decode()

    assert 'class="hr-rules"' in body
    assert 'aria-describedby="pravila"' in body
    assert "is-broken" not in body
    assert "hr-errors" not in body
    assert "<title>Izaberi" in body


def test_refused_password_change_shows_summary_and_marks_the_broken_rule(
    anon_client: FlaskClient, db: psycopg.Connection
) -> None:
    seed_student(db, must_change_password=True)
    log_in(anon_client, USERNAME)
    rejected = "ščćđž lozinka"

    response = post_form(
        anon_client,
        "/password",
        {"current_password": PASSWORD, "password": rejected, "confirmation": rejected},
    )
    body = response.data.decode()

    assert response.status_code == 400
    assert "<title>Greška: Izaberi" in body
    assert 'class="hr-errors"' in body
    assert 'href="#nova"' in body
    assert 'class="is-broken"' in body
    assert "Ovo pravilo nije ispunjeno" in body
    # No field is refilled, not even the rejected password.
    assert "ščćđž" not in body
    assert not re.search(r'<input[^>]*type="password"[^>]*value=', body)


def test_wrong_current_password_points_at_that_field(
    anon_client: FlaskClient, db: psycopg.Connection
) -> None:
    seed_student(db, must_change_password=True)
    log_in(anon_client, USERNAME)
    fine = "a fine new one"

    body = post_form(
        anon_client,
        "/password",
        {"current_password": "not it", "password": fine, "confirmation": fine},
    ).data.decode()

    assert 'href="#trenutna"' in body
    assert "Trenutna lozinka nije tačna." in body


def test_csrf_token_still_comes_with_the_login_form(anon_client: FlaskClient) -> None:
    token = csrf_token_for(anon_client)
    assert f'value="{token}"' in anon_client.get("/login").data.decode()


def test_spaces_only_password_marks_a_rule_as_broken(
    anon_client: FlaskClient, db: psycopg.Connection
) -> None:
    seed_student(db, must_change_password=True)
    log_in(anon_client, USERNAME)
    blank = " " * 10

    body = post_form(
        anon_client,
        "/password",
        {"current_password": PASSWORD, "password": blank, "confirmation": blank},
    ).data.decode()

    assert "nije sastavljena samo od razmaka" in body
    assert 'class="is-broken"' in body


def test_forced_password_change_shows_no_link_to_the_classes(
    anon_client: FlaskClient, db: psycopg.Connection
) -> None:
    seed_student(db, must_change_password=True)
    log_in(anon_client, USERNAME)

    header = header_of(anon_client.get("/password").data.decode())

    assert "Moji predmeti" not in header
    assert "Odjavi se" in header


def test_nav_marks_the_section_on_sub_pages(logged_in_teacher: FlaskClient) -> None:
    # The import result is rendered by the POST endpoint; the section stays marked.
    header = header_of(logged_in_teacher.get("/roster/import").data.decode())
    assert re.search(r'aria-current="page"[^>]*>Uvoz učenika<', header)


def test_password_limits_in_the_page_come_from_passwords_py(
    logged_in_student: FlaskClient,
) -> None:
    from hintrun.passwords import MAX_LENGTH, MIN_LENGTH

    body = logged_in_student.get("/password").data.decode()
    assert f"ima od {MIN_LENGTH} do {MAX_LENGTH} znakova" in body
    assert f'maxlength="{MAX_LENGTH}"' in body


def test_static_urls_carry_a_stable_content_version(anon_client: FlaskClient) -> None:
    app = anon_client.application
    with app.test_request_context():
        first = url_for("static", filename="style.css")
        second = url_for("static", filename="style.css")
        font = url_for(
            "static", filename="fonts/AtkinsonHyperlegibleNext-Variable.woff2"
        )
    assert re.fullmatch(r"/static/style\.css\?v=[0-9a-f]{10}", first)
    assert first == second
    assert "?v=" in font


def test_static_version_changes_with_the_file_content(tmp_path: Path) -> None:
    (tmp_path / "a.css").write_text("one")
    app = Flask(__name__, static_folder=str(tmp_path))
    _add_static_version(app)
    with app.test_request_context():
        before = url_for("static", filename="a.css")
    other = Flask(__name__, static_folder=str(tmp_path))
    (tmp_path / "a.css").write_text("two")
    _add_static_version(other)
    with other.test_request_context():
        after = url_for("static", filename="a.css")
        missing = url_for("static", filename="nope.css")
    assert before != after
    assert "?v=" not in missing


def test_nginx_serves_static_files_as_immutable_with_security_headers() -> None:
    conf = (ROOT / "deploy/nginx/default.conf.template").read_text()
    block = conf.split("location /static/", 1)[1].split("location / {", 1)[0]
    assert "alias /srv/static/;" in block
    assert "public, max-age=31536000, immutable" in block
    assert "access_log off;" in block
    assert "proxy_pass" not in block
    for header in ("Strict-Transport-Security", "X-Content-Type-Options"):
        assert header in block
    assert "/srv/static:ro" in (ROOT / "compose.yaml").read_text()


def test_gunicorn_is_threaded_with_env_configured_sizes() -> None:
    dockerfile = (ROOT / "deploy/Dockerfile.app").read_text()
    assert "--worker-class gthread" in dockerfile
    assert "${WEB_WORKERS:-2}" in dockerfile and "${WEB_THREADS:-4}" in dockerfile
    assert "WEB_THREADS" in (ROOT / ".env.example").read_text()
    assert "WEB_THREADS" in (ROOT / "compose.yaml").read_text()


def test_the_header_shows_initials_and_the_theme_menu(
    logged_in_teacher: FlaskClient,
) -> None:
    header = header_of(logged_in_teacher.get("/teacher/").data.decode())

    assert re.search(
        r'<span class="hr-avatar" aria-hidden="true">\w{1,2}</span>', header
    )
    assert 'aria-haspopup="menu"' in header
    assert header.count('role="menuitemradio"') == 3
    # Without JavaScript the Tema control is a link to Moj nalog.
    assert re.search(
        r'<a class="hr-iconbtn hr-tip" data-theme-fallback href="/account"', header
    )


def test_a_visitor_header_has_theme_language_and_login(
    anon_client: FlaskClient,
) -> None:
    header = header_of(anon_client.get("/").data.decode())

    assert 'aria-haspopup="menu"' in header
    assert ">EN</a>" in header
    assert 'href="/login"' in header and ">Prijava</a>" in header
    assert "hr-avatar" not in header
