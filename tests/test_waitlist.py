"""FR-95 (ticket 110): the waitlist form, its privacy notice and the admin list.

Every name and address here is invented.
"""

import csv
import datetime
import io
import logging
from collections.abc import Iterator
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg
import pytest
from conftest import REPO_CONFIG
from flask import Flask
from flask.testing import FlaskClient
from staff_helpers import make_admin, teacher_id_of
from web_helpers import EMAIL, post_form
from werkzeug.test import TestResponse

from hintrun.app import create_app
from hintrun.config import Settings, load_settings
from hintrun.waitlist import (
    MAX_EMAIL_CHARS,
    WaitlistEntry,
    email_problem,
    entries_csv,
    safe_cell,
)

HOLDER_NAME = "Petar Izmišljeni"
HOLDER_EMAIL = "lista@primer.test"
THANKS_URL = "/?prijava=ok#lista-cekanja"
VISITOR = {
    "email": "Ana.Primer@Skola.example",
    "name": "Ana Primer",
    "institution": "Gimnazija Primer",
    "role": "teacher",
    "message": "Imamo dva razreda.",
    "consent": "1",
}
PERSONAL = ("Ana.Primer", "Ana Primer", "Gimnazija Primer", "Imamo dva razreda")


@pytest.fixture
def app(db_url: str, monkeypatch: pytest.MonkeyPatch) -> Flask:
    """The app with the data holder configured, so the waitlist is open."""
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("HINTRUN_WAITLIST__HOLDER_NAME", HOLDER_NAME)
    monkeypatch.setenv("HINTRUN_WAITLIST__HOLDER_EMAIL", HOLDER_EMAIL)
    return create_app(load_settings(REPO_CONFIG))


@pytest.fixture
def closed_client(db_url: str, monkeypatch: pytest.MonkeyPatch) -> FlaskClient:
    monkeypatch.setenv("DATABASE_URL", db_url)
    return create_app(load_settings(REPO_CONFIG)).test_client()


@pytest.fixture(autouse=True)
def entries(db_url: str) -> Iterator[psycopg.Connection]:
    """A connection to look at the entries; empties the table after each test."""
    connection = psycopg.connect(db_url)
    try:
        yield connection
    finally:
        connection.rollback()
        connection.execute("TRUNCATE waitlist_entries")
        connection.commit()
        connection.close()


@pytest.fixture
def admin(logged_in_teacher: FlaskClient, db: psycopg.Connection) -> FlaskClient:
    make_admin(db, teacher_id_of(db, EMAIL))
    return logged_in_teacher


def sign_up(client: FlaskClient, **changes: str) -> TestResponse:
    client.get("/")  # a visitor's session gets its CSRF token from the page
    return post_form(client, "/waitlist", {**VISITOR, **changes})


def stored(entries: psycopg.Connection) -> list[tuple[object, ...]]:
    entries.rollback()  # see what the app committed since the last look
    return entries.execute(
        "SELECT email, name, institution, role, message, language,"
        " consented_at IS NOT NULL FROM waitlist_entries ORDER BY id"
    ).fetchall()


def insert_entry(
    entries: psycopg.Connection, email: str, created_at: str, **values: str
) -> int:
    row = entries.execute(
        "INSERT INTO waitlist_entries (email, name, institution, role, message,"
        " language, consented_at, created_at, updated_at)"
        " VALUES (%s, %s, %s, %s, %s, 'sr', %s, %s, %s) RETURNING id",
        (
            email,
            values.get("name", "Neko Primer"),
            values.get("institution", "Škola Primer"),
            values.get("role", "other"),
            values.get("message"),
            created_at,
            created_at,
            created_at,
        ),
    ).fetchone()
    entries.commit()
    assert row is not None
    return int(row[0])


# --- config -------------------------------------------------------------------------


def test_the_holder_defaults_to_empty_and_the_waitlist_is_closed() -> None:
    settings: Settings = load_settings(REPO_CONFIG)

    assert settings.waitlist.holder_name == ""
    assert settings.waitlist.holder_email == ""
    assert not settings.waitlist.is_open


def test_the_holder_comes_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HINTRUN_WAITLIST__HOLDER_NAME", f"  {HOLDER_NAME} ")
    monkeypatch.setenv("HINTRUN_WAITLIST__HOLDER_EMAIL", HOLDER_EMAIL)

    waitlist = load_settings(REPO_CONFIG).waitlist

    assert (waitlist.holder_name, waitlist.holder_email) == (HOLDER_NAME, HOLDER_EMAIL)
    assert waitlist.is_open


def test_one_value_alone_keeps_it_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HINTRUN_WAITLIST__HOLDER_EMAIL", HOLDER_EMAIL)
    monkeypatch.setenv("HINTRUN_WAITLIST__HOLDER_NAME", "   ")

    assert not load_settings(REPO_CONFIG).waitlist.is_open


# --- closed --------------------------------------------------------------------------


def test_closed_landing_keeps_the_section_text_and_shows_no_form(
    closed_client: FlaskClient,
) -> None:
    html = closed_client.get("/").get_data(as_text=True)

    assert "Ostavite podatke i javićemo Vam se" in html
    assert "Uskoro ovde možete da se prijavite." in html
    assert 'action="/waitlist' not in html


def test_closed_waitlist_refuses_a_post(
    closed_client: FlaskClient, entries: psycopg.Connection
) -> None:
    closed_client.get("/")
    assert post_form(closed_client, "/waitlist", VISITOR).status_code == 404
    assert stored(entries) == []


def test_closed_notice_says_so_and_names_nobody(closed_client: FlaskClient) -> None:
    html = closed_client.get("/privatnost").get_data(as_text=True)

    assert "Lista čekanja trenutno nije otvorena." in html
    assert "mailto:" not in html
    assert "Koliko dugo" not in html


# --- the form and the notice ---------------------------------------------------------


def test_open_landing_shows_the_form(anon_client: FlaskClient) -> None:
    html = anon_client.get("/").get_data(as_text=True)

    assert 'action="/waitlist#lista-cekanja"' in html
    for name in ("email", "name", "institution", "role", "message", "consent"):
        assert f'name="{name}"' in html
    for role in ("teacher", "school_leadership", "university", "other"):
        assert f'<option value="{role}">' in html
    assert 'href="/privatnost"' in html
    assert "Uskoro ovde" not in html


def test_the_notice_names_the_holder_and_what_is_kept(anon_client: FlaskClient) -> None:
    html = anon_client.get("/privatnost").get_data(as_text=True)

    assert f"Podatke čuva {HOLDER_NAME}." in html
    assert f'href="mailto:{HOLDER_EMAIL}"' in html
    for words in (
        "Šta čuvamo",
        "Ne čuvamo IP adresu",
        "ne šaljemo ih veštačkoj inteligenciji",
        "najduže dve godine",
        "kopiju svojih podataka, ispravku ili brisanje",
    ):
        assert words in html


def test_the_notice_in_english(anon_client: FlaskClient) -> None:
    anon_client.set_cookie("lang", "en")
    html = anon_client.get("/privatnost").get_data(as_text=True)

    assert f"The data is kept by {HOLDER_NAME}." in html
    assert "not sent to the AI" in html
    assert "at most two years" in html


# --- signing up ----------------------------------------------------------------------


def test_a_signup_is_stored_and_thanked_on_the_landing_page(
    anon_client: FlaskClient, entries: psycopg.Connection
) -> None:
    response = sign_up(anon_client)

    assert response.status_code == 303
    assert response.headers["Location"] == THANKS_URL
    assert stored(entries) == [
        (
            "Ana.Primer@Skola.example",
            "Ana Primer",
            "Gimnazija Primer",
            "teacher",
            "Imamo dva razreda.",
            "sr",
            True,
        )
    ]
    thanks = anon_client.get(THANKS_URL).get_data(as_text=True)
    assert "Hvala, prijava je primljena." in thanks
    assert 'action="/waitlist' not in thanks


def test_values_are_trimmed_and_an_empty_message_is_none(
    anon_client: FlaskClient, entries: psycopg.Connection
) -> None:
    sign_up(anon_client, email="  ana@skola.example ", name=" Ana ", message="   ")

    ((email, name, _, _, message, _, _),) = stored(entries)
    assert (email, name, message) == ("ana@skola.example", "Ana", None)


def test_a_line_break_counts_as_one_character(
    anon_client: FlaskClient, entries: psycopg.Connection
) -> None:
    """A browser allows 1000 characters with maxlength but sends each line break as CRLF."""
    message = (
        "\r\n".join(["x" * 98] * 10) + "\r\n" + "x" * 10
    )  # 1000 with LF, 1010 with CRLF

    response = sign_up(anon_client, message=message)

    assert response.headers["Location"] == THANKS_URL
    ((_, _, _, _, stored_message, _, _),) = stored(entries)
    assert stored_message == message.replace("\r\n", "\n")
    assert len(stored_message) == 1000


def test_the_page_language_is_stored(
    anon_client: FlaskClient, entries: psycopg.Connection
) -> None:
    anon_client.set_cookie("lang", "en")
    sign_up(anon_client)

    assert stored(entries)[0][5] == "en"
    thanks = anon_client.get(THANKS_URL).get_data(as_text=True)
    assert "Thank you, your signup has been received." in thanks


def test_the_same_email_in_another_case_updates_and_looks_the_same(
    anon_client: FlaskClient, entries: psycopg.Connection
) -> None:
    first = sign_up(anon_client)
    again = sign_up(
        anon_client,
        email="ana.primer@skola.EXAMPLE",
        institution="Gimnazija Druga",
        role="school_leadership",
        message="",
    )

    assert (again.status_code, again.headers["Location"], again.get_data()) == (
        first.status_code,
        first.headers["Location"],
        first.get_data(),
    )
    assert stored(entries) == [
        (
            "ana.primer@skola.EXAMPLE",
            "Ana Primer",
            "Gimnazija Druga",
            "school_leadership",
            None,
            "sr",
            True,
        )
    ]


def test_a_filled_honeypot_is_thanked_and_not_stored(
    anon_client: FlaskClient, entries: psycopg.Connection
) -> None:
    response = sign_up(anon_client, website="http://spam.example")

    assert response.status_code == 303
    assert response.headers["Location"] == THANKS_URL
    assert stored(entries) == []


def test_a_post_without_the_csrf_token_is_refused(
    anon_client: FlaskClient, entries: psycopg.Connection
) -> None:
    anon_client.get("/")

    assert anon_client.post("/waitlist", data=VISITOR).status_code == 400
    assert stored(entries) == []


# --- validation ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"email": ""}, "Upišite adresu e-pošte."),
        ({"email": "ana.skola.example"}, "Adresa e-pošte nije ispravna."),
        ({"email": "ana@skola"}, "Adresa e-pošte nije ispravna."),
        ({"email": "a" * 250 + "@x.rs"}, "Adresa e-pošte je predugačka."),
        ({"name": ""}, "Upišite ime i prezime."),
        ({"name": "x" * 201}, "Ime je predugačko (najviše 200 znakova)."),
        ({"institution": "  "}, "Upišite školu ili fakultet."),
        ({"institution": "x" * 201}, "Naziv ustanove je predugačak (najviše 200"),
        ({"role": "admin"}, "Izaberite ulogu."),
        ({"role": ""}, "Izaberite ulogu."),
        ({"message": "x" * 1001}, "Poruka je predugačka (najviše 1000 znakova)."),
        ({"consent": ""}, "Bez saglasnosti ne možemo da sačuvamo prijavu."),
    ],
)
def test_a_wrong_field_comes_back_with_its_message_and_the_typed_values(
    anon_client: FlaskClient,
    entries: psycopg.Connection,
    changes: dict[str, str],
    message: str,
) -> None:
    response = sign_up(anon_client, **changes)
    html = response.get_data(as_text=True)

    assert response.status_code == 400
    assert "Prijava nije sačuvana" in html
    assert message in html
    assert 'aria-invalid="true"' in html
    for name, value in VISITOR.items():
        if name not in changes and name not in ("consent", "role", "message"):
            assert f'value="{value}"' in html
    assert stored(entries) == []


def test_the_limits_themselves_are_accepted(
    anon_client: FlaskClient, entries: psycopg.Connection
) -> None:
    response = sign_up(
        anon_client,
        email="a" * 248 + "@x.rs",
        name="n" * 200,
        institution="i" * 200,
        message="m" * 1000,
    )

    assert response.status_code == 303
    assert len(stored(entries)) == 1


def test_every_problem_is_listed_and_the_choices_are_kept(
    anon_client: FlaskClient,
) -> None:
    response = sign_up(anon_client, email="", name="", role="university")
    html = response.get_data(as_text=True)

    assert html.count('class="hr-field__error"') == 2
    assert '<option value="university" selected>' in html
    assert 'name="consent" value="1" checked' in html
    assert "\nImamo dva razreda.</textarea>" in html


def test_errors_are_in_the_pages_language(anon_client: FlaskClient) -> None:
    anon_client.set_cookie("lang", "en")
    html = sign_up(anon_client, email="ana@", consent="").get_data(as_text=True)

    assert "Your signup was not saved" in html
    assert "The email address is not valid." in html
    assert "Without your consent we cannot keep your signup." in html


@pytest.mark.parametrize(
    ("email", "problem"),
    [
        ("ana@skola.rs", None),
        ("ana.marko+lista@mail.skola.rs", None),
        ("ana@@skola.rs", "email_invalid"),
        ("ana@skola@rs.rs", "email_invalid"),
        ("@skola.rs", "email_invalid"),
        ("ana@.rs", "email_invalid"),
        ("ana@skola.", "email_invalid"),
        ("ana @skola.rs", "email_invalid"),
        ("a" * (MAX_EMAIL_CHARS - 5) + "@x.rs", None),
        ("a" * (MAX_EMAIL_CHARS - 4) + "@x.rs", "email_too_long"),
    ],
)
def test_email_rules(email: str, problem: str | None) -> None:
    assert email_problem(email) == problem


# --- logs ----------------------------------------------------------------------------


def test_nothing_personal_is_logged(
    admin: FlaskClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        sign_up(admin)
        sign_up(admin)
        admin.get("/admin/waitlist")
        admin.get("/admin/waitlist.csv")

    lines = [record.getMessage() for record in caplog.records]
    signups = [line for line in lines if line.startswith("waitlist_signup ")]
    assert len(signups) == 2
    assert signups[0].startswith("waitlist_signup entry_id=")
    assert signups[0].endswith(" new=True ui_language=sr")
    assert signups[1].endswith(" new=False ui_language=sr")
    assert any(line.startswith("waitlist_exported entries=1") for line in lines)
    for line in lines:
        assert "dropped=" not in line
        for value in PERSONAL:
            assert value.lower() not in line.lower()


# --- admin ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "url"),
    [
        ("get", "/admin/waitlist"),
        ("get", "/admin/waitlist.csv"),
        ("post", "/admin/waitlist/1/delete"),
    ],
)
def test_only_the_admin_reaches_the_list(
    anon_client: FlaskClient,
    logged_in_teacher: FlaskClient,
    method: str,
    url: str,
) -> None:
    # A teacher without the flag gets 404, like on every admin page.
    response = (
        logged_in_teacher.get(url)
        if method == "get"
        else post_form(logged_in_teacher, url, {"confirm": "1"})
    )
    assert response.status_code == 404


def test_a_student_and_a_visitor_do_not_reach_the_list(
    app: Flask, student_id: int
) -> None:
    visitor = app.test_client()
    assert visitor.get("/admin/waitlist").status_code == 302
    assert visitor.get("/admin/waitlist.csv").status_code == 302

    student = app.test_client()
    post_form(
        student, "/login", {"username": "2024-1a-01", "password": "correct horse"}
    )
    assert student.get("/admin/waitlist").status_code == 404
    assert student.get("/admin/waitlist.csv").status_code == 404


def test_the_admin_home_links_to_the_list(admin: FlaskClient) -> None:
    assert 'href="/admin/waitlist"' in admin.get("/admin/").get_data(as_text=True)


def test_the_list_shows_the_count_and_the_newest_first(
    admin: FlaskClient, entries: psycopg.Connection
) -> None:
    insert_entry(entries, "stara@primer.test", "2026-11-01T10:00:00+00")
    insert_entry(entries, "nova@primer.test", "2026-12-01T10:00:00+00")

    html = admin.get("/admin/waitlist").get_data(as_text=True)

    assert "2 prijave" in html
    assert html.index("nova@primer.test") < html.index("stara@primer.test")


def test_the_list_shows_the_last_signup_with_the_year(
    admin: FlaskClient, entries: psycopg.Connection
) -> None:
    """The notice keeps an entry at most two years after the last signup."""
    entry_id = insert_entry(entries, "ana@primer.test", "2026-11-16T10:00:00+00")
    entries.execute(
        "UPDATE waitlist_entries SET updated_at = '2027-03-05T10:00:00+00' WHERE id = %s",
        (entry_id,),
    )
    entries.commit()

    html = admin.get("/admin/waitlist").get_data(as_text=True)

    assert "Poslednja prijava" in html
    assert "05. 03. 2027." in html


def test_an_empty_list_says_so(admin: FlaskClient) -> None:
    html = admin.get("/admin/waitlist").get_data(as_text=True)

    assert "0 prijava" in html
    assert "Još nema prijava" in html


def test_the_csv_is_excel_friendly_and_guarded(
    admin: FlaskClient, entries: psycopg.Connection
) -> None:
    insert_entry(
        entries,
        "=cmd@primer.test",
        "2026-12-01T10:00:00+00",
        name="+Đorđe Šećerović",
        institution="@SUM(A1)",
        role="university",
        message="-1\nred dva",
    )

    response = admin.get("/admin/waitlist.csv")
    body = response.get_data()

    assert response.mimetype == "text/csv"
    assert response.headers["Cache-Control"] == "no-store"
    assert 'filename="lista-cekanja-' in response.headers["Content-Disposition"]
    assert body.startswith(b"\xef\xbb\xbf")
    rows = list(csv.reader(io.StringIO(body.decode("utf-8-sig")), delimiter=";"))
    assert rows[0][2:6] == ["e-pošta", "ime", "ustanova", "uloga"]
    assert rows[1][0] == "2026-12-01 11:00"  # the school's clock (Europe/Belgrade)
    assert rows[1][2:8] == [
        "'=cmd@primer.test",
        "'+Đorđe Šećerović",
        "'@SUM(A1)",
        "univerzitet",
        "'-1\nred dva",
        "sr",
    ]


def test_safe_cell() -> None:
    for risky in ("=1+1", "+1", "-1", "@x", "\tx", "\rx"):
        assert safe_cell(risky) == "'" + risky
    for plain in ("ana@skola.rs", "Ana", "", "1-2"):
        assert safe_cell(plain) == plain


def test_entries_csv_without_entries_is_the_header_only() -> None:
    text = entries_csv([], ZoneInfo("UTC"))

    assert (
        text
        == "﻿prijavljeno;izmenjeno;e-pošta;ime;ustanova;uloga;poruka;jezik;saglasnost\r\n"
    )


def test_entries_csv_uses_the_given_zone() -> None:
    moment = datetime.datetime(2026, 7, 1, 22, 30, tzinfo=datetime.UTC)
    entry = WaitlistEntry(
        1, "a@b.rs", "A", "B", "other", None, "en", moment, moment, moment
    )

    (_, row) = entries_csv([entry], ZoneInfo("Europe/Belgrade")).splitlines()

    assert (
        row == "2026-07-02 00:30;2026-07-02 00:30;a@b.rs;A;B;drugo;;en;2026-07-02 00:30"
    )


def test_deleting_asks_first_then_deletes_only_that_entry(
    admin: FlaskClient, entries: psycopg.Connection
) -> None:
    gone = insert_entry(entries, "brisi@primer.test", "2026-12-01T10:00:00+00")
    insert_entry(entries, "ostaje@primer.test", "2026-12-02T10:00:00+00")

    asked = post_form(admin, f"/admin/waitlist/{gone}/delete")
    assert asked.status_code == 200
    assert "Obrisati prijavu?" in asked.get_data(as_text=True)
    assert 'name="confirm" value="1"' in asked.get_data(as_text=True)
    assert len(stored(entries)) == 2

    done = post_form(admin, f"/admin/waitlist/{gone}/delete", {"confirm": "1"})
    assert done.status_code == 303
    assert done.headers["Location"] == "/admin/waitlist?done=deleted"
    assert [row[0] for row in stored(entries)] == ["ostaje@primer.test"]
    assert "Prijava je obrisana" in admin.get(done.headers["Location"]).get_data(
        as_text=True
    )


def test_deleting_an_unknown_entry_is_404(admin: FlaskClient) -> None:
    response = post_form(admin, "/admin/waitlist/999999/delete", {"confirm": "1"})

    assert response.status_code == 404


def test_only_the_waitlist_module_reads_the_entries() -> None:
    # Entries never reach the LLM (requirements 5.2): no hint, draft or worker code
    # can load them, because only waitlist.py names the table.
    source = Path(__file__).parent.parent / "src" / "hintrun"
    readers = sorted(
        str(path.relative_to(source))
        for path in source.rglob("*.py")
        if "waitlist_entries" in path.read_text(encoding="utf-8")
    )

    assert readers == ["waitlist.py"]
