"""FR-107: "Gde razred zapinje", the left column of the assignment's Uživo tab.

Which tests the class fails most, and which wrong outputs students produce, as
counts. The queries aggregate inside SQL and return no student id, name or username
(the page is for addressing the whole class, not for naming anyone); the student id is
used only to count each student once.
"""

from dataclasses import dataclass
from typing import Literal

import psycopg
import psycopg.rows

from hintrun.db import attempt_all_passed_sql
from hintrun.testcases import Case, cases_by_name, example_case, parse_test_file

Mode = Literal["sada", "danas"]
NOW: Mode = "sada"
TODAY: Mode = "danas"
# The value of `?zapinje=` that selects the second mode; anything else is the first.
TODAY_PARAM = "danas"

MAX_OUTPUTS_PER_TEST = 5
OUTPUT_DISPLAY_CHARS = 80

# Which submissions count. Sada: each enrolled student's latest checked submission, for
# students with no solving attempt (FR-37). Danas: every checked submission of an
# enrolled student made since midnight in the school's timezone, solved later or not.
_PICKED_NOW = f"""
    picked AS (
        SELECT DISTINCT ON (s.student_id) s.id, s.student_id
        FROM submissions AS s
        JOIN enrollments AS e ON e.student_id = s.student_id AND e.class_id = %(class_id)s
        WHERE s.assignment_id = %(assignment_id)s AND s.status = 'done'
          AND s.student_id NOT IN (
              SELECT x.student_id FROM submissions AS x
              WHERE x.assignment_id = %(assignment_id)s AND {attempt_all_passed_sql("x")}
          )
        ORDER BY s.student_id, s.created_at DESC, s.id DESC
    )
"""  # noqa: S608 - constants only; values are bound parameters
_PICKED_TODAY = """
    picked AS (
        SELECT s.id, s.student_id
        FROM submissions AS s
        JOIN enrollments AS e ON e.student_id = s.student_id AND e.class_id = %(class_id)s
        WHERE s.assignment_id = %(assignment_id)s AND s.status = 'done'
          AND s.created_at >= (date_trunc('day', now() AT TIME ZONE %(tz)s) AT TIME ZONE %(tz)s)
    )
"""
_PICKED = {NOW: _PICKED_NOW, TODAY: _PICKED_TODAY}


def rank_query(mode: Mode) -> str:
    """Per test: how many students fail it, and how many of the students looked at ran
    it (a test added mid-class has fewer than the others)."""
    return f"""
        WITH {_PICKED[mode]}
        SELECT t.test_name AS name, BOOL_OR(t.hidden) AS hidden,
               COUNT(DISTINCT p.student_id) FILTER (WHERE t.outcome <> 'passed') AS failing,
               COUNT(DISTINCT p.student_id) AS population
        FROM picked AS p
        JOIN test_results AS t ON t.submission_id = p.id
        GROUP BY t.test_name
        """  # noqa: S608 - constants only; values are bound parameters


def outputs_query(mode: Mode) -> str:
    """Per test and wrong output: how many students produced it. The text is the whole
    output on one line; two outputs that differ only after the display limit stay apart."""
    return rf"""
        WITH {_PICKED[mode]},
        bad AS (
            SELECT p.student_id, t.test_name, t.outcome,
                   CASE t.outcome
                       WHEN 'failed' THEN regexp_replace(
                           btrim(coalesce(t.output, ''), E' \t\r\n'), E'\\s*\\n\\s*', ' ↵ ', 'g')
                       WHEN 'error' THEN coalesce(
                           (regexp_match(btrim(coalesce(t.stderr_tail, ''), E' \t\r\n'), '[^\n]*$'))[1], '')
                       ELSE ''
                   END AS text
            FROM picked AS p
            JOIN test_results AS t ON t.submission_id = p.id
            WHERE t.outcome <> 'passed'
        )
        SELECT test_name AS name, outcome, text, COUNT(DISTINCT student_id) AS students
        FROM bad
        GROUP BY test_name, outcome, text
        ORDER BY test_name, students DESC, text
        """  # noqa: S608 - constants only; values are bound parameters


# Hints asked for a test, over the whole assignment whatever the mode: the question is
# whether the hints for this test help.
HINTS_QUERY = """
    SELECT h.target_test AS name, COUNT(*) AS asked,
           COUNT(*) FILTER (WHERE r.rating = 'not_helpful') AS not_helpful
    FROM hints AS h
    JOIN submissions AS s ON s.id = h.submission_id
    JOIN enrollments AS e ON e.student_id = s.student_id AND e.class_id = %(class_id)s
    LEFT JOIN hint_ratings AS r ON r.hint_id = h.id
    WHERE s.assignment_id = %(assignment_id)s AND h.target_test IS NOT NULL
    GROUP BY h.target_test
    """


@dataclass(frozen=True)
class WrongOutput:
    outcome: str
    text: str  # one line, at most OUTPUT_DISPLAY_CHARS characters; may be empty
    students: int


@dataclass(frozen=True)
class StuckTest:
    name: str
    hidden: bool
    failing: int
    population: int  # the students whose checked submission ran this test
    is_example: bool  # the case students see as the example (FR-31)
    input: str | None  # None: a web case, which has no stdin
    expected_output: str | None
    outputs: list[WrongOutput]  # most common first, at most MAX_OUTPUTS_PER_TEST
    more_outputs: int  # distinct wrong outputs beyond those shown
    hints_asked: int
    hints_not_helpful: int


@dataclass(frozen=True)
class WhereStuck:
    mode: Mode
    tests: list[StuckTest]  # most failed first


def shorten(text: str) -> str:
    if len(text) <= OUTPUT_DISPLAY_CHARS:
        return text
    return text[: OUTPUT_DISPLAY_CHARS - 1] + "…"


def chosen_mode(value: str | None) -> Mode:
    return TODAY if value == TODAY_PARAM else NOW


def get_where_stuck(
    conn: psycopg.Connection,
    assignment_id: int,
    class_id: int,
    test_file: str,
    mode: Mode,
    timezone: str,
) -> WhereStuck:
    params = {"assignment_id": assignment_id, "class_id": class_id, "tz": timezone}
    with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
        cur.execute(rank_query(mode), params)
        ranked = cur.fetchall()
        cur.execute(outputs_query(mode), params)
        wrong = cur.fetchall()
        cur.execute(HINTS_QUERY, params)
        hints = {row["name"]: row for row in cur.fetchall()}
    outputs_of: dict[str, list[WrongOutput]] = {}
    for row in wrong:
        outputs_of.setdefault(row["name"], []).append(
            WrongOutput(row["outcome"], shorten(row["text"]), row["students"])
        )
    cases = cases_by_name(test_file)
    example = example_case(parse_test_file(test_file)) if cases else None
    # A test removed or renamed since students ran it gets no row. A file that does
    # not parse has no cases: then every result is shown.
    in_file = [r for r in ranked if not cases or r["name"] in cases]
    tests = []
    for row in sorted(in_file, key=lambda r: (-r["failing"], r["name"])):
        name = row["name"]
        case = cases.get(name)
        outputs = outputs_of.get(name, [])
        tests.append(
            StuckTest(
                name=name,
                hidden=row["hidden"],
                failing=row["failing"],
                population=row["population"],
                is_example=example is not None and example.name == name,
                input=case.input if isinstance(case, Case) else None,
                expected_output=(
                    case.expected_output if isinstance(case, Case) else None
                ),
                outputs=outputs[:MAX_OUTPUTS_PER_TEST],
                more_outputs=max(0, len(outputs) - MAX_OUTPUTS_PER_TEST),
                hints_asked=hints[name]["asked"] if name in hints else 0,
                hints_not_helpful=hints[name]["not_helpful"] if name in hints else 0,
            )
        )
    return WhereStuck(mode, tests)
