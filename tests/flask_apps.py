"""Student-style Flask apps and harness requests for the Flask profile's tests (FR-73).

Shared by the harness run on the host (test_flask_harness.py) and in the real image
(test_sandbox_flask.py), so both prove the same contract (ticket 057).
"""

import json
from pathlib import Path
from typing import Any

SHOP_EXAMPLE = (
    Path(__file__).parent.parent / "docs" / "examples" / "assignment_flask_shop"
)

# What a student might write: reads query, headers, form and JSON, keeps a session
# without setting a secret key, and opens app.db the way the assignment says.
APP = """import sqlite3

from flask import Flask, jsonify, request, session
from werkzeug.security import check_password_hash, generate_password_hash

print("ucitavam aplikaciju")
app = Flask(__name__)


def db():
    return sqlite3.connect("app.db")


@app.get("/hello")
def hello():
    print("u pogledu")
    name = request.args.get("ime", "svete")
    key = request.headers.get("X-Api-Key", "-")
    return f"zdravo {name} {key}"


@app.post("/users")
def add_user():
    name = request.form["name"]
    with db() as conn:
        conn.execute("INSERT INTO users (name) VALUES (?)", (name,))
    return "dodat", 201


@app.post("/api/users")
def add_user_json():
    data = request.get_json()
    with db() as conn:
        conn.execute("INSERT INTO users (name) VALUES (?)", (data["name"],))
    return jsonify(added=data["name"]), 201


@app.get("/api/users")
def list_users():
    with db() as conn:
        rows = conn.execute("SELECT name FROM users ORDER BY id").fetchall()
    return jsonify([name for (name,) in rows])


@app.post("/register")
def register():
    hashed = generate_password_hash(request.form["password"])
    with db() as conn:
        conn.execute(
            "INSERT INTO accounts (user, hash) VALUES (?, ?)",
            (request.form["user"], hashed),
        )
    return "registrovan", 201


@app.post("/login")
def login():
    with db() as conn:
        row = conn.execute(
            "SELECT hash FROM accounts WHERE user = ?", (request.form["user"],)
        ).fetchone()
    if row is None or not check_password_hash(row[0], request.form["password"]):
        return jsonify(error="pogresna lozinka"), 401
    session["user"] = request.form["user"]
    return jsonify(ok=True)


@app.get("/me")
def me():
    if "user" not in session:
        return jsonify(error="nisi prijavljen"), 401
    return jsonify(user=session["user"])


@app.get("/boom")
def boom():
    return 1 / 0
"""

DATABASE_SQL = """CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE accounts (user TEXT PRIMARY KEY, hash TEXT NOT NULL);
INSERT INTO users (name) VALUES ('ana');
"""

# The smallest app a student could hand in.
HELLO_APP = """from flask import Flask

app = Flask(__name__)


@app.get("/")
def index():
    return "Hello, world!"
"""

OUTPUT_LIMIT_KB = 512


def step(method: str, path: str, **fields: Any) -> dict[str, Any]:
    return {
        "method": method,
        "path": path,
        "query": fields.get("query"),
        "headers": fields.get("headers"),
        "form": fields.get("form"),
        "json": fields.get("json"),
    }


def harness_input(
    steps: list[dict[str, Any]],
    *,
    db_check_query: str | None = None,
    database_sql: str = DATABASE_SQL,
    output_limit_kb: int = OUTPUT_LIMIT_KB,
) -> str:
    return json.dumps(
        {
            "database_sql": database_sql,
            "steps": steps,
            "db_check_query": db_check_query,
            "output_limit_kb": output_limit_kb,
        }
    )


def login_steps() -> list[dict[str, Any]]:
    """Register, log in, then a route that needs the session cookie."""
    account = {"user": "ana", "password": "tajna123"}
    return [
        step("GET", "/me"),
        step("POST", "/register", form=account),
        step("POST", "/login", form=account),
        step("GET", "/me"),
    ]


# --- Web test files (ticket 058) -----------------------------------------------------

# The example of ticket 058's Notes, as a teacher would write it.
NOTES_EXAMPLE = """kind: http
database: |
  CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL);
  INSERT INTO users (username, password_hash) VALUES ('ana', 'scrypt:...');
cases:
  - name: login then profile
    steps:
      - method: POST
        path: /login
        form: {username: ana, password: tajna123}
        expect: {status: 302}
      - method: GET
        path: /me
        expect: {status: 200, json: {username: ana}}
  - name: missing api key
    hidden: true
    steps:
      - method: GET
        path: /api/items
        query: {limit: "5"}
        expect: {status: 401}
  - name: register stores the user
    steps:
      - method: POST
        path: /register
        json: {username: maja, password: lozinka1}
        expect: {status: 201}
    db_check:
      query: SELECT username FROM users ORDER BY id
      rows: [[ana], [maja]]
"""

# The seeded web assignment of `make seed` (ticket 059): a login with a session, a route
# reading a header and a query parameter, a form that is validated, a db_check. Its
# passwords are plain text so a case stays far below the memory limit (one scrypt hash
# reads about 32 MB, ticket 057).
SHOP_TEST_FILE = (SHOP_EXAMPLE / "tests.yaml").read_text(encoding="utf-8")

SHOP_APP = (SHOP_EXAMPLE / "app.py").read_text(encoding="utf-8")

# Three mistakes, each caught by exactly one case: the session key is misspelled
# (prijava pa profil), the API key is never checked (bez kljuca), and a short password
# is stored (kratka lozinka).
BROKEN_SHOP_APP = (
    SHOP_APP.replace('if "user" not in session:', 'if "korisnik" not in session:')
    .replace('if request.headers.get("X-Api-Key") != API_KEY:', "if False:")
    .replace("len(password) < 6", "len(password) < 1")
)
