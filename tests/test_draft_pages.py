"""The teacher's draft pages (FR-90, D67, ticket 099): ask for a draft, follow it in each
state, open it in the assignment form, who may see it, and drafts being off."""

import re
from decimal import Decimal

import psycopg
import pytest
from flask import Flask
from flask.testing import FlaskClient
from psycopg.types.json import Jsonb
from staff_helpers import OTHER_EMAIL, make_admin
from web_helpers import EMAIL, PASSWORD, log_in, post_form, seed_class, seed_teacher
from werkzeug.test import TestResponse

from hintrun.config import Settings
from hintrun.drafts.stub import (
    STUB_CASES_YAML,
    STUB_SOLUTION,
    STUB_WEB_CASES_YAML,
    STUB_WEB_SOLUTION,
)
from hintrun.request_context import SETTINGS_KEY
from hintrun.testcases import EMPTY_STDIN_FILE

TOPIC = "Petlje: ispisati brojeve od 1 do n."
DRAFT = {
    "title": "Zbir dva broja",
    "description_md": "Učitaj **dva** broja i ispiši zbir.",
    "cases_yaml": STUB_CASES_YAML,
    "reference_solution": STUB_SOLUTION,
    "time_limit_ms": 1000,
    "memory_limit_mb": 64,
}


def one_value(db: psycopg.Connection, query: str, *params: object) -> object:
    row = db.execute(query, params).fetchone()
    assert row is not None
    return row[0]


def insert_draft(
    db: psycopg.Connection,
    teacher_id: int,
    *,
    language: str = "python",
    status: str = "done",
    draft: dict[str, object] | None = DRAFT,
    note: str = "Proverite ograničenja.",
    verified: bool = True,
    reason: str | None = None,
    topic: str = TOPIC,
    cost: str = "0",
) -> int:
    outcome = Jsonb({"draft": draft, "note": note}) if status == "done" else None
    row = db.execute(
        "INSERT INTO assignment_drafts (teacher_id, topic, language, ui_language, "
        "status, outcome, verified, error_reason, total_cost) "
        "VALUES (%s, %s, %s, 'sr', %s, %s, %s, %s, %s) RETURNING id",
        (
            teacher_id,
            topic,
            language,
            status,
            outcome,
            verified and status == "done",
            reason,
            Decimal(cost),
        ),
    ).fetchone()
    db.commit()
    assert row is not None
    return int(row[0])


def insert_step(db: psycopg.Connection, draft_id: int) -> None:
    db.execute(
        "INSERT INTO draft_steps (draft_id, step_no, kind, name, started_at, "
        "duration_ms, summary) VALUES (%s, 1, 'tool', 'run_cases', NOW(), 1500, "
        "'3 od 3 testa prolazi')",
        (draft_id,),
    )
    db.execute(
        "INSERT INTO draft_steps (draft_id, step_no, kind, name, started_at, "
        "duration_ms, model, input_tokens, output_tokens, cost) "
        "VALUES (%s, 2, 'llm', 'write_draft', NOW(), 2500, 'stub', 10, 10, 0.0012)",
        (draft_id,),
    )
    db.commit()


@pytest.fixture
def teacher_id(db: psycopg.Connection) -> int:
    return seed_teacher(db)


@pytest.fixture
def class_id(db: psycopg.Connection, teacher_id: int) -> int:
    return seed_class(db, teacher_id)


@pytest.fixture
def teacher_client(anon_client: FlaskClient, class_id: int) -> FlaskClient:
    assert log_in(anon_client, EMAIL).status_code == 302
    return anon_client


def other_client(
    app: Flask, db: psycopg.Connection, *, admin: bool = False
) -> tuple[FlaskClient, int]:
    other = seed_teacher(db, email=OTHER_EMAIL, password=PASSWORD)
    if admin:
        make_admin(db, other)
    client = app.test_client()
    assert log_in(client, OTHER_EMAIL).status_code == 302
    return client, other


def make_from_draft(client: FlaskClient, class_id: int, draft: object) -> TestResponse:
    """ "Napravi zadatak iz nacrta": the button's post (FR-90, ticket 172)."""
    return post_form(
        client, f"/teacher/class/{class_id}/assignments/new", {"nacrt": str(draft)}
    )


def made_page(client: FlaskClient, response: TestResponse, step: str) -> str:
    """A step of the assignment a draft made."""
    return page(client, response.location.split("?")[0].rsplit("/", 1)[0] + "/" + step)


def page(client: FlaskClient, url: str) -> str:
    response = client.get(url)
    assert response.status_code == 200
    return response.get_data(as_text=True)


# --- asking for a draft -------------------------------------------------------------


def test_the_form_has_the_topic_the_language_and_the_no_names_line(
    teacher_client: FlaskClient, class_id: int
) -> None:
    body = page(teacher_client, f"/teacher/class/{class_id}/drafts/new")

    assert '<textarea class="hr-textarea" id="tema" name="topic"' in body
    assert 'maxlength="2000"' in body
    assert "Ne pišite imena učenika" in body
    assert "disabled" not in body


def set_class_languages(
    db: psycopg.Connection, class_id: int, names: list[str]
) -> None:
    db.execute("UPDATE classes SET languages = %s WHERE id = %s", (names, class_id))
    db.commit()


def test_the_form_offers_the_classes_languages_of_both_kinds_first_one_chosen(
    teacher_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    set_class_languages(db, class_id, ["python", "c", "flask"])

    body = page(teacher_client, f"/teacher/class/{class_id}/drafts/new")

    assert '<select class="hr-select" id="jezik" name="language"' in body
    assert '<option value="python" selected>' in body
    assert '<option value="c">' in body
    assert '<optgroup label="Ulaz i izlaz programa">' in body
    assert '<optgroup label="Web aplikacija"><option' in body.replace("\n", "").replace(
        "      ", ""
    )
    assert '<option value="flask">' in body
    assert 'value="nasm"' not in body  # the class does not allow it
    assert "Za sada samo ovaj jezik" not in body


def test_a_class_with_one_language_of_each_kind_still_has_the_choice(
    teacher_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    set_class_languages(db, class_id, ["python"])

    body = page(teacher_client, f"/teacher/class/{class_id}/drafts/new")

    # FR-75: a class that allows no web profile is offered all of them.
    assert "<select" in body
    assert '<option value="python" selected>' in body
    assert "Za sada samo ovaj jezik" not in body


def test_the_chosen_language_is_queued(
    teacher_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    set_class_languages(db, class_id, ["python", "c"])

    response = post_form(
        teacher_client,
        f"/teacher/class/{class_id}/drafts/new",
        {"topic": TOPIC, "language": "c"},
    )

    assert response.status_code == 303
    assert one_value(db, "SELECT language FROM assignment_drafts") == "c"


@pytest.mark.parametrize("bad", ["nasm", "cobol", ""])
def test_a_language_the_class_does_not_allow_is_refused_and_keeps_the_topic(
    teacher_client: FlaskClient, class_id: int, db: psycopg.Connection, bad: str
) -> None:
    set_class_languages(db, class_id, ["python", "c"])

    response = post_form(
        teacher_client,
        f"/teacher/class/{class_id}/drafts/new",
        {"topic": TOPIC, "language": bad},
    )

    assert response.status_code == 400
    body = response.get_data(as_text=True)
    assert "Taj jezik kurs ne dozvoljava" in body
    assert TOPIC in body
    assert one_value(db, "SELECT COUNT(*) FROM assignment_drafts") == 0


def test_sending_the_form_queues_a_draft_and_opens_its_page(
    teacher_client: FlaskClient, class_id: int, teacher_id: int, db: psycopg.Connection
) -> None:
    response = post_form(
        teacher_client, f"/teacher/class/{class_id}/drafts/new", {"topic": TOPIC}
    )

    draft_id = one_value(db, "SELECT id FROM assignment_drafts")
    assert response.status_code == 303
    assert response.headers["Location"].endswith(
        f"/teacher/draft/{draft_id}?kurs={class_id}"
    )
    row = db.execute(
        "SELECT teacher_id, topic, language, ui_language, status FROM assignment_drafts"
    ).fetchone()
    assert row == (teacher_id, TOPIC, "python", "sr", "queued")


def test_the_draft_gets_the_language_of_the_class(
    teacher_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    db.execute("UPDATE classes SET ui_language = 'en'")
    db.commit()

    post_form(teacher_client, f"/teacher/class/{class_id}/drafts/new", {"topic": TOPIC})

    assert one_value(db, "SELECT ui_language FROM assignment_drafts") == "en"


@pytest.mark.parametrize(
    ("topic", "message"),
    [("   ", "Opišite temu."), ("x" * 2001, "duža od 2000 znakova")],
)
def test_a_bad_topic_queues_nothing_and_says_why(
    teacher_client: FlaskClient,
    class_id: int,
    db: psycopg.Connection,
    topic: str,
    message: str,
) -> None:
    response = post_form(
        teacher_client, f"/teacher/class/{class_id}/drafts/new", {"topic": topic}
    )

    assert response.status_code == 400
    assert message in response.get_data(as_text=True)
    assert one_value(db, "SELECT COUNT(*) FROM assignment_drafts") == 0


# --- FR-98: how the task is told, and banned names ------------------------------------


def test_the_form_offers_the_story_choice_no_story_first_and_the_banned_names(
    teacher_client: FlaskClient, class_id: int
) -> None:
    body = page(teacher_client, f"/teacher/class/{class_id}/drafts/new")

    assert "Formulacija zadatka" in body
    assert (
        '<input type="radio" name="story" value="0" checked>'
        '<span class="hr-check__text">Direktno, bez priče</span>'
    ) in body
    assert (
        '<input type="radio" name="story" value="1">'
        '<span class="hr-check__text">Kroz priču: učenik treba da prepozna šta se '
        "zapravo traži</span>"
    ) in body
    assert "Zabranjene funkcije i biblioteke" in body
    assert 'name="forbidden"' in body
    help_text = re.search(
        r'<p class="hr-field__help" id="zabrane-help">(.*?)</p>', body
    )
    assert help_text is not None
    assert "zarezom, tačkom i zarezom, razmakom ili novim redom" in help_text[1]
    assert "Najviše 20 imena." in help_text[1]
    assert "sorted, max, itertools" in help_text[1]
    assert "Opis zadatka će reći učenicima" in help_text[1]
    assert "samo za Python i Flask" in help_text[1]
    assert "Ne pišite imena učenika" in help_text[1]
    assert "Ne pišite imena učenika" in body  # still on the topic


def test_the_story_choice_and_the_banned_names_are_stored(
    teacher_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    response = post_form(
        teacher_client,
        f"/teacher/class/{class_id}/drafts/new",
        {
            "topic": TOPIC,
            "story": "1",
            "forbidden": "sorted, max\r\nitertools  sorted,os.path",
        },
    )

    assert response.status_code == 303
    row = db.execute("SELECT story, forbidden FROM assignment_drafts").fetchone()
    assert row == (True, ["sorted", "max", "itertools", "os.path"])


@pytest.mark.parametrize("fields", [{}, {"story": "0", "forbidden": " \r\n, "}])
def test_without_a_choice_a_draft_has_no_story_and_no_bans(
    teacher_client: FlaskClient,
    class_id: int,
    db: psycopg.Connection,
    fields: dict[str, str],
) -> None:
    response = post_form(
        teacher_client,
        f"/teacher/class/{class_id}/drafts/new",
        {"topic": TOPIC, **fields},
    )

    assert response.status_code == 303
    assert db.execute("SELECT story, forbidden FROM assignment_drafts").fetchone() == (
        False,
        [],
    )


@pytest.mark.parametrize(
    ("typed", "message"),
    [
        ("sorted, učenik", "„učenik” nije ime funkcije ni biblioteke"),
        ("sorted()", "„sorted()” nije ime funkcije ni biblioteke"),
        ("a b c", "Možete zabraniti najviše 2 imena. Uklonite višak."),
    ],
)
def test_bad_banned_names_queue_nothing_and_the_form_keeps_everything(
    app: Flask,
    monkeypatch: pytest.MonkeyPatch,
    teacher_client: FlaskClient,
    class_id: int,
    db: psycopg.Connection,
    typed: str,
    message: str,
) -> None:
    set_draft_settings(app, monkeypatch, forbidden_max_names=2)
    set_class_languages(db, class_id, ["python", "c"])

    response = post_form(
        teacher_client,
        f"/teacher/class/{class_id}/drafts/new",
        {"topic": TOPIC, "language": "c", "story": "1", "forbidden": typed},
    )

    assert response.status_code == 400
    body = response.get_data(as_text=True)
    assert message in body
    assert 'id="zabrane-err"' in body and 'aria-invalid="true"' in body
    assert TOPIC in body
    assert '<option value="c" selected>' in body
    assert '<input type="radio" name="story" value="1" checked>' in body
    assert f"\n{typed}</textarea>" in body
    assert one_value(db, "SELECT COUNT(*) FROM assignment_drafts") == 0


def test_a_refused_language_also_shows_a_bad_banned_name(
    teacher_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    set_class_languages(db, class_id, ["python", "c"])

    response = post_form(
        teacher_client,
        f"/teacher/class/{class_id}/drafts/new",
        {"topic": TOPIC, "language": "nasm", "forbidden": "sorted()"},
    )

    assert response.status_code == 400
    body = response.get_data(as_text=True)
    assert "Taj jezik kurs ne dozvoljava" in body
    assert "„sorted()” nije ime funkcije ni biblioteke" in body
    assert one_value(db, "SELECT COUNT(*) FROM assignment_drafts") == 0


def test_a_long_bad_name_is_cut_in_the_error(
    teacher_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    response = post_form(
        teacher_client,
        f"/teacher/class/{class_id}/drafts/new",
        {"topic": TOPIC, "forbidden": "y" * 65},
    )

    assert response.status_code == 400
    body = response.get_data(as_text=True)
    assert "„" + "y" * 39 + "…”" in body
    assert one_value(db, "SELECT COUNT(*) FROM assignment_drafts") == 0


def test_the_draft_page_shows_the_story_choice_and_the_banned_names(
    teacher_client: FlaskClient,
    class_id: int,
    teacher_id: int,
    db: psycopg.Connection,
) -> None:
    draft_id = insert_draft(db, teacher_id)
    db.execute(
        "UPDATE assignment_drafts SET story = true, forbidden = %s WHERE id = %s",
        (["sorted", "itertools"], draft_id),
    )
    db.commit()

    body = page(teacher_client, f"/teacher/draft/{draft_id}?kurs={class_id}")

    assert "Formulacija zadatka: kroz priču" in body
    assert "Zabranjeno u rešenju:" in body
    assert (
        '<code class="hr-tag hr-tag--outline hr-mono">sorted</code>'
        '<code class="hr-tag hr-tag--outline hr-mono">itertools</code>'
    ) in body


def test_a_draft_from_before_the_choices_shows_no_story_and_no_bans(
    teacher_client: FlaskClient,
    class_id: int,
    teacher_id: int,
    db: psycopg.Connection,
) -> None:
    draft_id = insert_draft(db, teacher_id)  # the columns' defaults, as after migrating

    body = page(teacher_client, f"/teacher/draft/{draft_id}?kurs={class_id}")

    assert "Formulacija zadatka: bez priče" in body
    assert "Zabranjeno u rešenju" not in body


def test_a_second_request_while_one_waits_is_refused(
    teacher_client: FlaskClient,
    class_id: int,
    teacher_id: int,
    db: psycopg.Connection,
) -> None:
    insert_draft(db, teacher_id, status="running")

    response = post_form(
        teacher_client, f"/teacher/class/{class_id}/drafts/new", {"topic": TOPIC}
    )

    assert response.status_code == 409
    assert "Jedan nacrt se već piše" in response.get_data(as_text=True)
    assert one_value(db, "SELECT COUNT(*) FROM assignment_drafts") == 1


def test_a_finished_draft_does_not_block_the_next(
    teacher_client: FlaskClient,
    class_id: int,
    teacher_id: int,
    db: psycopg.Connection,
) -> None:
    insert_draft(db, teacher_id, status="failed", reason="abandoned")

    response = post_form(
        teacher_client, f"/teacher/class/{class_id}/drafts/new", {"topic": TOPIC}
    )

    assert response.status_code == 303
    assert one_value(db, "SELECT COUNT(*) FROM assignment_drafts") == 2


# --- drafts off ---------------------------------------------------------------------


def set_draft_settings(
    app: Flask, monkeypatch: pytest.MonkeyPatch, **changes: object
) -> None:
    """Give the app settings with these `[drafts]` values (the job reads the same)."""
    settings: Settings = app.extensions[SETTINGS_KEY]
    drafts = settings.drafts.model_copy(update=changes)
    monkeypatch.setitem(
        app.extensions, SETTINGS_KEY, settings.model_copy(update={"drafts": drafts})
    )


def spend_on_drafts(db: psycopg.Connection, draft_id: int, cost: str) -> None:
    """An LLM step of the draft, this month: what the job's budget counts."""
    db.execute(
        "INSERT INTO draft_steps (draft_id, step_no, kind, name, started_at, "
        "duration_ms, model, input_tokens, output_tokens, cost) "
        "VALUES (%s, 1, 'llm', 'generate', NOW(), 1, 'm', 1, 1, %s)",
        (draft_id, Decimal(cost)),
    )
    db.commit()


def test_a_cap_of_zero_explains_instead_of_queueing(
    app: Flask,
    teacher_client: FlaskClient,
    class_id: int,
    db: psycopg.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_draft_settings(app, monkeypatch, monthly_cost_cap=Decimal(0))

    form = page(teacher_client, f"/teacher/class/{class_id}/drafts/new")
    response = post_form(
        teacher_client, f"/teacher/class/{class_id}/drafts/new", {"topic": TOPIC}
    )

    assert "Nacrti zadataka su isključeni" in form
    assert 'type="submit" disabled' in form
    assert response.status_code == 409
    assert "Nacrti zadataka su isključeni" in response.get_data(as_text=True)
    assert one_value(db, "SELECT COUNT(*) FROM assignment_drafts") == 0


def test_a_spent_monthly_budget_explains_instead_of_queueing(
    app: Flask,
    teacher_client: FlaskClient,
    class_id: int,
    teacher_id: int,
    db: psycopg.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_draft_settings(app, monkeypatch, monthly_cost_cap=Decimal(1))
    spent = insert_draft(db, teacher_id, status="failed", reason="abandoned")
    spend_on_drafts(db, spent, "1.5")

    response = post_form(
        teacher_client, f"/teacher/class/{class_id}/drafts/new", {"topic": TOPIC}
    )

    assert response.status_code == 409
    assert "Budžet za nacrte je potrošen" in response.get_data(as_text=True)
    assert one_value(db, "SELECT COUNT(*) FROM assignment_drafts") == 1


def test_a_budget_with_room_left_queues(
    app: Flask,
    teacher_client: FlaskClient,
    class_id: int,
    teacher_id: int,
    db: psycopg.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_draft_settings(app, monkeypatch, monthly_cost_cap=Decimal(1))
    # The draft's total_cost is not what counts: the steps' cost this month is.
    spent = insert_draft(db, teacher_id, status="failed", reason="abandoned", cost="5")
    spend_on_drafts(db, spent, "0.5")

    response = post_form(
        teacher_client, f"/teacher/class/{class_id}/drafts/new", {"topic": TOPIC}
    )

    assert response.status_code == 303


# --- the draft page in each state ---------------------------------------------------


@pytest.mark.parametrize("status", ["queued", "running"])
def test_a_waiting_draft_polls_and_has_a_refresh_without_javascript(
    teacher_client: FlaskClient, teacher_id: int, db: psycopg.Connection, status: str
) -> None:
    draft_id = insert_draft(db, teacher_id, status=status)

    body = page(teacher_client, f"/teacher/draft/{draft_id}")

    assert f'hx-get="/teacher/draft/{draft_id}/panel?shown=' in body
    assert '<noscript><meta http-equiv="refresh"' in body
    assert TOPIC in body


def test_the_poll_answers_204_when_nothing_changed_and_the_panel_when_a_step_came(
    teacher_client: FlaskClient, teacher_id: int, db: psycopg.Connection
) -> None:
    draft_id = insert_draft(db, teacher_id, status="running")
    url = f"/teacher/draft/{draft_id}/panel"
    body = page(teacher_client, f"/teacher/draft/{draft_id}")
    token = re.search(r"panel\?shown=([^\"&]+)", body)
    assert token is not None

    same = teacher_client.get(f"{url}?shown={token.group(1)}")
    assert same.status_code == 204
    assert same.data == b""

    insert_step(db, draft_id)
    changed = teacher_client.get(f"{url}?shown={token.group(1)}")
    assert changed.status_code == 200
    assert "Šta je agent radio" in changed.get_data(as_text=True)


def test_the_poll_route_swaps_a_waiting_panel_and_ends_with_a_finished_one(
    teacher_client: FlaskClient, teacher_id: int, db: psycopg.Connection
) -> None:
    draft_id = insert_draft(db, teacher_id, status="running")
    assert "hx-get" in page(teacher_client, f"/teacher/draft/{draft_id}/panel")

    db.execute(
        "UPDATE assignment_drafts SET status = 'done', verified = TRUE, "
        "outcome = %s WHERE id = %s",
        (Jsonb({"draft": DRAFT, "note": ""}), draft_id),
    )
    db.commit()
    finished = page(teacher_client, f"/teacher/draft/{draft_id}/panel")

    assert "hx-get" not in finished
    assert "Zbir dva broja" in finished


@pytest.mark.parametrize(
    ("reason", "words"),
    [
        ("DraftBudgetExceeded", "potrošio odobreni budžet"),
        ("budget_spent", "naišlo na grešku"),
        ("abandoned", "prekinuto"),
        ("ValueError", "naišlo na grešku"),
    ],
)
def test_a_failed_draft_says_why_in_plain_words(
    teacher_client: FlaskClient,
    teacher_id: int,
    db: psycopg.Connection,
    reason: str,
    words: str,
) -> None:
    draft_id = insert_draft(db, teacher_id, status="failed", reason=reason)

    body = page(teacher_client, f"/teacher/draft/{draft_id}")

    assert "Nacrt nije napravljen" in body
    assert words in body
    assert reason not in body  # the class name is for the log, not for the teacher
    assert "hx-get" not in body


def test_a_verified_draft_shows_everything_the_teacher_needs(
    teacher_client: FlaskClient,
    class_id: int,
    teacher_id: int,
    db: psycopg.Connection,
) -> None:
    draft_id = insert_draft(db, teacher_id, cost="0.0012")
    insert_step(db, draft_id)

    body = page(teacher_client, f"/teacher/draft/{draft_id}?kurs={class_id}")

    assert "Proveren" in body and "Nije proveren" not in body
    assert "Proverite ograničenja." in body  # the agent's note
    assert "<strong>dva</strong>" in body  # the description, rendered (FR-49)
    assert "3 testa" in body and "1 skriven" in body
    assert body.count("hr-testcase__name") == 3
    assert "Skriven" in body or "skriven" in body
    assert "split" in body and "hr-code" in body  # the highlighted solution
    assert "vreme 1000 ms" in body and "memorija 64 MB" in body
    # The step list: kind, name, duration, cost, outcome.
    assert "Šta je agent radio" in body and "2 koraka" in body
    assert "run_cases" in body and "write_draft" in body
    assert "1.5 s" in body and "0.0012" in body and "3 od 3 testa prolazi" in body
    assert f'name="nacrt" value="{draft_id}"' in body


def test_an_unverified_draft_says_so_in_words(
    teacher_client: FlaskClient, class_id: int, teacher_id: int, db: psycopg.Connection
) -> None:
    draft_id = insert_draft(db, teacher_id, verified=False)

    body = page(teacher_client, f"/teacher/draft/{draft_id}?kurs={class_id}")

    assert "Nije proveren" in body
    assert "Nije potvrđeno" in body


def ban_draft(
    db: psycopg.Connection,
    teacher_id: int,
    reference: str,
    forbidden: list[str],
    *,
    verified: bool = False,
    checked: list[dict[str, object]] | None = None,
) -> int:
    """A done draft with banned names; `checked`: what its final check stored (None:
    nothing, as before ticket 125 or a check that found no banned name)."""
    draft_id = insert_draft(
        db,
        teacher_id,
        draft={**DRAFT, "reference_solution": reference},
        verified=verified,
    )
    db.execute(
        "UPDATE assignment_drafts SET forbidden = %s WHERE id = %s",
        (forbidden, draft_id),
    )
    if checked is not None:
        db.execute(
            "UPDATE assignment_drafts SET outcome = outcome || %s WHERE id = %s",
            (Jsonb({"banned": checked}), draft_id),
        )
    db.commit()
    return draft_id


# `sorted` on line 4, `max` on lines 2 and 5.
BANNED_REFERENCE = (
    "a, b = map(int, input().split())\n"
    "m = max(a, b)\n"
    "\n"
    "xs = sorted([a, b])\n"
    "print(xs[0] + max(xs))\n"
)


def test_an_unverified_draft_whose_reference_uses_a_banned_name_says_which(
    teacher_client: FlaskClient, class_id: int, teacher_id: int, db: psycopg.Connection
) -> None:
    checked: list[dict[str, object]] = [
        {"name": "max", "lines": [2, 5]},
        {"name": "sorted", "lines": [4]},
    ]
    draft_id = ban_draft(
        db, teacher_id, BANNED_REFERENCE, ["sorted", "max"], checked=checked
    )

    body = page(teacher_client, f"/teacher/draft/{draft_id}?kurs={class_id}")

    assert "Nije proveren" in body
    assert (
        'Rešenje koristi zabranjeno: <code class="hr-mono">max</code> (redovi 2, 5), '
        '<code class="hr-mono">sorted</code> (red 4).'
    ) in body
    assert "Nije potvrđeno" not in body


@pytest.mark.parametrize(
    ("verified", "checked"),
    [
        # From before ticket 125, or unverified for another reason: the check stored
        # nothing, so the page does not read the code (which uses `sorted`) itself.
        (False, None),
        # Verified: nothing to explain.
        (True, None),
    ],
)
def test_without_banned_names_from_the_final_check_the_generic_sentence_stays(
    teacher_client: FlaskClient,
    class_id: int,
    teacher_id: int,
    db: psycopg.Connection,
    verified: bool,
    checked: list[dict[str, object]] | None,
) -> None:
    draft_id = ban_draft(
        db, teacher_id, BANNED_REFERENCE, ["sorted"], verified=verified, checked=checked
    )

    body = page(teacher_client, f"/teacher/draft/{draft_id}?kurs={class_id}")

    assert "Rešenje koristi zabranjeno" not in body
    assert ("Nije potvrđeno" in body) is not verified


def test_a_draft_the_agent_gave_up_on_shows_its_note_and_no_button(
    teacher_client: FlaskClient, class_id: int, teacher_id: int, db: psycopg.Connection
) -> None:
    draft_id = insert_draft(db, teacher_id, draft=None, note="Tema je preširoka.")

    body = page(teacher_client, f"/teacher/draft/{draft_id}?kurs={class_id}")

    assert "Agent nije napravio nacrt" in body and "Tema je preširoka." in body
    assert "nacrt=" not in body


def test_unparsable_cases_are_shown_as_text(
    teacher_client: FlaskClient, class_id: int, teacher_id: int, db: psycopg.Connection
) -> None:
    broken = {**DRAFT, "cases_yaml": "cases: [oops"}
    draft_id = insert_draft(db, teacher_id, draft=broken, verified=False)

    body = page(teacher_client, f"/teacher/draft/{draft_id}?kurs={class_id}")

    assert "nisu u ispravnom obliku" in body and "cases: [oops" in body


def test_the_button_needs_a_class_the_viewer_sees(
    teacher_client: FlaskClient, teacher_id: int, db: psycopg.Connection
) -> None:
    draft_id = insert_draft(db, teacher_id)

    body = page(teacher_client, f"/teacher/draft/{draft_id}?kurs=999999")

    assert "nacrt=" not in body
    assert "Otvorite nacrt sa stranice kursa" in body


# --- who sees it --------------------------------------------------------------------


def test_another_teachers_draft_looks_missing(
    app: Flask,
    teacher_client: FlaskClient,
    class_id: int,
    teacher_id: int,
    db: psycopg.Connection,
) -> None:
    mine = insert_draft(db, teacher_id)
    stranger, _ = other_client(app, db)

    for url in (
        f"/teacher/draft/{mine}",
        f"/teacher/draft/{mine}/panel",
        "/teacher/draft/999999",
    ):
        assert stranger.get(url).status_code == 404
    assert stranger.get(f"/teacher/class/{class_id}/drafts/new").status_code == 404
    assert teacher_client.get(f"/teacher/draft/{mine}").status_code == 200


def test_another_teachers_draft_cannot_fill_my_form(
    app: Flask, class_id: int, teacher_id: int, db: psycopg.Connection
) -> None:
    theirs_owner = seed_teacher(db, email=OTHER_EMAIL, password=PASSWORD)
    theirs = insert_draft(db, theirs_owner)
    mine = app.test_client()
    assert log_in(mine, EMAIL).status_code == 302

    response = make_from_draft(mine, class_id, theirs)

    assert response.status_code == 404


def test_an_admin_sees_every_draft(
    app: Flask, teacher_id: int, db: psycopg.Connection
) -> None:
    draft_id = insert_draft(db, teacher_id)
    admin, _ = other_client(app, db, admin=True)

    assert admin.get(f"/teacher/draft/{draft_id}").status_code == 200


def test_the_class_page_lists_my_drafts_newest_first_and_nobody_elses(
    teacher_client: FlaskClient,
    class_id: int,
    teacher_id: int,
    db: psycopg.Connection,
) -> None:
    other = seed_teacher(db, email=OTHER_EMAIL, password=PASSWORD)
    insert_draft(db, teacher_id, topic="prva tema", draft=None)
    insert_draft(db, teacher_id, status="queued", topic="druga tema")
    insert_draft(db, other, topic="tudja tema")

    body = page(teacher_client, f"/teacher/class/{class_id}/zadaci")

    assert body.index("druga tema") < body.index("prva tema")
    assert "tudja tema" not in body
    assert "Nacrt zadatka" in body
    assert f"/teacher/class/{class_id}/drafts/new" in body


def test_the_class_page_shows_no_list_without_drafts(
    teacher_client: FlaskClient, class_id: int
) -> None:
    assert "Nacrti zadataka" not in page(
        teacher_client, f"/teacher/class/{class_id}/zadaci"
    )


# --- opening it in the assignment form ----------------------------------------------


def test_a_draft_becomes_a_closed_assignment_with_every_step_filled(
    teacher_client: FlaskClient,
    class_id: int,
    teacher_id: int,
    db: psycopg.Connection,
) -> None:
    draft_id = insert_draft(db, teacher_id)

    response = make_from_draft(teacher_client, class_id, draft_id)

    assert response.status_code == 303
    assert re.fullmatch(r"/teacher/assignment/\d+/edit/tekst", response.location)
    assert one_value(db, "SELECT COUNT(*) FROM assignments") == 1
    assert one_value(db, "SELECT open FROM assignments") is False
    one = made_page(teacher_client, response, "tekst")
    assert 'value="Zbir dva broja"' in one and "Učitaj **dva** broja" in one
    two = made_page(teacher_client, response, "resenje")
    assert "input().split()" in two  # the plain text in the editor
    for name in ("small", "negative", "large"):
        assert f'value="{name}"' in two
    three = made_page(teacher_client, response, "podesavanja")
    assert 'value="1000"' in three and 'value="64"' in three
    # FR-93, FR-96: a draft opens like any new assignment, both boxes ticked.
    assert 'name="editor_completion" value="1" checked>' in three
    assert 'name="hints_enabled" value="1" checked>' in three
    # FR-82: the solution is queued for its check on the draft's tests.
    assert one_value(db, "SELECT COUNT(*) FROM reference_checks") == 1


def test_cases_the_form_cannot_load_stay_in_the_paste_box(
    teacher_client: FlaskClient,
    class_id: int,
    teacher_id: int,
    db: psycopg.Connection,
) -> None:
    broken = {**DRAFT, "cases_yaml": "cases: [oops"}
    draft_id = insert_draft(db, teacher_id, draft=broken, verified=False)

    response = make_from_draft(teacher_client, class_id, draft_id)

    # Step 2 opens, with the text as the agent wrote it and the reason.
    assert response.status_code == 303
    assert re.fullmatch(
        rf"/teacher/assignment/\d+/edit/resenje\?nacrt={draft_id}", response.location
    )
    body = page(teacher_client, response.location)
    assert "cases: [oops" in body and "YAML nije ispravan" in body
    assert 'value="Zbir dva broja"' in made_page(teacher_client, response, "tekst")
    assert one_value(db, "SELECT test_file FROM assignments") == EMPTY_STDIN_FILE


def test_a_draft_without_a_result_makes_no_assignment(
    teacher_client: FlaskClient,
    class_id: int,
    teacher_id: int,
    db: psycopg.Connection,
) -> None:
    draft_id = insert_draft(db, teacher_id, draft=None)

    response = make_from_draft(teacher_client, class_id, draft_id)

    assert response.status_code == 404
    assert one_value(db, "SELECT COUNT(*) FROM assignments") == 0


def test_a_superscript_digit_in_an_id_is_not_a_server_error(
    teacher_client: FlaskClient, class_id: int, teacher_id: int, db: psycopg.Connection
) -> None:
    draft_id = insert_draft(db, teacher_id)

    assert teacher_client.get(f"/teacher/draft/{draft_id}?kurs=²").status_code == 200
    assert make_from_draft(teacher_client, class_id, "²").status_code == 404


def test_a_draft_waiting_for_minutes_keeps_polling(
    teacher_client: FlaskClient, teacher_id: int, db: psycopg.Connection
) -> None:
    draft_id = insert_draft(db, teacher_id, status="running")
    db.execute("UPDATE assignment_drafts SET created_at = NOW() - interval '10 min'")
    db.commit()

    body = page(teacher_client, f"/teacher/draft/{draft_id}")

    assert "hx-get" in body and "duže nego obično" not in body


def test_deeply_nested_cases_show_as_text_not_an_error(
    teacher_client: FlaskClient, teacher_id: int, db: psycopg.Connection
) -> None:
    deep = {**DRAFT, "cases_yaml": "cases: " + "[" * 5000}
    draft_id = insert_draft(db, teacher_id, draft=deep, verified=False)

    assert teacher_client.get(f"/teacher/draft/{draft_id}").status_code == 200


def test_the_class_list_tags_a_draft_without_a_result(
    teacher_client: FlaskClient, class_id: int, teacher_id: int, db: psycopg.Connection
) -> None:
    insert_draft(db, teacher_id, draft=None, verified=False)

    body = page(teacher_client, f"/teacher/class/{class_id}/zadaci")

    assert "Bez nacrta" in body and "Nije proveren" not in body


@pytest.mark.parametrize("bad", ["abc", "999999"])
def test_a_missing_or_malformed_draft_id_is_404(
    teacher_client: FlaskClient, class_id: int, bad: str
) -> None:
    response = make_from_draft(teacher_client, class_id, bad)

    assert response.status_code == 404


def test_a_c_draft_page_names_c_and_highlights_it_as_c(
    teacher_client: FlaskClient, teacher_id: int, db: psycopg.Connection
) -> None:
    draft_id = insert_draft(
        db,
        teacher_id,
        language="c",
        draft={
            **DRAFT,
            "reference_solution": "#include <stdio.h>\nint main(void){return 0;}",
        },
    )

    body = page(teacher_client, f"/teacher/draft/{draft_id}")

    assert '<span class="hr-tag">C</span>' in body
    assert (
        '<span class="c-kt">int</span>' in body
    )  # a C type, which Python would not mark


def test_the_form_from_a_c_draft_has_c_as_the_reference_language(
    teacher_client: FlaskClient, class_id: int, teacher_id: int, db: psycopg.Connection
) -> None:
    draft_id = insert_draft(db, teacher_id, language="c")

    response = make_from_draft(teacher_client, class_id, draft_id)
    body = made_page(teacher_client, response, "resenje")

    assert '<option value="c" data-highlight="c" selected>' in body


# --- web (Flask) drafts (ticket 118) --------------------------------------------------


def test_a_class_with_only_a_web_profile_shows_it_without_a_choice(
    teacher_client: FlaskClient,
    class_id: int,
    anon_client: FlaskClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings: Settings = anon_client.application.extensions[SETTINGS_KEY]
    only_web = settings.model_copy(
        update={
            "languages": {
                name: profile
                for name, profile in settings.languages.items()
                if profile.test_kind == "http"
            }
        }
    )
    monkeypatch.setitem(anon_client.application.extensions, SETTINGS_KEY, only_web)

    body = page(teacher_client, f"/teacher/class/{class_id}/drafts/new")

    assert '<span class="hr-tag">Flask</span>' in body
    assert "<select" not in body
    assert "zahteve web aplikaciji" in body
    assert 'type="hidden" name="language" value="flask"' in body


def test_a_web_profile_the_class_allows_is_queued(
    teacher_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    set_class_languages(db, class_id, ["python", "flask"])

    response = post_form(
        teacher_client,
        f"/teacher/class/{class_id}/drafts/new",
        {"topic": TOPIC, "language": "flask"},
    )

    assert response.status_code == 303
    assert one_value(db, "SELECT language FROM assignment_drafts") == "flask"


def test_a_web_profile_the_school_does_not_have_is_refused_keeping_the_topic(
    teacher_client: FlaskClient, class_id: int, db: psycopg.Connection
) -> None:
    response = post_form(
        teacher_client,
        f"/teacher/class/{class_id}/drafts/new",
        {"topic": TOPIC, "language": "django"},
    )

    assert response.status_code == 400
    assert TOPIC in response.get_data(as_text=True)
    assert one_value(db, "SELECT COUNT(*) FROM assignment_drafts") == 0


WEB_DRAFT = {
    **DRAFT,
    "title": "Spisak stavki",
    "cases_yaml": STUB_WEB_CASES_YAML,
    "reference_solution": STUB_WEB_SOLUTION,
    "memory_limit_mb": 128,
}


def test_a_web_draft_shows_requests_expected_responses_and_the_database(
    teacher_client: FlaskClient, teacher_id: int, db: psycopg.Connection
) -> None:
    draft_id = insert_draft(db, teacher_id, language="flask", draft=WEB_DRAFT)

    body = page(teacher_client, f"/teacher/draft/{draft_id}")

    assert "3 testa, 1 skriven" in body
    assert "Zahtev 1:" in body and "GET /api/items" in body
    assert "Očekivano: Status" in body
    assert "Očekivani izlaz" not in body  # a web case has no stdin and stdout
    assert "Baza podataka" in body
    assert "olovka" in body and "INSERT" in body  # the SQL, highlighted
    assert '<span class="hr-tag">Flask</span>' in body
    assert "home" in body  # the reference app


def test_a_web_draft_whose_test_file_does_not_parse_shows_it_as_text(
    teacher_client: FlaskClient, teacher_id: int, db: psycopg.Connection
) -> None:
    broken = "kind: http\ncases: [oops\n"
    draft_id = insert_draft(
        db, teacher_id, language="flask", draft={**WEB_DRAFT, "cases_yaml": broken}
    )

    body = page(teacher_client, f"/teacher/draft/{draft_id}")

    assert "nisu u ispravnom obliku" in body
    assert "cases: [oops" in body
    assert "INSERT" not in body


def test_the_form_from_a_web_draft_is_the_web_form_with_every_field_filled(
    teacher_client: FlaskClient,
    class_id: int,
    teacher_id: int,
    db: psycopg.Connection,
) -> None:
    draft_id = insert_draft(db, teacher_id, language="flask", draft=WEB_DRAFT)

    response = make_from_draft(teacher_client, class_id, draft_id)
    assert response.status_code == 303
    assert 'value="Spisak stavki"' in made_page(teacher_client, response, "tekst")
    body = made_page(teacher_client, response, "resenje")

    assert "CREATE TABLE items" in body  # the SQL field
    assert "path: /api/items" in body  # the cases box
    assert "kind: http" not in body and "database: |" not in body
    assert "def home" in body
    assert 'value="128"' in made_page(teacher_client, response, "podesavanja")
    # One web profile: the form has no language choice, the draft's one is implied.
    assert 'name="reference_language"' not in body
    assert one_value(db, "SELECT COUNT(*) FROM assignments") == 1


def test_a_web_draft_that_does_not_parse_fills_the_form_with_the_text_as_it_is(
    teacher_client: FlaskClient,
    class_id: int,
    teacher_id: int,
    db: psycopg.Connection,
) -> None:
    draft_id = insert_draft(
        db,
        teacher_id,
        language="flask",
        draft={**WEB_DRAFT, "cases_yaml": "just text"},
    )

    response = make_from_draft(teacher_client, class_id, draft_id)

    assert response.status_code == 303
    # The other fields are still filled; the cases box holds the file as it is.
    assert 'value="Spisak stavki"' in made_page(teacher_client, response, "tekst")
    assert "just text" in page(teacher_client, response.location)
