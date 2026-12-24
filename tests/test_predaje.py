"""FR-106 (ticket 138): the course's Predaje tab."""

import datetime
import re
from zoneinfo import ZoneInfo

import psycopg
import pytest
from flask.testing import FlaskClient
from staff_helpers import seed_other_teacher, seed_submission, teacher_id_of
from test_class_progress_grid import add_assignment, add_student
from web_helpers import EMAIL, seed_class

ZONE = ZoneInfo("Europe/Belgrade")
PASS = {"t1": "passed", "t2": "passed"}
HALF = {"t1": "passed", "t2": "failed"}
NONE_PASSED = {"t1": "failed", "t2": "failed"}


def local(days_ago: int, hour: int = 12, minute: int = 0) -> datetime.datetime:
    day = datetime.datetime.now(ZONE).date() - datetime.timedelta(days=days_ago)
    return datetime.datetime.combine(day, datetime.time(hour, minute), ZONE)


def submit(
    db: psycopg.Connection,
    assignment_id: int,
    student_id: int,
    outcomes: dict[str, str] | None,
    when: datetime.datetime,
    hint: bool = False,
    status: str | None = None,
) -> int:
    submission_id = seed_submission(db, assignment_id, student_id, outcomes)
    db.execute(
        "UPDATE submissions SET created_at = %s, finished_at = %s, "
        "hint_requested_at = CASE WHEN %s THEN %s END, "
        "status = COALESCE(%s, status) WHERE id = %s",
        (when, when, hint, when, status, submission_id),
    )
    db.commit()
    return submission_id


def page(client: FlaskClient, class_id: int, query: str = "") -> str:
    response = client.get(f"/teacher/class/{class_id}/predaje{query}")
    assert response.status_code == 200
    return str(response.data.decode())


def ids_in(body: str) -> list[int]:
    return [int(i) for i in re.findall(r'href="/teacher/submission/(\d+)"', body)]


def row_of(body: str, submission_id: int) -> str:
    for row in re.findall(r"<tr>.*?</tr>", body, re.DOTALL):
        if f'href="/teacher/submission/{submission_id}"' in row:
            return " ".join(re.sub(r"<[^>]+>", " ", row).split())
    raise AssertionError(f"submission {submission_id} is not listed")


@pytest.fixture
def course(logged_in_teacher: FlaskClient, db: psycopg.Connection) -> int:
    return seed_class(db, teacher_id=teacher_id_of(db, EMAIL), code="PREDAJEKKK")


def test_the_tab_is_404_for_another_teacher_and_open_to_an_admin(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    theirs = seed_class(db, teacher_id=seed_other_teacher(db), code="THEIRSPRED")
    assert logged_in_teacher.get(f"/teacher/class/{theirs}/predaje").status_code == 404

    db.execute("UPDATE teachers SET is_admin = TRUE WHERE email = %s", (EMAIL,))
    db.commit()
    assert logged_in_teacher.get(f"/teacher/class/{theirs}/predaje").status_code == 200


def test_rows_are_newest_first_grouped_by_day_with_their_result(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, course: int
) -> None:
    ana = add_student(db, course, "2526-1a-01", "Ana Tried")
    zbir = add_assignment(db, course, "Zbir brojeva")
    maksimum = add_assignment(db, course, "Najveći broj")
    old = submit(db, zbir, ana, HALF, local(3, 9))
    yesterday = submit(db, zbir, ana, PASS, local(1, 19, 42))
    today_half = submit(db, maksimum, ana, HALF, local(0, 0, 1))
    compile_error = submit(db, maksimum, ana, {"t1": "compile_error"}, local(0, 0, 2))
    timeout = submit(db, maksimum, ana, {"t1": "tle", "t2": "passed"}, local(0, 0, 3))
    crash = submit(db, maksimum, ana, {"t1": "error"}, local(0, 0, 4))
    waiting = submit(db, maksimum, ana, None, local(0, 0, 5))
    broken = submit(db, maksimum, ana, None, local(0, 0, 6), status="failed")

    body = page(logged_in_teacher, course)

    assert ids_in(body) == [
        broken,
        waiting,
        crash,
        timeout,
        compile_error,
        today_half,
        yesterday,
        old,
    ]
    heads = re.findall(r'<th scope="colgroup" colspan="6">([^<]+)</th>', body)
    assert heads[0].startswith("Danas, ") and heads[1].startswith("Juče, ")
    assert re.fullmatch(r"[a-zčćšđž]+ \d+\. \d+\.", heads[2])
    assert len(heads) == 3
    first = row_of(body, today_half)
    assert "00:01" in first and re.search(r"pre \d+ (min|h)", first)
    assert "Ana Tried" in first and "Najveći broj" in first
    assert "1 od 2 testova" in first
    assert "pre " not in row_of(body, yesterday)
    assert "19:42" in row_of(body, yesterday)
    assert "Rešeno · 2 od 2" in row_of(body, yesterday)
    assert "Program nije preveden" in row_of(body, compile_error)
    assert "Prekoračeno vreme" in row_of(body, timeout)
    assert "1 od 2 testova" in row_of(body, timeout)
    assert "testova" not in row_of(body, compile_error)
    assert "Greška u programu" in row_of(body, crash)
    assert "Provera u toku" in row_of(body, waiting)
    assert "Provera nije uspela" in row_of(body, broken)
    # The attempt number counts the student's attempts at that assignment.
    assert row_of(body, old).endswith("1. Otvori predaju: Ana Tried, Zbir brojeva")
    assert " 2. " in row_of(body, yesterday)
    assert " 4. " in row_of(body, crash)


def test_labels_first_solved_stuck_and_asked_for_a_hint(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, course: int
) -> None:
    ana = add_student(db, course, "2526-1a-01", "Ana Tried")
    task = add_assignment(db, course, "Zbir brojeva")
    first = submit(db, task, ana, NONE_PASSED, local(0, 0, 1))
    second = submit(db, task, ana, NONE_PASSED, local(0, 0, 2), hint=True)
    third = submit(db, task, ana, NONE_PASSED, local(0, 0, 3))
    solved = submit(db, task, ana, PASS, local(0, 0, 4))
    again = submit(db, task, ana, PASS, local(0, 0, 5))

    body = page(logged_in_teacher, course)

    assert "Zapeo" not in row_of(body, first)
    assert "Zapeo" not in row_of(body, second)
    # Three failed attempts without progress: stuck at this row. Later attempts, even
    # the solving one, do not change what this row says.
    assert "Zapeo" in row_of(body, third)
    assert "Zapeo" not in row_of(body, solved)
    assert "Tražio savet" in row_of(body, second)
    assert "Tražio savet" not in row_of(body, third)
    assert "Prvi put rešeno" in row_of(body, solved)
    assert "Prvi put rešeno" not in row_of(body, again)
    assert "Prvi put rešeno" not in row_of(body, first)


def test_only_the_courses_own_assignments_never_a_shared_student(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, course: int
) -> None:
    shared = add_student(db, course, "2526-1a-01", "Ana Tried")
    theirs = seed_class(db, teacher_id=seed_other_teacher(db), code="THEIRSPRED")
    db.execute(
        "INSERT INTO enrollments (student_id, class_id) VALUES (%s, %s)",
        (shared, theirs),
    )
    db.commit()
    mine = add_assignment(db, course, "Moj zadatak")
    other = add_assignment(db, theirs, "Tuđ zadatak")
    my_submission = submit(db, mine, shared, PASS, local(0, 0, 1))
    their_submission = submit(db, other, shared, PASS, local(0, 0, 2))

    body = page(logged_in_teacher, course)

    assert ids_in(body) == [my_submission]
    assert "Tuđ zadatak" not in body
    assert f"/teacher/submission/{their_submission}" not in body
    assert "Prikazano 1 od 1 predaja" in body


def test_filters_each_and_combined(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, course: int
) -> None:
    ana = add_student(db, course, "2526-1a-01", "Ana Tried")
    ivo = add_student(db, course, "2526-1a-02", "Ivo Ivić")
    zbir = add_assignment(db, course, "Zbir")
    old = add_assignment(db, course, "Stari zadatak", archived=True)
    a_solved = submit(db, zbir, ana, PASS, local(0, 0, 1))
    a_wrong = submit(db, zbir, ana, HALF, local(0, 0, 2))
    i_error = submit(db, zbir, ivo, {"t1": "error"}, local(0, 0, 3))
    i_solved = submit(db, old, ivo, PASS, local(0, 0, 4))
    waiting = submit(db, zbir, ivo, None, local(0, 0, 5))

    def ids(query: str) -> list[int]:
        return ids_in(page(logged_in_teacher, course, query))

    assert ids(f"?zadatak={old}") == [i_solved]
    assert ids("?ishod=resene") == [i_solved, a_solved]
    # Nerešene: checked and not all passed; a submission still waiting is neither.
    assert ids("?ishod=neresene") == [i_error, a_wrong]
    assert ids("?ishod=greske") == [i_error]
    assert ids(f"?ucenik={ana}") == [a_wrong, a_solved]
    assert waiting in ids("")
    assert ids(f"?zadatak={zbir}&ishod=resene&ucenik={ana}") == [a_solved]
    assert ids(f"?ucenik={ivo}&ishod=neresene") == [i_error]
    # Names offered by the page: the archived assignment is among them.
    assert "Stari zadatak" in page(logged_in_teacher, course)
    # A value that is not this course's is ignored.
    assert len(ids("?zadatak=999999&ucenik=999999&ishod=xyz")) == 5


def test_keyset_paging_is_stable_when_a_row_arrives(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, course: int
) -> None:
    ana = add_student(db, course, "2526-1a-01", "Ana Tried")
    task = add_assignment(db, course, "Zbir")
    other_task = add_assignment(db, course, "Drugi")
    created = [
        submit(
            db,
            task if n % 2 else other_task,
            ana,
            HALF,
            local(0, 0, 0) + datetime.timedelta(seconds=n),
        )
        for n in range(120)
    ]
    newest_first = list(reversed(created))

    first = page(logged_in_teacher, course, "?ishod=neresene")
    assert ids_in(first) == newest_first[:50]
    assert "Prikazano 50 od 120 predaja u ovom kursu" in first
    link = re.search(r'href="([^"]+)"[^>]*>Prikaži starije', first.replace("\n", " "))
    assert link is not None
    next_url = link.group(1).replace("&amp;", "&")
    assert "ishod=neresene" in next_url

    # A row arrives after page 1 was loaded: page 2 neither shifts nor repeats.
    arrived = submit(db, task, ana, HALF, local(0, 1, 0))
    second = logged_in_teacher.get(next_url).data.decode()
    assert ids_in(second) == newest_first[50:100]
    assert arrived not in ids_in(second)
    assert "Prikazano 100 od 120 predaja" in second

    third_url = re.search(
        r'href="([^"]+)"[^>]*>Prikaži starije', second.replace("\n", " ")
    )
    assert third_url is not None
    third = logged_in_teacher.get(
        third_url.group(1).replace("&amp;", "&")
    ).data.decode()
    assert ids_in(third) == newest_first[100:]
    assert "Prikaži starije" not in third


@pytest.mark.parametrize(
    "bad", ["x", "2026-12-18T10:00:00,5", "2026-12-18T10:00:00+00:00,x", ","]
)
def test_a_malformed_keyset_is_400(
    logged_in_teacher: FlaskClient, course: int, bad: str
) -> None:
    response = logged_in_teacher.get(
        f"/teacher/class/{course}/predaje", query_string={"pre": bad}
    )
    assert response.status_code == 400


def test_empty_states(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, course: int
) -> None:
    ana = add_student(db, course, "2526-1a-01", "Ana Tried")
    task = add_assignment(db, course, "Zbir")

    none_yet = page(logged_in_teacher, course)
    assert "U ovom kursu još nema predaja." in none_yet
    assert "Poništi filtere" not in none_yet

    submit(db, task, ana, HALF, local(0, 0, 1))
    nothing = page(logged_in_teacher, course, "?ishod=resene")
    assert "Nijedna predaja ne odgovara filterima." in nothing
    assert f'href="/teacher/class/{course}/predaje"' in nothing


def test_a_keyset_past_the_oldest_row_says_so_and_links_to_the_first_page(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, course: int
) -> None:
    ana = add_student(db, course, "2526-1a-01", "Ana Tried")
    task = add_assignment(db, course, "Zbir")
    submit(db, task, ana, HALF, local(0, 0, 1))
    key = local(5).isoformat()

    body = logged_in_teacher.get(
        f"/teacher/class/{course}/predaje",
        query_string={"pre": f"{key},1", "ishod": "neresene"},
    ).data.decode()

    assert "Nema starijih predaja." in body
    assert "U ovom kursu još nema predaja." not in body
    assert f'href="/teacher/class/{course}/predaje?ishod=neresene"' in body


def test_a_malformed_od_is_400(logged_in_teacher: FlaskClient, course: int) -> None:
    response = logged_in_teacher.get(
        f"/teacher/class/{course}/predaje", query_string={"od": "nonsense"}
    )
    assert response.status_code == 400


def test_correct_output_over_the_memory_limit_is_not_an_error(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, course: int
) -> None:
    ana = add_student(db, course, "2526-1a-01", "Ana Tried")
    task = add_assignment(db, course, "Zbir")
    sid = submit(db, task, ana, {"t1": "correct_mle", "t2": "passed"}, local(0, 0, 1))

    assert ids_in(page(logged_in_teacher, course, "?ishod=greske")) == []
    assert "1 od 2 testova" in row_of(page(logged_in_teacher, course), sid)


def test_the_student_filter_is_an_id_so_no_name_is_in_a_url(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, course: int
) -> None:
    ana = add_student(db, course, "2526-1a-01", "Ana Tried")
    body = page(logged_in_teacher, course)

    assert f'<option value="{ana}">Ana Tried</option>' in body
    assert 'name="ucenik"' in body and 'name="ime"' not in body


def test_odd_digits_in_a_filter_are_ignored_not_a_500(
    logged_in_teacher: FlaskClient, course: int
) -> None:
    body = page(logged_in_teacher, course, "?zadatak=%C2%B2&ucenik=%C2%B2")

    assert "U ovom kursu još nema predaja." in body


def test_a_row_still_being_checked_is_not_labelled_zapeo(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, course: int
) -> None:
    ana = add_student(db, course, "2526-1a-01", "Ana Tried")
    task = add_assignment(db, course, "Zbir")
    for minute in (1, 2, 3):
        submit(db, task, ana, NONE_PASSED, local(0, 0, minute))
    waiting = submit(db, task, ana, None, local(0, 0, 4))

    assert "Zapeo" not in row_of(page(logged_in_teacher, course), waiting)


# --- the Kursevi page's combined list (ticket 165) ---------------------------------


def home(client: FlaskClient, query: str = "") -> str:
    response = client.get(f"/teacher/{query}")
    assert response.status_code == 200
    return str(response.data.decode())


def test_kursevi_lists_every_own_course_and_never_another_teachers(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, course: int
) -> None:
    second = seed_class(db, teacher_id=teacher_id_of(db, EMAIL), code="DRUGIKURS1")
    theirs = seed_class(db, teacher_id=seed_other_teacher(db), code="THEIRSPRED")
    student = add_student(db, course, "2526-1a-01", "Ana Tried")
    mine = submit(db, add_assignment(db, course, "A1"), student, PASS, local(0, 0, 1))
    mine_two = submit(
        db, add_assignment(db, second, "B1"), student, HALF, local(0, 0, 2)
    )
    foreign = submit(
        db, add_assignment(db, theirs, "C1"), student, PASS, local(0, 0, 3)
    )

    body = home(logged_in_teacher)

    assert ids_in(body) == [mine_two, mine]
    assert f"/teacher/submission/{foreign}" not in body
    assert "Prikazano 2 od 2 predaja" in body


def test_kursevi_filters_by_course_and_ignores_a_course_that_is_not_mine(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, course: int
) -> None:
    second = seed_class(db, teacher_id=teacher_id_of(db, EMAIL), code="DRUGIKURS1")
    theirs = seed_class(db, teacher_id=seed_other_teacher(db), code="THEIRSPRED")
    student = add_student(db, course, "2526-1a-01", "Ana Tried")
    first = submit(db, add_assignment(db, course, "A1"), student, PASS, local(0, 0, 1))
    other = submit(db, add_assignment(db, second, "B1"), student, PASS, local(0, 0, 2))

    assert ids_in(home(logged_in_teacher, f"?kurs={second}")) == [other]
    assert ids_in(home(logged_in_teacher, f"?kurs={theirs}")) == [other, first]


def test_a_course_card_counts_todays_submissions_and_students(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, course: int
) -> None:
    student = add_student(db, course, "2526-1a-01", "Ana Tried")
    task = add_assignment(db, course, "A1")
    submit(db, task, student, PASS, datetime.datetime.now(ZONE))
    submit(db, task, student, PASS, local(5))

    body = " ".join(re.sub(r"<[^>]+>", " ", home(logged_in_teacher)).split())

    assert "1 učenik" in body
    assert "1 predaja danas" in body
    assert "poslednja pre 0 min" in body


def test_kursevi_without_submissions_says_so(
    logged_in_teacher: FlaskClient, course: int
) -> None:
    assert "Još nema predaja." in home(logged_in_teacher)
