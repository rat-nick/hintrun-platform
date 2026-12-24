"""FR-123 (ticket 194): a failed AI run on the assignment form says why, in one mapping."""

import psycopg
import pytest
from flask.testing import FlaskClient
from test_check_pages import make_run, me_of, step_one
from test_tests_generation_pages import make_assignment, step_two

TIMEOUT = "AI nije odgovorio na vreme. Pokušajte ponovo"
RULES = "Odgovor AI-ja dvaput nije poštovao pravila."
UNREAD = "Odgovor AI-ja nije bilo moguće pročitati."
BUDGET = "Budžet je potrošen pre kraja."
OFF = "Server nije podešen za AI."
SERVER = "Greška na serveru. Pokušajte ponovo; ako se ponovi, javite administratoru."
NOT_BUILT = "Vaše rešenje se ne prevodi."

# (action, step page, the panel's own lead sentence)
PANELS = [
    ("tests", "two", "Predlozi testova nisu napravljeni."),
    ("clarity", "one", "Provera jasnoće nije uspela."),
    ("own_check", "two", "Provera nije uspela."),
    ("restory", "one", "Priča nije napisana."),
    ("solve", "two", "Rešenje nije napisano."),
]
REASONS = [
    ("LLMTimeoutError", TIMEOUT),
    ("OpeningRejectedError", RULES),
    ("LockedChangedError", RULES),
    ("SolutionRefusedError", RULES),
    (
        "SecondSolutionFailedError",
        "AI nije napisao ispravno rešenje za poređenje. Pokušajte ponovo.",
    ),
    ("UnreadableAnswerError", UNREAD),
    ("budget", BUDGET),
    ("assignment_budget", BUDGET),
    ("monthly_budget", BUDGET),
    ("drafts_off", OFF),
    ("RuntimeError", SERVER),
    ("unknown_action", SERVER),
]


@pytest.mark.parametrize(("action", "step", "lead"), PANELS)
@pytest.mark.parametrize(("reason", "sentence"), REASONS)
def test_each_failed_panel_says_why_from_the_runs_reason(
    logged_in_teacher: FlaskClient,
    db: psycopg.Connection,
    action: str,
    step: str,
    lead: str,
    reason: str,
    sentence: str,
) -> None:
    me = me_of(db)
    assignment_id = make_assignment(db, me)
    make_run(db, assignment_id, me, action, status="failed")
    db.execute("UPDATE assignment_ai_runs SET reason = %s", (reason,))
    db.commit()

    page = (step_one if step == "one" else step_two)(logged_in_teacher, assignment_id)

    assert lead in page
    assert sentence in page


def test_a_timed_out_tests_run_advises_fewer_tests_and_the_others_do_not(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    me = me_of(db)
    assignment_id = make_assignment(db, me)
    make_run(db, assignment_id, me, "tests", status="failed")
    db.execute("UPDATE assignment_ai_runs SET reason = 'LLMTimeoutError'")
    db.commit()

    assert "tražite manje testova" in step_two(logged_in_teacher, assignment_id)

    make_run(db, assignment_id, me, "clarity", status="failed")
    db.execute("UPDATE assignment_ai_runs SET reason = 'LLMTimeoutError'")
    db.commit()
    page = step_one(logged_in_teacher, assignment_id)
    assert TIMEOUT in page
    assert "manje testova" not in page


def test_an_own_check_whose_solution_does_not_build_says_so(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    me = me_of(db)
    assignment_id = make_assignment(db, me)
    make_run(db, assignment_id, me, "own_check", status="failed")
    db.execute("UPDATE assignment_ai_runs SET reason = 'ReferenceDoesNotBuildError'")
    db.commit()

    assert NOT_BUILT in step_two(logged_in_teacher, assignment_id)
