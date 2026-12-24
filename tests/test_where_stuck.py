"""FR-107 (ticket 143): "Gde razred zapinje" on the Uživo tab."""

import re

import psycopg
import pytest
from flask.testing import FlaskClient
from staff_helpers import (
    add_hint,
    enroll,
    rate,
    seed_assignment,
    seed_submission,
    teacher_id_of,
)
from web_helpers import EMAIL, seed_class, seed_student

from hintrun.test_case_form import CaseRow, to_test_file
from hintrun.where_stuck import NOW, TODAY, outputs_query, rank_query

VISIBLE = "visible one"
HIDDEN = "SECRET_HIDDEN_CASE"
OK: dict[str, tuple[str, str, str | None]] = {
    VISIBLE: ("passed", "1", None),
    HIDDEN: ("passed", "2", None),
}


@pytest.fixture
def me(logged_in_teacher: FlaskClient, db: psycopg.Connection) -> int:
    return teacher_id_of(db, EMAIL)


def student(db: psycopg.Connection, class_id: int, username: str, name: str) -> int:
    student_id = seed_student(db, username=username)
    db.execute("UPDATE students SET name = %s WHERE id = %s", (name, student_id))
    db.commit()
    enroll(db, student_id, class_id)
    return student_id


def attempt(
    db: psycopg.Connection,
    assignment_id: int,
    student_id: int,
    results: dict[str, tuple[str, str, str | None]],
    days_ago: int = 0,
) -> int:
    """A checked submission; results map test -> (outcome, output, stderr_tail)."""
    submission_id = seed_submission(
        db, assignment_id, student_id, {n: r[0] for n, r in results.items()}
    )
    for name, (_, output, stderr) in results.items():
        db.execute(
            "UPDATE test_results SET output = %s, stderr_tail = %s "
            "WHERE submission_id = %s AND test_name = %s",
            (output, stderr, submission_id, name),
        )
    db.execute(
        "UPDATE submissions SET created_at = now() - make_interval(days => %s) "
        "WHERE id = %s",
        (days_ago, submission_id),
    )
    db.commit()
    return submission_id


def fail(output: str) -> dict[str, tuple[str, str, str | None]]:
    results: dict[str, tuple[str, str, str | None]] = {
        VISIBLE: ("failed", output, None)
    }
    results[HIDDEN] = ("passed", "2", None)
    return results


def get_page(client: FlaskClient, assignment_id: int, query: str = "") -> str:
    response = client.get(f"/teacher/assignment/{assignment_id}{query}")
    assert response.status_code == 200
    return response.get_data(as_text=True)


def stuck_section(body: str) -> str:
    start = body.index('aria-labelledby="zap-h"')
    return body[start : body.index("</section>", start)]


def flat(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def seed_class_of_five(
    db: psycopg.Connection, me: int
) -> tuple[int, int, dict[str, int]]:
    class_id = seed_class(db, teacher_id=me)
    assignment_id = seed_assignment(db, class_id)
    ids = {
        key: student(db, class_id, f"w-{i}", f"{key} Prezime")
        for i, key in enumerate(["Aca", "Bora", "Ceca", "Dana", "Eva"], start=1)
    }
    return class_id, assignment_id, ids


def test_now_ranks_tests_by_unsolved_students_latest_attempt(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    _, aid, s = seed_class_of_five(db, me)
    # Aca and Bora fail the visible test in their latest attempt; Ceca failed earlier
    # but his latest passes the visible test and fails the hidden one; Dana solved
    # it (so she is not counted at all); Eva has not submitted.
    attempt(db, aid, s["Aca"], fail("None"))
    attempt(db, aid, s["Bora"], fail("None"))
    attempt(db, aid, s["Ceca"], fail("0"))
    attempt(
        db,
        aid,
        s["Ceca"],
        {VISIBLE: ("passed", "1", None), HIDDEN: ("failed", "3", None)},
    )
    attempt(db, aid, s["Dana"], fail("None"))
    attempt(db, aid, s["Dana"], OK)

    text = flat(stuck_section(get_page(logged_in_teacher, aid)))

    assert "2 od 3 pada" in text
    assert "1 od 3 pada" in text
    assert text.index(VISIBLE) < text.index(HIDDEN)
    assert "Vidljiv" in text and "Skriven" in text


def test_today_counts_anyone_who_failed_at_least_once_today_even_if_solved_later(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    _, aid, s = seed_class_of_five(db, me)
    attempt(db, aid, s["Aca"], fail("None"))
    attempt(db, aid, s["Dana"], fail("None"))
    attempt(db, aid, s["Dana"], OK)  # solved later: counted today, not now
    attempt(db, aid, s["Eva"], fail("None"))
    attempt(db, aid, s["Eva"], OK)
    attempt(db, aid, s["Bora"], fail("None"), days_ago=2)  # not today

    now_text = flat(stuck_section(get_page(logged_in_teacher, aid)))
    today_text = flat(stuck_section(get_page(logged_in_teacher, aid, "?zapinje=danas")))

    assert "2 od 2 pada" in now_text  # Aca, and Bora whose latest is old
    assert "3 od 3 pada" in today_text
    assert 'aria-current="true">Danas ukupno' in stuck_section(
        get_page(logged_in_teacher, aid, "?zapinje=danas")
    )


def test_three_students_with_the_same_wrong_output_count_three(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    _, aid, s = seed_class_of_five(db, me)
    for key in ("Aca", "Bora", "Ceca"):
        attempt(db, aid, s[key], fail("None"))
    attempt(db, aid, s["Dana"], fail("7"))

    section = stuck_section(get_page(logged_in_teacher, aid))

    assert re.search(r"<code[^>]*>None</code>.*?3 učenika", section, re.DOTALL)
    assert re.search(r"<code[^>]*>7</code>.*?1 učenik<", section, re.DOTALL)
    assert section.index(">None<") < section.index(">7<")
    assert "Najčešći pogrešni izlazi" in section


def test_errors_group_by_class_and_outputs_are_one_short_line(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    _, aid, s = seed_class_of_five(db, me)
    trace = "Traceback (most recent call last):\n  File x\nValueError: invalid literal for int()"
    attempt(
        db, aid, s["Aca"], {VISIBLE: ("error", "", trace), HIDDEN: ("tle", "", None)}
    )
    attempt(
        db,
        aid,
        s["Bora"],
        {VISIBLE: ("error", "", trace), HIDDEN: ("failed", "", None)},
    )
    attempt(db, aid, s["Ceca"], fail("a\nb"))
    attempt(db, aid, s["Dana"], fail("x" * 200))

    section = stuck_section(get_page(logged_in_teacher, aid))
    text = flat(section)

    assert (
        "Greška u programu" in text and "ValueError: invalid literal for int()" in text
    )
    assert "Traceback" not in section
    assert "2 učenika" in text
    assert "Isteklo vreme" in text
    assert "Program nije ništa ispisao" in text
    assert "a ↵ b" in text
    assert "x" * 79 + "…" in section and "x" * 80 not in section


def test_only_the_five_most_common_outputs_are_listed(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id = seed_class(db, teacher_id=me)
    aid = seed_assignment(db, class_id)
    for i in range(7):
        sid = student(db, class_id, f"m-{i}", f"Ucenik{i} Prezime")
        attempt(db, aid, sid, fail(f"out{i}"))

    section = stuck_section(get_page(logged_in_teacher, aid))

    assert section.count("<code") == 5
    assert "i još 2 drugih različitih izlaza" in flat(section)


def test_the_aggregate_has_no_student_columns() -> None:
    for mode in (NOW, TODAY):
        for query in (rank_query(mode), outputs_query(mode)):
            assert "student" not in re.findall(r"AS (\w+)", query.split("FROM")[0])
    # The rows the page gets carry no student field either.
    from dataclasses import fields

    from hintrun.where_stuck import StuckTest, WhereStuck, WrongOutput

    names = {
        f.name for cls in (StuckTest, WhereStuck, WrongOutput) for f in fields(cls)
    }
    assert not {n for n in names if "student" in n or n in ("username", "id")} - {
        "students"
    }


def test_the_rendered_rows_name_and_link_no_student(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    _, aid, s = seed_class_of_five(db, me)
    for key in ("Aca", "Bora"):
        attempt(db, aid, s[key], fail("None"))
    # A program that prints another student's name: shown as output, teacher-only.
    attempt(db, aid, s["Ceca"], fail("Dana Prezime"))

    for query in ("", "?zapinje=danas"):
        section = stuck_section(get_page(logged_in_teacher, aid, query))
        for key in ("Aca", "Bora", "Ceca", "Eva"):
            assert f"{key} Prezime" not in section
        assert "w-1" not in section
        assert "/teacher/submission/" not in section and "/student" not in section
        assert "Dana Prezime" in section


def test_hint_counts_and_the_link_to_the_hints_of_that_test(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    _, aid, s = seed_class_of_five(db, me)
    first = attempt(db, aid, s["Aca"], fail("None"))
    second = attempt(db, aid, s["Bora"], fail("None"))
    third = attempt(db, aid, s["Ceca"], fail("None"))
    other = attempt(db, aid, s["Dana"], fail("None"))
    rated = add_hint(db, first, "shown")
    add_hint(db, second, "shown")
    add_hint(db, third, "shown")
    elsewhere = add_hint(db, other, "shown", target=HIDDEN, text="Drugi test.")
    rate(db, rated, s["Aca"], "not_helpful")
    rate(db, elsewhere, s["Dana"], "not_helpful")

    body = get_page(logged_in_teacher, aid)
    text = flat(stuck_section(body))
    link = re.search(r'href="([^"]+)">Saveti za ovaj test', body)

    assert "Za ovaj test traženo je 3 saveta, 1 ocenjen sa „Nije pomogao”." in text
    assert "Za ovaj test traženo je 1 savet, 1 ocenjen sa „Nije pomogao”." in text
    assert link is not None and "test=visible+one" in link.group(1).replace("%20", "+")
    hints = get_page_raw(logged_in_teacher, link.group(1).replace("&amp;", "&"))
    assert "Pogledaj petlju." in hints and "Drugi test." not in hints
    assert "3 saveta" in flat(hints)


def get_page_raw(client: FlaskClient, url: str) -> str:
    response = client.get(url)
    assert response.status_code == 200
    return response.get_data(as_text=True)


def test_the_refresh_fragment_carries_it_and_keeps_the_mode(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    _, aid, s = seed_class_of_five(db, me)
    attempt(db, aid, s["Aca"], fail("None"))
    attempt(db, aid, s["Aca"], OK)

    page = get_page(logged_in_teacher, aid, "?zapinje=danas")
    fragment = get_page_raw(
        logged_in_teacher, f"/teacher/assignment/{aid}/uzivo?zapinje=danas"
    )

    assert "zapinje=danas" in page.split('id="assignment-live"')[1].split(">")[0]
    assert "Gde razred zapinje" in fragment
    assert "1 od 1 pada" in flat(stuck_section(fragment))
    assert "nobody" not in fragment
    assert "Nema proverenih predaja" in flat(
        stuck_section(
            get_page_raw(logged_in_teacher, f"/teacher/assignment/{aid}/uzivo")
        )
    )


def test_a_test_expands_to_its_input_and_expected_output(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    _, aid, s = seed_class_of_five(db, me)
    attempt(db, aid, s["Aca"], fail("None"))

    section = stuck_section(get_page(logged_in_teacher, aid))

    assert "<details" in section
    assert "Ulaz" in section and "Očekivani izlaz" in section


def test_a_test_added_mid_class_counts_only_students_who_ran_it(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    class_id = seed_class(db, teacher_id=me)
    three = to_test_file(
        [
            CaseRow(VISIBLE, False, "1", "1"),
            CaseRow(HIDDEN, True, "2", "2"),
            CaseRow("late one", False, "3", "3"),
        ]
    )
    aid = seed_assignment(db, class_id, three)
    old = student(db, class_id, "x-1", "Stari Prezime")
    new_a = student(db, class_id, "x-2", "Novi Prezime")
    new_b = student(db, class_id, "x-3", "Novi2 Prezime")
    attempt(db, aid, old, fail("None"))
    for sid in (new_a, new_b):
        results = fail("None") | {"late one": ("failed", "9", None)}
        attempt(db, aid, sid, results)
    # A test since removed from the file: no row.
    attempt(db, aid, old, fail("None") | {"gone": ("failed", "5", None)})

    text = flat(stuck_section(get_page(logged_in_teacher, aid)))

    assert "2 od 2 pada" in text  # late one: only the two who ran it
    assert "3 od 3 pada" in text
    assert "gone" not in text


def test_outputs_equal_in_the_first_80_characters_count_separately(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    _, aid, s = seed_class_of_five(db, me)
    attempt(db, aid, s["Aca"], fail("x" * 90 + "A"))
    attempt(db, aid, s["Bora"], fail("x" * 90 + "B"))

    section = stuck_section(get_page(logged_in_teacher, aid))

    assert section.count("x" * 79 + "…") == 2
    assert section.count("1 učenik<") >= 2


def test_the_example_case_is_marked(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    _, aid, s = seed_class_of_five(db, me)
    attempt(db, aid, s["Aca"], fail("None"))

    assert ", primer" in flat(stuck_section(get_page(logged_in_teacher, aid)))


def test_hints_of_students_outside_the_class_are_not_counted(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> None:
    _, aid, s = seed_class_of_five(db, me)
    left = attempt(db, aid, s["Aca"], fail("None"))
    attempt(db, aid, s["Bora"], fail("None"))
    add_hint(db, left, "shown")
    db.execute("DELETE FROM enrollments WHERE student_id = %s", (s["Aca"],))
    db.commit()

    text = flat(stuck_section(get_page(logged_in_teacher, aid)))

    assert "Za ovaj test niko nije tražio savet." in text
