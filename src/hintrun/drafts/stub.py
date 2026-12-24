"""A stand-in agent, so the draft job runs end to end before the real one exists.

`stub_agent` is the `drafts.agent = "stub"` agent: it calls the LLM once and each tool
once, so every kind of step reaches `draft_steps`, then returns a fixed example draft
whatever the topic. Since ticket 098 the LLM and the tools are the real ones: each
stub draft is one tiny paid LLM call (a few dozen tokens) and two sandbox runs (its
own and the job's final check).
"""

from hintrun.drafts.contract import Draft, DraftOutcome, DraftRequest, DraftTools
from hintrun.llm import LLMProvider, Prompt

# The fixed example: the sum of two numbers, in FR-5a's format.
STUB_CASES_YAML = r"""cases:
  - name: small
    input: "1 2\n"
    expected_output: "3\n"
  - name: negative
    input: "-5 2\n"
    expected_output: "-3\n"
  - name: large
    hidden: true
    input: "1000000 2000000\n"
    expected_output: "3000000\n"
"""
STUB_SOLUTION = "a, b = map(int, input().split())\nprint(a + b)\n"
STUB_TEXTS = {
    "sr": (
        "Zbir dva broja",
        "Učitaj dva cela broja iz jednog reda i ispiši njihov zbir.",
        "Probni agent: ovo je stalni primer, ne zadatak o tvojoj temi.",
    ),
    "en": (
        "Sum of two numbers",
        "Read two integers from one line and print their sum.",
        "Stub agent: this is a fixed example, not an assignment on your topic.",
    ),
}

# The fixed web example (FR-90, ticket 118): a Flask app with a home page and a list of
# items from its database, in FR-74's test file format (the SQL is inside the file).
STUB_WEB_CASES_YAML = """kind: http
database: |
  CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
  INSERT INTO items (name) VALUES ('olovka'), ('sveska');
cases:
  - name: home
    steps:
      - method: GET
        path: /
        expect: {status: 200, text: Zdravo}
  - name: items
    steps:
      - method: GET
        path: /api/items
        expect:
          status: 200
          json: [{name: olovka}, {name: sveska}]
  - name: missing
    hidden: true
    steps:
      - method: GET
        path: /nema
        expect: {status: 404}
"""
STUB_WEB_SOLUTION = """import sqlite3

from flask import Flask, jsonify

app = Flask(__name__)


@app.get("/")
def home():
    return "Zdravo"


@app.get("/api/items")
def items():
    with sqlite3.connect("app.db") as conn:
        rows = conn.execute("SELECT name FROM items ORDER BY id").fetchall()
    return jsonify([{"name": name} for (name,) in rows])
"""
STUB_WEB_TEXTS = {
    "sr": (
        "Spisak stavki",
        "Napravi Flask aplikaciju: početna strana vraća „Zdravo”, a `/api/items` vraća JSON listu imena stavki iz baze.",
    ),
    "en": (
        "List of items",
        "Build a Flask app: the home page returns “Zdravo”, and `/api/items` returns a JSON list of the item names from the database.",
    ),
}
STUB_TIME_LIMIT_MS = 1000
STUB_MEMORY_LIMIT_MB = 64
# A Flask app needs more than a stdin program.
STUB_WEB_MEMORY_LIMIT_MB = 128


def stub_web_draft(ui_language: str) -> Draft:
    """The fixed web example in `ui_language` (English for any other)."""
    title, description = STUB_WEB_TEXTS.get(ui_language, STUB_WEB_TEXTS["en"])
    return Draft(
        title=title,
        description_md=description,
        cases_yaml=STUB_WEB_CASES_YAML,
        reference_solution=STUB_WEB_SOLUTION,
        time_limit_ms=STUB_TIME_LIMIT_MS,
        memory_limit_mb=STUB_WEB_MEMORY_LIMIT_MB,
    )


def stub_draft(ui_language: str) -> Draft:
    """The fixed example in `ui_language` (English for any other)."""
    title, description, _ = STUB_TEXTS.get(ui_language, STUB_TEXTS["en"])
    return Draft(
        title=title,
        description_md=description,
        cases_yaml=STUB_CASES_YAML,
        reference_solution=STUB_SOLUTION,
        time_limit_ms=STUB_TIME_LIMIT_MS,
        memory_limit_mb=STUB_MEMORY_LIMIT_MB,
    )


def stub_agent(
    request: DraftRequest, tools: DraftTools, llm: LLMProvider
) -> DraftOutcome:
    """Exercise the LLM and both tools once, then return the fixed example."""
    # The draft provider asks for JSON mode, which OpenAI refuses for a prompt
    # without the word JSON.
    llm.generate(
        Prompt(system="You are a test stub.", user='Reply with the JSON {"ok": true}.')
    )
    _, _, note = STUB_TEXTS.get(request.ui_language, STUB_TEXTS["en"])
    if request.test_kind == "http":
        tools.check_cases(STUB_WEB_CASES_YAML)
        tools.run_cases(STUB_WEB_SOLUTION, STUB_WEB_CASES_YAML)
        return DraftOutcome(draft=stub_web_draft(request.ui_language), note=note)
    tools.check_cases(STUB_CASES_YAML)
    tools.run_cases(STUB_SOLUTION, STUB_CASES_YAML)
    return DraftOutcome(draft=stub_draft(request.ui_language), note=note)
