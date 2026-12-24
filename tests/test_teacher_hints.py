"""A teacher's own, better version of a model hint (FR-64, ticket 042)."""

import json
import logging
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import psycopg
import pytest
from flask import Flask
from flask.testing import FlaskClient
from staff_helpers import (
    add_hint,
    make_admin,
    rate,
    seed_assignment,
    seed_class_with_student,
    seed_other_teacher,
    seed_submission,
    teacher_id_of,
)
from web_helpers import EMAIL, log_in, post_form

from hintrun.config import load_settings
from hintrun.teacher_db import save_teacher_hint

FAILED = {"visible one": "failed", "SECRET_HIDDEN_CASE": "passed"}
BETTER = "Proveri šta se dešava kada je lista prazna."
EXPORT_SQL = Path(__file__).parent.parent / "scripts" / "hint_replay_export.sql"


@pytest.fixture
def me(logged_in_teacher: FlaskClient, db: psycopg.Connection) -> int:
    return teacher_id_of(db, EMAIL)


@pytest.fixture
def world(
    logged_in_teacher: FlaskClient, me: int, db: psycopg.Connection
) -> dict[str, int]:
    """A class of mine with one student, an assignment, and one submission each with a
    shown, a rejected and a failed hint."""
    class_id, student = seed_class_with_student(db, me, "MINE000001", "alma-01")
    assignment = seed_assignment(db, class_id)
    out = {"class": class_id, "student": student, "assignment": assignment}
    for state in ("shown", "rejected", "failed"):
        submission = seed_submission(db, assignment, student, FAILED)
        out[f"{state}_submission"] = submission
        out[state] = add_hint(db, submission, state, text=f"MODEL_{state.upper()}")
    return out


def form_url(hint_id: int, query: str = "") -> str:
    return f"/teacher/hint/{hint_id}/better{query}"


def list_url(assignment_id: int, query: str = "") -> str:
    return f"/teacher/assignment/{assignment_id}/hints{query}"


def saved(db: psycopg.Connection, hint_id: int) -> list[tuple[int, str]]:
    return [
        (int(teacher), str(text))
        for teacher, text in db.execute(
            "SELECT teacher_id, text FROM teacher_hints WHERE hint_id = %s ORDER BY id",
            (hint_id,),
        ).fetchall()
    ]


def max_chars() -> int:
    return load_settings().hints.teacher_hint_max_chars


# --- the action and the form --------------------------------------------------------


def test_list_and_submission_page_offer_the_action_for_shown_and_rejected_only(
    logged_in_teacher: FlaskClient, world: dict[str, int]
) -> None:
    body = logged_in_teacher.get(list_url(world["assignment"])).data.decode()

    assert form_url(world["shown"]) + "?od=lista" in body
    assert form_url(world["rejected"]) + "?od=lista" in body
    assert form_url(world["failed"]) not in body
    for state in ("shown", "rejected"):
        page = logged_in_teacher.get(
            f"/teacher/submission/{world[f'{state}_submission']}"
        ).data.decode()
        assert form_url(world[state]) in page and "Bolji savet" in page
    failed_page = logged_in_teacher.get(
        f"/teacher/submission/{world['failed_submission']}"
    ).data.decode()
    assert "/better" not in failed_page


def test_failed_hint_has_no_form(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, world: dict[str, int]
) -> None:
    assert logged_in_teacher.get(form_url(world["failed"])).status_code == 404
    response = post_form(logged_in_teacher, form_url(world["failed"]), {"text": BETTER})
    assert response.status_code == 404
    assert saved(db, world["failed"]) == []


def test_form_shows_the_model_hint_and_the_limit(
    logged_in_teacher: FlaskClient, world: dict[str, int]
) -> None:
    body = logged_in_teacher.get(form_url(world["rejected"])).data.decode()

    assert "MODEL_REJECTED" in body
    assert "Pravilo: blok koda" in body
    assert f'maxlength="{max_chars()}"' in body
    assert 'name="csrf_token"' in body


def test_saving_from_the_list_returns_to_it_with_filters_and_shows_it_there(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    me: int,
    world: dict[str, int],
) -> None:
    query = "?od=lista&state=rejected&rating=none"
    form = logged_in_teacher.get(form_url(world["rejected"], query)).data.decode()
    assert f'action="{form_url(world["rejected"])}?od=lista&amp;state=rejected' in form

    response = post_form(
        logged_in_teacher,
        form_url(world["rejected"], query),
        {"text": f"  {BETTER}\r\n"},
    )

    assert response.status_code == 303
    location = response.headers["Location"]
    assert location.startswith(list_url(world["assignment"]))
    assert "state=rejected" in location and "rating=none" in location
    assert location.endswith(f"#savet-{world['rejected']}")
    assert saved(db, world["rejected"]) == [(me, BETTER)]
    listing = logged_in_teacher.get(location).data.decode()
    assert BETTER in listing
    assert "Bolji savet: Teacher One" in listing


def test_saving_from_the_submission_returns_there_and_editing_replaces_the_text(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    me: int,
    world: dict[str, int],
) -> None:
    first = post_form(logged_in_teacher, form_url(world["shown"]), {"text": "Prvo."})
    assert first.headers["Location"] == (
        f"/teacher/submission/{world['shown_submission']}#savet-{world['shown']}"
    )
    assert "Prvo." in logged_in_teacher.get(form_url(world["shown"])).data.decode()

    post_form(logged_in_teacher, form_url(world["shown"]), {"text": BETTER})

    assert saved(db, world["shown"]) == [(me, BETTER)]
    page = logged_in_teacher.get(
        f"/teacher/submission/{world['shown_submission']}"
    ).data.decode()
    assert BETTER in page and "Bolji savet: Teacher One" in page
    assert "Prvo." not in page


def test_from_the_not_yet_written_filter_it_returns_without_that_filter(
    logged_in_teacher: FlaskClient, world: dict[str, int]
) -> None:
    response = post_form(
        logged_in_teacher,
        form_url(world["shown"], "?od=lista&better=no&state=shown"),
        {"text": BETTER},
    )

    location = response.headers["Location"]
    assert "state=shown" in location and "better" not in location


def test_a_nul_character_is_dropped_not_a_server_error(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    me: int,
    world: dict[str, int],
) -> None:
    response = post_form(
        logged_in_teacher, form_url(world["shown"]), {"text": "a\x00b"}
    )

    assert response.status_code == 303
    assert saved(db, world["shown"]) == [(me, "ab")]


def test_line_breaks_count_once_against_the_limit(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, world: dict[str, int]
) -> None:
    half = max_chars() // 2
    text = "a" * (half - 1) + "\r\n" + "b" * (max_chars() - half)

    response = post_form(logged_in_teacher, form_url(world["shown"]), {"text": text})

    assert response.status_code == 303
    assert len(saved(db, world["shown"])[0][1]) == max_chars()


@pytest.mark.parametrize(
    ("text", "message"),
    [("   ", "Upišite savet."), ("x", "Savet je duži od")],
)
def test_empty_or_too_long_text_is_refused_and_kept(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    world: dict[str, int],
    text: str,
    message: str,
) -> None:
    if text == "x":
        text = "x" * (max_chars() + 1)

    response = post_form(logged_in_teacher, form_url(world["shown"]), {"text": text})

    assert response.status_code == 400
    body = response.data.decode()
    assert message in body
    assert text.strip() in body
    assert saved(db, world["shown"]) == []


def test_post_without_csrf_token_is_refused(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, world: dict[str, int]
) -> None:
    response = logged_in_teacher.post(form_url(world["shown"]), data={"text": BETTER})

    assert response.status_code == 400
    assert saved(db, world["shown"]) == []


def test_saving_logs_ids_never_the_text(
    logged_in_teacher: FlaskClient,
    me: int,
    world: dict[str, int],
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.INFO):
        post_form(logged_in_teacher, form_url(world["shown"]), {"text": BETTER})

    lines = [r.getMessage() for r in caplog.records]
    assert f"teacher_hint_saved hint_id={world['shown']} teacher_id={me}" in lines
    assert BETTER not in caplog.text


# --- who may (D40) ------------------------------------------------------------------


def other_teachers_hint(db: psycopg.Connection) -> int:
    other = seed_other_teacher(db)
    class_id, student = seed_class_with_student(db, other, "OTHER00001", "bora-01")
    submission = seed_submission(db, seed_assignment(db, class_id), student, FAILED)
    return add_hint(db, submission, "shown")


def test_other_teachers_hint_is_404_and_nothing_is_written(
    logged_in_teacher: FlaskClient, db: psycopg.Connection, me: int
) -> None:
    hint = other_teachers_hint(db)

    assert logged_in_teacher.get(form_url(hint)).status_code == 404
    assert (
        post_form(logged_in_teacher, form_url(hint), {"text": BETTER}).status_code
        == 404
    )
    assert saved(db, hint) == []
    assert logged_in_teacher.get(form_url(999999)).status_code == 404

    make_admin(db, me)
    assert logged_in_teacher.get(form_url(hint)).status_code == 200
    assert (
        post_form(logged_in_teacher, form_url(hint), {"text": BETTER}).status_code
        == 303
    )
    assert saved(db, hint) == [(me, BETTER)]


def test_the_save_query_applies_the_access_rule_itself(db: psycopg.Connection) -> None:
    hint = other_teachers_hint(db)
    stranger = teacher_id_of(db, "other@example.com")
    owner_less = seed_other_teacher_two(db)

    assert save_teacher_hint(db, hint, owner_less, False, BETTER) is None
    assert save_teacher_hint(db, hint, stranger, False, BETTER) is True
    assert save_teacher_hint(db, hint, stranger, False, "Izmena.") is False
    assert save_teacher_hint(db, hint, owner_less, True, BETTER) is True
    db.commit()
    assert saved(db, hint) == [(stranger, "Izmena."), (owner_less, BETTER)]


def seed_other_teacher_two(db: psycopg.Connection) -> int:
    row = db.execute(
        "INSERT INTO teachers (email, name, password_hash) "
        "VALUES ('third@example.com', 'Third', 'x') RETURNING id"
    ).fetchone()
    db.commit()
    assert row is not None
    return int(row[0])


def test_student_gets_404(logged_in_student: FlaskClient) -> None:
    assert logged_in_student.get(form_url(1)).status_code == 404


# --- students never see it ----------------------------------------------------------


def test_student_result_page_never_contains_a_teacher_hint(
    app: Flask, logged_in_teacher: FlaskClient, world: dict[str, int]
) -> None:
    post_form(logged_in_teacher, form_url(world["shown"]), {"text": BETTER})
    student = app.test_client()
    log_in(student, "alma-01")

    response = student.get(f"/results/{world['shown_submission']}")

    assert response.status_code == 200
    body = response.data.decode()
    assert (
        "MODEL_SHOWN" in body
    )  # the page does show the hint, so the check means something
    assert BETTER not in body
    assert "Bolji savet" not in body and "Teacher One" not in body


# --- the list filter ----------------------------------------------------------------


def hint_rows(client: FlaskClient, assignment_id: int, query: str) -> list[int]:
    body = client.get(list_url(assignment_id, query)).data.decode()
    return sorted(int(i) for i in re.findall(r'<tr id="savet-(\d+)"', body))


def test_list_filters_by_teacher_hint(
    logged_in_teacher: FlaskClient, world: dict[str, int]
) -> None:
    post_form(logged_in_teacher, form_url(world["rejected"]), {"text": BETTER})
    assignment = world["assignment"]

    assert hint_rows(logged_in_teacher, assignment, "?better=yes") == [
        world["rejected"]
    ]
    assert hint_rows(logged_in_teacher, assignment, "?better=no") == sorted(
        [world["shown"], world["failed"]]
    )
    assert len(hint_rows(logged_in_teacher, assignment, "?better=maybe")) == 3


# --- the replay export --------------------------------------------------------------


def run_export(
    db: psycopg.Connection,
    since: str = "",
    prompt_version: str = "",
    max_cases: int = 30,
) -> list[dict[str, Any]]:
    """The export's query as psql would run it: no BEGIN/ROLLBACK, no backslash lines.

    psql turns :'name' into a quoted literal; here the same is done by hand, with the
    defaults the script's own \\set lines give (no filter, 30 cases).
    """
    text = EXPORT_SQL.read_text(encoding="utf-8")
    query = text.split("BEGIN READ ONLY;", 1)[1].rsplit("ROLLBACK;", 1)[0]
    for name, value in (
        ("since", since),
        ("prompt_version", prompt_version),
        ("max_cases", str(max_cases)),
    ):
        assert f":'{name}'" in query
        query = query.replace(f":'{name}'", "'" + value.replace("'", "''") + "'")
    return [row[0] for row in db.execute(query).fetchall()]


def test_export_carries_teacher_hint_texts_and_picks_those_cases_first(
    db: psycopg.Connection, logged_in_teacher: FlaskClient, world: dict[str, int]
) -> None:
    # 30 hints rated "not helpful" fill the export on their own, before ticket 042.
    for _ in range(30):
        submission = seed_submission(db, world["assignment"], world["student"], FAILED)
        rate(db, add_hint(db, submission, "shown"), world["student"], "not_helpful")
    post_form(logged_in_teacher, form_url(world["rejected"]), {"text": BETTER})

    cases = run_export(db)

    assert len(cases) == 30
    improved = [c for c in cases if c["picked_because"] == "teacher_hint"]
    assert len(improved) == 1
    case = improved[0]
    assert case["teacher_hints"] == [BETTER]
    assert case["shown_hint"]["shown"] is False
    assert case["shown_hint"]["leak_check_reason"] == "code_block"
    others = [c for c in cases if c is not case]
    assert all(c["teacher_hints"] == [] for c in others)
    assert all(c["shown_hint"]["shown"] is True for c in others)
    dump = json.dumps(cases)
    assert "Teacher One" not in dump and EMAIL not in dump
    assert "teacher_id" not in dump


C_WITH_NAMES = """#include <stdio.h>
// Marko Markovic, I-3
int main() {
    /* autor: Marko
       odeljenje I-3 */
    printf("http://x // nije komentar\\n"); /* Marko */ int x = 1; // Marko
    return 0;
}
/* Marko bez kraja
"""


@pytest.mark.parametrize("language", ["c", "cpp"])
def test_export_masks_c_comments_and_keeps_the_line_numbers(
    db: psycopg.Connection, world: dict[str, int], language: str
) -> None:
    # Ticket 070: a C or C++ comment is where a name would be; #include is code.
    submission = seed_submission(
        db, world["assignment"], world["student"], FAILED, code=C_WITH_NAMES
    )
    db.execute(
        "UPDATE submissions SET language = %s WHERE id = %s", (language, submission)
    )
    db.execute(
        "UPDATE test_results SET stderr_tail = %s WHERE submission_id = %s",
        ("red 2: error\n    2 | // Marko Markovic\n", submission),
    )
    rate(db, add_hint(db, submission, "shown"), world["student"], "not_helpful")

    [case] = [c for c in run_export(db) if c["language"] == language]

    assert case["code"] == (
        "#include <stdio.h>\n"
        "//\n"
        "int main() {\n"
        "    /*\n"
        "*/\n"
        '    printf("http://x // nije komentar\\n"); /**/ int x = 1; //\n'
        "    return 0;\n"
        "}\n"
        "/*\n*/"
    )
    assert case["code"].count("\n") == C_WITH_NAMES.count("\n")
    assert "Marko" not in json.dumps(case)
    assert {r["stderr_tail"] for r in case["results"]} == {"red 2: error\n    2 | //\n"}


def test_export_masks_the_students_name_and_a_rejected_hints_comments(
    db: psycopg.Connection, logged_in_teacher: FlaskClient, world: dict[str, int]
) -> None:
    # The seeded student is "Student One".
    db.execute(
        "UPDATE hints SET text = %s WHERE id = %s",
        ("Kod:\nx = 1  # student one\nSTUDENT je blizu.", world["rejected"]),
    )
    db.commit()
    post_form(
        logged_in_teacher,
        form_url(world["rejected"]),
        {"text": "Studenta, proveri petlju. Onesto ostaje. Pitaj Studentom."},
    )

    case = next(c for c in run_export(db) if c["picked_because"] == "teacher_hint")

    assert case["shown_hint"]["text"] == "Kod:\nx = 1  #\n[ime] je blizu."
    # Inflected forms (Studenta, Studentom) are masked by the stem; Onesto is longer
    # than the stem of One allows.
    assert case["teacher_hints"] == [
        "[ime], proveri petlju. Onesto ostaje. Pitaj [ime]."
    ]
    assert "Student One" not in json.dumps(case)


# --- the export's filters (ticket 119) ---------------------------------------------


def seed_shown_hints(
    db: psycopg.Connection, world: dict[str, int], versions: list[str]
) -> list[int]:
    """One rated-not-helpful shown hint per prompt version; returns the hint ids."""
    ids = []
    for version in versions:
        submission = seed_submission(db, world["assignment"], world["student"], FAILED)
        hint = add_hint(db, submission, "shown")
        db.execute(
            "UPDATE hints SET prompt_version = %s WHERE id = %s", (version, hint)
        )
        rate(db, hint, world["student"], "not_helpful")
        ids.append(hint)
    return ids


def versions_of(cases: list[dict[str, Any]]) -> list[str]:
    return [c["shown_hint"]["prompt_version"] for c in cases]


def test_export_since_keeps_hints_created_on_or_after_that_date(
    db: psycopg.Connection, world: dict[str, int]
) -> None:
    old, edge, new = seed_shown_hints(db, world, ["old", "edge", "new"])
    db.execute(
        "UPDATE hints SET created_at = '2026-12-14 23:59:59+00' WHERE id = %s", (old,)
    )
    db.execute(
        "UPDATE hints SET created_at = '2026-12-15 00:00:00+00' WHERE id = %s", (edge,)
    )
    db.execute("UPDATE hints SET created_at = '2026-12-20+00' WHERE id = %s", (new,))
    db.commit()
    seeded = ("old", "edge", "new")

    def seeded_versions(since: str = "") -> list[str]:
        # The world fixture's own hints are created now and move with today's date.
        return sorted(
            v for v in versions_of(run_export(db, since=since)) if v in seeded
        )

    assert seeded_versions() == ["edge", "new", "old"]
    assert seeded_versions(since="2026-12-15") == ["edge", "new"]


def test_export_prompt_version_keeps_only_that_version(
    db: psycopg.Connection, world: dict[str, int]
) -> None:
    seed_shown_hints(db, world, ["v6", "v7", "v7", "v8"])

    assert versions_of(run_export(db, prompt_version="v7")) == ["v7", "v7"]
    assert run_export(db, prompt_version="v9") == []
    assert run_export(db, prompt_version="x' OR 'a'='a") == []


def test_export_max_cases_caps_in_the_same_order_and_defaults_to_30(
    db: psycopg.Connection, world: dict[str, int]
) -> None:
    # One prompt version, one group: the order is the md5 order, which "case" numbers.
    seed_shown_hints(db, world, ["cap"] * 35)

    def ordered(**kwargs: Any) -> list[dict[str, Any]]:
        cases = run_export(db, prompt_version="cap", **kwargs)
        return sorted(cases, key=lambda c: c["case"])

    everything = ordered(max_cases=100)
    default = ordered()
    five = ordered(max_cases=5)

    assert len(everything) == 35
    assert len(default) == 30
    assert default == [{**c, "case": i + 1} for i, c in enumerate(everything[:30])]
    assert five == [{**c, "case": i + 1} for i, c in enumerate(everything[:5])]


def test_export_with_filters_still_masks_the_name_and_comments(
    db: psycopg.Connection, world: dict[str, int]
) -> None:
    [hint] = seed_shown_hints(db, world, ["v7"])
    db.execute(
        "UPDATE hints SET text = 'Student, pogledaj petlju.' WHERE id = %s", (hint,)
    )
    db.execute(
        "UPDATE submissions SET code = 'x = 1  # Student One' "
        "WHERE id = (SELECT submission_id FROM hints WHERE id = %s)",
        (hint,),
    )
    db.commit()

    [case] = run_export(db, since="2020-01-01", prompt_version="v7", max_cases=3)

    assert case["code"] == "x = 1  #"
    assert case["shown_hint"]["text"] == "[ime], pogledaj petlju."
    assert "Student One" not in json.dumps(case)


# --- the real script through psql ---------------------------------------------------

needs_psql = pytest.mark.skipif(shutil.which("psql") is None, reason="psql missing")


def run_psql(db_url: str, *variables: str) -> subprocess.CompletedProcess[str]:
    args = [arg for var in variables for arg in ("-v", var)]
    return subprocess.run(
        ["psql", "-qAt", *args, "-f", str(EXPORT_SQL), db_url],
        capture_output=True,
        text=True,
        check=False,
    )


@needs_psql
def test_psql_runs_the_script_without_variables_and_names_no_filter(
    db: psycopg.Connection, db_url: str, world: dict[str, int]
) -> None:
    seed_shown_hints(db, world, ["psqlv"])

    done = run_psql(db_url)

    assert done.returncode == 0, done.stderr
    assert "since none, prompt_version none, max_cases 30" in done.stderr
    assert "psqlv" in done.stdout
    assert len(done.stdout.splitlines()) == len(run_export(db))


@needs_psql
def test_psql_applies_all_three_variables(
    db: psycopg.Connection, db_url: str, world: dict[str, int]
) -> None:
    seed_shown_hints(db, world, ["psqlv"] * 3 + ["other"])

    done = run_psql(db_url, "since=2020-01-01", "prompt_version=psqlv", "max_cases=2")

    assert done.returncode == 0, done.stderr
    assert "since 2020-01-01, prompt_version psqlv, max_cases 2" in done.stderr
    cases = [json.loads(line) for line in done.stdout.splitlines()]
    assert versions_of(cases) == ["psqlv", "psqlv"]
    assert run_psql(db_url, "since=2999-01-01").stdout == ""


@needs_psql
@pytest.mark.parametrize(
    "variable", ["since=05.12.2026", "since=2026-13-45", "max_cases=0", "max_cases=x"]
)
def test_psql_refuses_a_bad_value_with_a_non_zero_exit(
    db_url: str, variable: str
) -> None:
    done = run_psql(db_url, variable)

    assert done.returncode != 0
    assert done.stdout == ""
    assert "ERROR" in done.stderr
