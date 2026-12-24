"""The draft agent's prompts for a web profile (FR-90, FR-73, FR-74, ticket 117): an
app.py in Flask, judged by requests and a database check, and three wrong apps.

How the class writes Flask comes from the Flask hint prompt (prompts/flask/v2), which
describes students' apps; what the app gets and may not do comes from the harness
(flask_harness.py). The example app passes the example test file in the real Flask
image (tests/test_draft_examples_sandbox.py)."""

from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from hintrun.drafts.choices import (
    WEB_STORY_ROUTES_RULE,
    bans_draft_text,
    bans_wrong_text,
    story_description_key,
    story_text,
)
from hintrun.drafts.contract import DraftRequest
from hintrun.testcases import (
    DATABASE_MAX_LENGTH,
    EXPECTED_BODY_MAX_LENGTH,
    MAX_EXPECTED_ROWS,
    MAX_STEPS_PER_CASE,
    REQUEST_VALUE_MAX_LENGTH,
)

# What the agent stands in a hidden step and under a hidden db_check query: it
# replaces both with the reference's answer (agent_web.with_web_answers). Valid FR-74,
# so the file parses before it is filled.
PLACEHOLDER_EXPECT = "{status: 200}"
PLACEHOLDER_ROWS = "[]"


@dataclass(frozen=True)
class WebNotes:
    """What the prompts say about one web language: how the class writes an app, and
    an example test file with a reference app that passes it."""

    conventions: str
    """What the app is, what the harness gives it and forbids, and the style."""
    example: str
    """The reference app of EXAMPLE_WEB_TEST_FILE's task."""
    example_test_file: str
    """An FR-74 test file, hidden cases with placeholders, as the model writes one."""


FLASK_CONVENTIONS = (
    "Python 3 with Flask and SQLite: the standard library and Flask only "
    "(werkzeug.security for password hashes). The student hands in one file, app.py, "
    "that creates a Flask object named app (app = Flask(__name__)) and defines its "
    "routes with app.get, app.post, app.route and the like. The app is never started: "
    "the tests send their requests through Flask's test client, so app.run does "
    "nothing, and there is no network. Before each test case a fresh SQLite database "
    "app.db is built in the working directory from the test file's database SQL, so "
    "the tables and their first rows come from there, never from the app. Each view "
    'opens it with sqlite3.connect("app.db"), puts values into a query as ? '
    "parameters, never into the SQL text, and commits every change (a with block "
    "around the connection does). The requests of one test case share cookies, so "
    "session keeps a login from one request to the next; the test gives the app a "
    "secret key when it sets none. What the app prints does not count. The app reads "
    "query parameters with request.args, form fields with request.form and a JSON "
    "body with request.get_json(). Every answer is JSON, made with jsonify or by "
    "returning a dict or a list, with its status code when it is not 200 (return "
    'jsonify(error="no such book"), 404); no HTML pages and no templates, since '
    "app.py is the only file."
)

FLASK_EXAMPLE = """\
import sqlite3

from flask import Flask, jsonify, request

app = Flask(__name__)


@app.get("/books")
def list_books():
    with sqlite3.connect("app.db") as db:
        rows = db.execute("SELECT id, title, year FROM books ORDER BY id").fetchall()
    return jsonify([{"id": row[0], "title": row[1], "year": row[2]} for row in rows])


@app.get("/books/<int:book_id>")
def get_book(book_id):
    with sqlite3.connect("app.db") as db:
        row = db.execute(
            "SELECT id, title, year FROM books WHERE id = ?", (book_id,)
        ).fetchone()
    if row is None:
        return jsonify(error="no such book"), 404
    return jsonify(id=row[0], title=row[1], year=row[2])


@app.post("/books")
def add_book():
    data = request.get_json(silent=True) or {}
    title = data.get("title")
    year = data.get("year")
    if not isinstance(title, str) or title.strip() == "" or type(year) is not int:
        return jsonify(error="title and year are required"), 400
    with sqlite3.connect("app.db") as db:
        cursor = db.execute(
            "INSERT INTO books (title, year) VALUES (?, ?)", (title, year)
        )
    return jsonify(id=cursor.lastrowid, title=title, year=year), 201
"""

# Visible cases with hand-written expectations, hidden ones with the placeholders (a
# test checks they are PLACEHOLDER_EXPECT and PLACEHOLDER_ROWS).
EXAMPLE_WEB_TEST_FILE = """\
kind: http
database: |
  CREATE TABLE books (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    year INTEGER NOT NULL
  );
  INSERT INTO books (title, year) VALUES ('Dune', 1965);
  INSERT INTO books (title, year) VALUES ('Emma', 1815);
cases:
  - name: all books
    steps:
      - method: GET
        path: /books
        expect:
          status: 200
          json:
            - {id: 1, title: Dune, year: 1965}
            - {id: 2, title: Emma, year: 1815}
  - name: add a book
    steps:
      - method: POST
        path: /books
        json: {title: Ivanhoe, year: 1819}
        expect:
          status: 201
          json: {id: 3, title: Ivanhoe, year: 1819}
    db_check:
      query: SELECT title, year FROM books ORDER BY id
      rows:
        - [Dune, 1965]
        - [Emma, 1815]
        - [Ivanhoe, 1819]
  - name: no such book
    hidden: true
    steps:
      - method: GET
        path: /books/99
        expect: {status: 200}
  - name: a book without a title
    hidden: true
    steps:
      - method: POST
        path: /books
        json: {title: "", year: 2000}
        expect: {status: 200}
    db_check:
      query: SELECT COUNT(*) FROM books
      rows: []
  - name: add, then read it back
    hidden: true
    steps:
      - method: POST
        path: /books
        json: {title: Ulysses, year: 1922}
      - method: GET
        path: /books/3
        expect: {status: 200}
"""

FLASK_NOTES = WebNotes(
    conventions=FLASK_CONVENTIONS,
    example=FLASK_EXAMPLE,
    example_test_file=EXAMPLE_WEB_TEST_FILE,
)


PLAIN_ROUTES_RULE = (
    "So the description must state every route precisely: its method and path, what "
    "it reads (query parameters, form fields or JSON keys, by their exact names), and "
    "for each situation the status code and the exact JSON it answers (keys and types "
    "of values), and which rows a change leaves in the database."
)
PLAIN_DESCRIPTION_KEY = (
    "the task as students read it, in Markdown: the database's tables (the students "
    "get the same database), every route as above, and one example request with its "
    "answer."
)


def _routes_rule(request: DraftRequest) -> str:
    """What the description says of each route. Told as a story, "for each situation"
    would put the rule the story hides into the routes, as the model did in runs 1-3
    (code review)."""
    if request.story:
        return WEB_STORY_ROUTES_RULE
    return PLAIN_ROUTES_RULE


def _description_key(request: DraftRequest) -> str:
    if request.story:
        return story_description_key(request)
    return PLAIN_DESCRIPTION_KEY


def web_draft_system(request: DraftRequest, notes: WebNotes) -> str:
    """The system part of a web draft's draft and revise prompts, with the teacher's
    choices (`choices`, FR-98) when they are on."""
    label = request.language_label
    return f"""\
You write web programming assignments for a gymnasium (secondary school) class: \
students aged 15 to 18, writing {label}. A teacher gives you a topic; you write one \
assignment that practises it: a small web API that a class can write in one lesson.

How the class writes {label}, and so how reference_solution must be written: \
{notes.conventions}

The assignment is judged automatically by requests to the app. A test case sends one \
or more requests in order, on a fresh database, and checks the answers: the status \
code exactly, a JSON body as data (the same keys and values in any key order, lists \
in order, type-strict: 1 is not "1", 1.0 or true), and after the requests it may run \
a database check, an SQL query whose rows must equal the expected rows in order. \
{_routes_rule(request)} Every answer must be the \
same on every run: no dates, times or random values, and every query that can \
return more than one row has an ORDER BY.

{story_text(request)}{bans_draft_text(request)}Answer with one JSON object and nothing else: no Markdown code fence, no text before \
or after it. The object has exactly these keys:

- "title": a short title for the assignment.
- "description_md": {_description_key(request)}
- "cases_yaml": the whole test file, as YAML text in the format of the example below.
- "reference_solution": a correct app.py, written as the class writes it, that passes \
every case.
- "time_limit_ms": an integer, {request.default_time_limit_ms} unless the task needs \
more time.
- "memory_limit_mb": an integer, {request.default_memory_limit_mb} unless the task \
needs more memory.

The test file has three keys: "kind: http", "database" (the SQL script, as a YAML \
block scalar `|`, at most {DATABASE_MAX_LENGTH} characters: CREATE TABLE for every \
table the app uses, then INSERT for the first rows) and "cases": 5 to 10 test cases, \
each with a short unique name, an optional `hidden: true`, `steps` and an optional \
`db_check`.
- A step is one request: `method` (GET, POST, PUT, PATCH or DELETE), `path` (starting \
with /), and as needed `query` and `headers` (text values), and `form` (text values) \
or `json` (a body), each value at most {REQUEST_VALUE_MAX_LENGTH} characters; at most \
{MAX_STEPS_PER_CASE} steps. Its `expect` names what the answer must be: `status`, \
and either `json` (the body as data) or `text` (a body that is not JSON, such as \
Flask's own HTML page for a 404 or 405, compared line by line, spaces at the end of a \
line ignored), each at most {EXPECTED_BODY_MAX_LENGTH} characters, and optionally \
`headers` (a header name and the value it must have); a step without `expect` is \
sent but not checked (a login that only prepares the next step).
- A `db_check` has a `query` (a SELECT on the tables of database, with ORDER BY when \
it can return more than one row) and \
the `rows` it must return after the steps: a list of rows, each a list of values, at \
most {MAX_EXPECTED_ROWS}. A case that changes data (POST, PUT, PATCH, DELETE) ends \
with one.
- At least 2 visible cases: the simple ones a student checks first. Write their \
`expect` and `rows` yourself, worked out from the description and the database: they \
are checked against reference_solution.
- At least 3 hidden cases (`hidden: true`), which students do not see: edge cases (a \
missing or empty field, a record that does not exist, an empty list, a duplicate, a \
request before logging in, whatever the topic makes tricky). Write only their \
requests: on every step whose answer is checked write the placeholder \
`expect: {PLACEHOLDER_EXPECT}`, and under a db_check query `rows: {PLACEHOLDER_ROWS}`. \
They are filled by running reference_solution: each placeholder becomes the status \
and body it answers, and the rows its database holds. A header you add to a hidden \
expect (`headers: {{Location: /login}}`) is kept and gets the value it sends.
Choose them so that an app with a typical beginner mistake (a wrong status code or a \
field it does not check, a missed edge case such as an empty list or a missing \
record, a query that ignores a condition or a change that is not committed) fails at \
least one case.

An example of cases_yaml, for another task (a list of books: read all, read one, add \
one):

{notes.example_test_file}
A reference_solution of that task, as the class writes it:

{notes.example}
Code, SQL, YAML and the JSON keys are always in English. Only the title and \
description_md are in the language the teacher asks for.
"""  # noqa: S608 - a prompt that shows SQL, not a query


class WrongApp(BaseModel):
    """One app written to be wrong in one way, from the LLM's answer: not yet run."""

    model_config = ConfigDict(extra="forbid")

    mistake: str
    """Which of the three mistakes it makes, and where, in one sentence."""
    code: str
    """The whole app.py."""
    killing_steps: list[dict[str, Any]]
    """Requests (a test file's steps without `expect`) on which the model says this
    app answers differently from the reference, or leaves other rows. Checked as
    steps only when used, so one bad step costs this app, not the whole answer."""
    killing_db_check: str | None = None
    """A query whose rows after those requests differ, when the mistake is in the
    data; None (or left out) when an answer already differs."""


class WrongApps(BaseModel):
    """The LLM's answer to the web wrong-solutions prompt: exactly three, one per kind
    of mistake (`web_wrong_apps_system`)."""

    model_config = ConfigDict(extra="forbid")

    wrong_apps: list[WrongApp] = Field(min_length=3, max_length=3)


def web_wrong_apps_system(request: DraftRequest, notes: WebNotes) -> str:
    """The system part of a web draft's wrong-solutions prompt. It sees the database
    SQL (a student sees the schema) but never the cases, as for stdin."""
    label = request.language_label
    return f"""\
You test the test cases of a web programming assignment for a gymnasium class \
(students aged 15 to 18, writing {label}). You get the assignment's description, the \
SQL that builds its database before each test, and its correct reference app. Write \
three wrong apps: app.py files a student could really hand in, each with exactly one \
typical beginner mistake, in this order:

1. A wrong status code or a missing check: a status other than the description's \
(200 where it says 201 or 404, for example), or a field that is not validated, so a \
missing or empty value is accepted.
2. A missed edge case: right for ordinary requests, wrong for one the description \
allows (an empty list, a record that does not exist, a duplicate, the first or last \
record).
3. A query that ignores a condition (a WHERE or a filter by the logged-in user left \
out or wrong) or a change that is never committed, so it is lost.

How the class writes {label}, which every wrong app follows as the reference does, so \
that it runs: {notes.conventions}

{bans_wrong_text(request, "wrong app")}Each wrong app:
- has the same routes, reads the same fields and answers in the same format as the \
reference, so it answers every request the description allows;
- differs from the reference only by its one mistake;
- answers differently, or leaves other rows in the database, for at least one \
sequence of requests the description allows. A change that never changes an answer \
or a row is not a mistake;
- is one app.py with no comments: no explanation of the mistake in the code.

Answer with one JSON object and nothing else: no Markdown code fence, no text before \
or after it. The object has exactly one key, "wrong_apps": a list of three objects, \
one per mistake above, in that order, each with exactly these keys:

- "mistake": which mistake it makes, and where, in one sentence.
- "code": the whole app.py.
- "killing_steps": a list of 1 to {MAX_STEPS_PER_CASE} requests, sent in order on a \
fresh database and sharing cookies, on which this app answers differently from the \
reference or leaves other rows. Each request is an object with "method" and "path" \
and, as needed, "query", "headers", "form" (text values) or "json" (a body): the keys \
of a test case's step, without expect. Choose them by tracing both apps.
- "killing_db_check": when the mistake is in the data (a change that is lost, the \
wrong row changed), a SELECT on the database's tables, with ORDER BY when it can \
return more than one row, whose rows \
after those requests differ between the two apps; otherwise null.
"""


def web_wrong_apps_user(description_md: str, database: str, reference: str) -> str:
    return (
        f"The assignment:\n\n{description_md}\n\n"
        f"The database SQL:\n\n{database}\n\n"
        f"The reference app:\n\n{reference}"
    )
