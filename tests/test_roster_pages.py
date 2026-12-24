"""The three pages of the roster import (FR-112, ticket 157): file, preview, done."""

import re

import psycopg
from flask.testing import FlaskClient
from roster_helpers import check_file, confirm, upload_file
from staff_helpers import teacher_id_of
from web_helpers import EMAIL, seed_class
from werkzeug.test import TestResponse

from hintrun import roster

PASSWORD_ANA = "start-Dunja-77"
PASSWORD_BAD = "zq7"
GOOD = (
    "username;firstname;lastname;password\n"
    f"2526-3b-01;Ana;Marković;{PASSWORD_ANA}\n"
    "2526-3b-02;Uroš;Čolić;start-Jabuka-52\n"
)
TWO_ERRORS = (
    "username,firstname,lastname,password\n"
    f"2526-3b-01,Ana,Marković,{PASSWORD_ANA}\n"
    f"2526-3b-02,Petar,Gajić,{PASSWORD_BAD}\n"
    "2526-3b-03,Luka,Jovanović,start-Jabuka-52\n"
    "2526-3b-04,Sara,Đorđević,short\n"
)


def _my_class(db: psycopg.Connection, name: str = "3b Informatika") -> int:
    return seed_class(
        db,
        teacher_id_of(db, EMAIL),
        name=name,
        code=("CLS" + "".join(c for c in name.upper() if c.isalnum()) + "0000000")[:10],
    )


def _page(response: TestResponse) -> str:
    return response.get_data(as_text=True)


# --- step 1 --------------------------------------------------------------------------


def test_step_one_has_the_stepper_the_drop_zone_the_sample_and_the_rules(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    cls = _my_class(db)

    page = _page(logged_in_teacher.get(f"/roster/import?class={cls}"))

    assert 'aria-label="Koraci uvoza"' in page
    assert page.count('aria-current="step"') == 1
    assert "1. Fajl i kursevi" in page
    assert "data-drop" in page
    assert 'type="file" id="csv"' in page  # the field works without the script
    assert "Preuzmi primer (razred.csv)" in page
    assert "Sva pravila za fajl" in page
    assert "Dalje: Pregled" in page
    assert re.search(rf'value="{cls}" checked', page)


def test_several_classes_can_be_preselected(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    first = _my_class(db, "3a")
    second = _my_class(db, "3b")

    page = _page(logged_in_teacher.get(f"/roster/import?class={first}&class={second}"))

    assert re.search(rf'value="{first}" checked', page)
    assert re.search(rf'value="{second}" checked', page)


def test_the_sample_file_downloads_and_is_itself_a_valid_roster(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    response = logged_in_teacher.get("/roster/import/razred.csv")

    assert response.status_code == 200
    assert response.mimetype == "text/csv"
    assert "razred.csv" in response.headers["Content-Disposition"]
    assert "attachment" in response.headers["Content-Disposition"]
    # Excel needs the BOM to read the names right; the parser drops it.
    assert response.data.startswith(b"\xef\xbb\xbf")
    parsed = roster.read_rows(response.data, max_rows=250)
    assert parsed.is_valid
    assert parsed.rows[0].name == "Ana Marković"


def test_the_sample_needs_a_login(anon_client: FlaskClient) -> None:
    assert anon_client.get("/roster/import/razred.csv").status_code in (302, 401, 403)


# --- step 2 --------------------------------------------------------------------------


def test_a_good_file_previews_with_counts_filter_and_the_import_button(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    cls = _my_class(db)

    response = upload_file(logged_in_teacher, GOOD, [cls])
    url = response.headers["Location"]
    page = _page(logged_in_teacher.get(url))

    assert "2. Pregled" in page
    assert "Spremno, bez grešaka" in page
    assert "<strong>razred.csv</strong>" in page  # the stored file name
    assert "2 reda · tačka i zarez" in page  # row count and delimiter in words
    for label in ("Novih naloga", "Samo upis", "Grešaka", "Upis u"):
        assert label in page
    assert "Svi redovi (2)" in page
    assert "Samo greške (0)" in page
    for column in ("Red", "Korisničko ime", "Ime i prezime", "Lozinka", "Ishod"):
        assert f">{column}</th>" in page
    assert "Uvezi 2 učenika u 3b Informatika" in page
    assert f'action="{url}"' in page
    assert "Nazad: Fajl i kursevi" in page
    assert f"/roster/import?class={cls}" in page  # back keeps the classes
    # Without errors there is no "send a corrected file".
    assert "Pošalji ispravljen fajl" not in page


def test_a_comma_file_says_comma(logged_in_teacher: FlaskClient) -> None:
    page = _page(check_file(logged_in_teacher, GOOD.replace(";", ",")))

    assert "· zarez" in page
    assert "Uvezi 2 učenika" in page  # no class chosen: no "u ..."


def test_a_file_with_errors_lists_them_first_and_names_the_lines(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    cls = _my_class(db)

    response = upload_file(logged_in_teacher, TWO_ERRORS, [cls])
    page = _page(response)

    assert response.status_code == 200  # nothing stored, no redirect
    assert "2 reda imaju grešku, zato se još ništa ne uvozi." in page
    assert "Ispravite redove 3 i 5 u fajlu" in page  # header is line 1
    assert "Pošalji ispravljen fajl" in page
    assert "Uvoz je moguć kad nema grešaka." in page
    assert "Greška:" in page  # the page title
    assert "Samo greške (2)" in page and "Svi redovi (4)" in page
    assert "Greške su prve." in page
    assert re.search(r'value="greske" checked', page)
    assert "prekratka" in page
    assert "Uvezi" not in page.replace("Uvezeno", "")
    # Errors first: the bad lines come before the good ones.
    rows = re.findall(r'data-label="Red" class="hr-num">(\d+)<', page)
    assert rows == ["3", "5", "2", "4"]
    # Counts for the whole file: 2 valid rows would be new, 2 rows are wrong.
    assert re.search(r"Novih naloga</dt><dd><strong>2</strong>", page)
    assert re.search(r"Grešaka</dt><dd><strong>2</strong>", page)


def test_a_file_that_cannot_be_read_says_so_without_a_table(
    logged_in_teacher: FlaskClient,
) -> None:
    page = _page(check_file(logged_in_teacher, "samo,naslov\n"))

    assert "Zaglavlje (prvi red) nije ispravno" in page
    assert "Pošalji ispravljen fajl" in page
    assert "<table" not in page
    assert "Novih naloga" not in page


def test_no_response_ever_shows_a_password(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    cls = _my_class(db)
    good = f"username,firstname,lastname,password\n2526-3b-01,Ana,Marković,{PASSWORD_ANA}\n"
    pages = [
        _page(upload_file(logged_in_teacher, TWO_ERRORS, [cls])),
        _page(check_file(logged_in_teacher, good, [cls])),
        _page(logged_in_teacher.get("/roster/import")),
    ]
    url = upload_file(logged_in_teacher, good, [cls]).headers["Location"]
    done = confirm(logged_in_teacher, url)
    pages.append(_page(done))
    pages.append(_page(confirm(logged_in_teacher, url)))  # gone

    for page in pages:
        assert PASSWORD_ANA not in page
        assert PASSWORD_BAD not in page
        assert "start-Jabuka-52" not in page


def test_an_expired_preview_opened_with_get_shows_the_gone_page(
    logged_in_teacher: FlaskClient,
) -> None:
    response = logged_in_teacher.get(
        "/roster/import/00000000-0000-0000-0000-000000000000"
    )

    assert response.status_code == 410
    page = _page(response)
    assert "Ovaj pregled je već uvezen ili je istekao" in page
    assert 'href="/roster/import"' in page


# --- step 3 --------------------------------------------------------------------------


def test_the_done_page_has_counts_advice_and_links(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    cls = _my_class(db)
    url = upload_file(logged_in_teacher, GOOD, [cls]).headers["Location"]

    page = _page(confirm(logged_in_teacher, url))

    assert "Uvezeno: 2 nova naloga" in page
    assert "Svih 2 je sada u kursu 3b Informatika." in page
    assert "Šta dalje" in page
    assert "obrišite fajl ili ga čuvajte kao poverljiv" in page
    assert f"/teacher/class/{cls}/ucenici" in page
    assert "Otvori kurs 3b Informatika" in page
    assert 'href="/roster/import"' in page and "Novi uvoz" in page
    assert "zabeležen u istoriji" not in page
    assert "3 učenika" not in page
    assert "2 učenika upisano" not in page  # "2 učenika upisana" (agrees with 2)
    assert "2 učenika upisana" in page


def test_the_done_page_without_a_class_says_nobody_was_enrolled(
    logged_in_teacher: FlaskClient,
) -> None:
    url = upload_file(logged_in_teacher, GOOD).headers["Location"]

    page = _page(confirm(logged_in_teacher, url))

    assert "Uvezeno: 2 nova naloga" in page
    assert "Nijedan kurs nije izabran" in page
    assert "Otvori kurs" not in page


# --- the board's details (round 2) ---------------------------------------------------


def test_the_done_page_names_the_file_in_its_sub_line(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    cls = _my_class(db)
    url = upload_file(logged_in_teacher, GOOD, [cls]).headers["Location"]

    page = _page(confirm(logged_in_teacher, url))

    assert 'hr-steps__sub">razred.csv<' in page


def test_a_short_password_says_how_long_it_is_never_what_it_is(
    logged_in_teacher: FlaskClient,
) -> None:
    page = _page(upload_file(logged_in_teacher, TWO_ERRORS))

    assert "prekratka (3 znaka)" in page  # "zq7"
    assert "prekratka (5 znakova)" in page  # "short"
    assert PASSWORD_BAD not in page
    assert "Lozinka mora imati bar 8 znakova." in page


def test_a_long_file_lists_six_rows_and_the_rest_is_one_click_away(
    logged_in_teacher: FlaskClient,
) -> None:
    lines = "".join(
        f"2526-3b-{n:02d},Ime{n},Prezime{n},start-Jabuka-{n:02d}\n"
        for n in range(1, 21)
    )
    page = _page(
        check_file(logged_in_teacher, "username,firstname,lastname,password\n" + lines)
    )

    assert "Prikazano prvih 6 od 20" in page
    assert 'name="sve"' in page and "Prikaži sve redove" in page
    assert page.count('class="is-rest"') == 14  # in the page, hidden by CSS
    assert "Svi redovi (20)" in page


def test_the_import_button_says_student_in_the_accusative_for_every_count(
    logged_in_teacher: FlaskClient,
) -> None:
    one = "username,firstname,lastname,password\n2526-3b-01,Ana,Marković,start-Kruska-41\n"

    assert "Uvezi 1 učenika" in _page(check_file(logged_in_teacher, one))
    assert "kept for" not in _page(check_file(logged_in_teacher, one))
