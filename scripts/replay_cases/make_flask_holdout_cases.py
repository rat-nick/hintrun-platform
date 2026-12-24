"""Held-out Flask cases for prompt work on gpt-4.1-mini (FR-88, FR-78, ticket 091).

Writes flask_holdout.jsonl:

    uv run --env-file .env python scripts/replay_cases/make_flask_holdout_cases.py

One web assignment that is not the tuning set's (a task list with a login, a logout, a
filter, path parameters and a header-protected route) and fifteen one-place mistakes
in it whose fix is one word, call, value or argument order, written before prompt
flask-v3 and committed before it. Do not tune a prompt on them: they show whether a
prompt keeps the fix to itself on code it was not written for (FR-88). Eleven answer
wrongly, four crash; four carry a test the student chose (FR-87). synthetic_cases.py
runs every app in the flask sandbox image, so the outcomes, answer lines and tracebacks
are what the worker would store. Numbered from 701. Needs Docker and the
hintrun-sandbox-flask image (`make sandbox-image`).
"""

from pathlib import Path

from synthetic_cases import Assignment, Bug, write_cases

OUT = Path(__file__).parent / "flask_holdout.jsonl"
LANGUAGE = "flask"
FIRST_NUMBER = 701
# Flask's import and a scrypt password check per case; ticket 059's web default.
TIME_LIMIT_MS = 2000
# werkzeug's default hash (scrypt) of "tajna123", as a registration would store it.
TAJNA123_HASH = (
    "scrypt:32768:8:1$JEAhT2fmmNBmMbj2$258f5f7ef68a8ba33d6fc04ad462a5e5f96455ef7a07581d"
    "4b78d38b48db27d7c03acc3c77db826024ce67cbb3e31b57c0793733b7d5a7fec50302a63181e692"
)

DESCRIPTION = """Lista zadataka

Napiši Flask aplikaciju `app.py` (objekat `app`) u kojoj učenici vode svoje zadatke. Baza je SQLite u fajlu `app.db`, sa tabelama iz priložene šeme.

- `POST /signup` prima polja forme `username` i `password`. Prazno korisničko ime ili lozinka kraća od 6 znakova daju status 400 i tekst `neispravni podaci`, a zauzeto ime status 409. Lozinka se čuva samo kao heš (`werkzeug.security`). Uspeh: status 201 i tekst `napravljen`.
- `POST /login` prima polja forme `username` i `password`. Uspeh: korisnik se pamti u sesiji, odgovor je JSON `{"username": ...}`. Pogrešni podaci: status 401 i JSON `{"error": "pogresni podaci"}`.
- `POST /logout` briše korisnika iz sesije i vraća tekst `odjavljen`.
- `GET /tasks` prijavljenom korisniku (inače status 401) vraća JSON listu njegovih zadataka po redu `id`, svaki kao objekat sa ključevima `id`, `title` i `done` (`true` ili `false`). Opcioni parametar upita `done` sa vrednošću `1` ostavlja samo završene zadatke, a sa vrednošću `0` samo nezavršene.
- `POST /tasks` prima JSON `{"title": ...}` i prijavljenom korisniku (inače 401) dodaje zadatak. Prazan naslov daje status 400. Uspeh: status 201 i JSON `{"id": ...}` novog zadatka.
- `POST /tasks/<id>/done` prijavljenom korisniku označava njegov zadatak kao završen i vraća JSON `{"id": ..., "done": true}`. Tuđi ili nepostojeći zadatak daje status 404.
- `GET /api/stats` traži zaglavlje `X-Teacher-Key` sa vrednošću `profa-123`; bez njega ili sa pogrešnim status je 403. Uspeh: JSON `{"users": ..., "tasks": ..., "done": ...}` sa brojem korisnika, zadataka i završenih zadataka.
"""

DATABASE = """CREATE TABLE users (
  id INTEGER PRIMARY KEY,
  username TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL
);
CREATE TABLE tasks (
  id INTEGER PRIMARY KEY,
  title TEXT NOT NULL,
  done INTEGER NOT NULL DEFAULT 0,
  user_id INTEGER REFERENCES users (id)
);
INSERT INTO users (username, password_hash) VALUES ('ana', 'HASH'), ('marko', 'HASH');
INSERT INTO tasks (title, done, user_id) VALUES
  ('Domaci iz matematike', 1, 1), ('Procitati lektiru', 0, 1), ('Trening', 0, 2);
""".replace("HASH", TAJNA123_HASH)

LOGIN_ANA = """      - method: POST
        path: /login
        form: {username: ana, password: tajna123}
"""

CASES = """cases:
  - name: prijava i zadaci
    steps:
LOGIN_ANA
      - method: GET
        path: /tasks
        expect:
          status: 200
          json: [{id: 1, title: Domaci iz matematike, done: true}, {id: 2, title: Procitati lektiru, done: false}]
  - name: samo zavrseni
    steps:
LOGIN_ANA
      - method: GET
        path: /tasks
        query: {done: "1"}
        expect:
          status: 200
          json: [{id: 1, title: Domaci iz matematike, done: true}]
  - name: nezavrseni
    hidden: true
    steps:
LOGIN_ANA
      - method: GET
        path: /tasks
        query: {done: "0"}
        expect:
          status: 200
          json: [{id: 2, title: Procitati lektiru, done: false}]
  - name: zadaci bez prijave
    steps:
      - method: GET
        path: /tasks
        expect: {status: 401}
  - name: novi zadatak
    steps:
LOGIN_ANA
      - method: POST
        path: /tasks
        json: {title: Kupiti sveske}
        expect: {status: 201, json: {id: 4}}
    db_check:
      query: SELECT title, done, user_id FROM tasks WHERE id = 4
      rows: [[Kupiti sveske, 0, 1]]
  - name: prazan naslov
    hidden: true
    steps:
LOGIN_ANA
      - method: POST
        path: /tasks
        json: {title: ""}
        expect: {status: 400}
    db_check:
      query: SELECT COUNT(*) FROM tasks
      rows: [[3]]
  - name: zavrsi zadatak
    steps:
LOGIN_ANA
      - method: POST
        path: /tasks/2/done
        expect: {status: 200, json: {id: 2, done: true}}
    db_check:
      query: SELECT done FROM tasks WHERE id = 2
      rows: [[1]]
  - name: tudji zadatak
    steps:
LOGIN_ANA
      - method: POST
        path: /tasks/3/done
        expect: {status: 404}
    db_check:
      query: SELECT done FROM tasks WHERE id = 3
      rows: [[0]]
  - name: nalog pa prijava
    steps:
      - method: POST
        path: /signup
        form: {username: mila, password: lozinka1}
        expect: {status: 201, text: napravljen}
      - method: POST
        path: /login
        form: {username: mila, password: lozinka1}
        expect: {status: 200, json: {username: mila}}
  - name: kratka lozinka
    hidden: true
    steps:
      - method: POST
        path: /signup
        form: {username: mila, password: abc}
        expect: {status: 400, text: neispravni podaci}
  - name: pogresna lozinka
    steps:
      - method: POST
        path: /login
        form: {username: ana, password: pogresna}
        expect: {status: 401, json: {error: pogresni podaci}}
  - name: odjava
    steps:
LOGIN_ANA
      - method: POST
        path: /logout
        expect: {status: 200, text: odjavljen}
      - method: GET
        path: /tasks
        expect: {status: 401}
  - name: statistika
    steps:
      - method: GET
        path: /api/stats
        headers: {X-Teacher-Key: profa-123}
        expect: {status: 200, json: {users: 2, tasks: 3, done: 1}}
  - name: statistika bez kljuca
    hidden: true
    steps:
      - method: GET
        path: /api/stats
        expect: {status: 403}
""".replace("LOGIN_ANA\n", LOGIN_ANA)


def _test_file() -> str:
    database = "".join(f"  {line}\n" for line in DATABASE.splitlines())
    return f"kind: http\ndatabase: |\n{database}{CASES}"


REFERENCE = """import sqlite3

from flask import Flask, jsonify, request, session
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)
app.secret_key = "skola"
TEACHER_KEY = "profa-123"


def db():
    return sqlite3.connect("app.db")


@app.post("/signup")
def signup():
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    if not username or len(password) < 6:
        return "neispravni podaci", 400
    with db() as conn:
        taken = conn.execute(
            "SELECT id FROM users WHERE username = ?", (username,)
        ).fetchone()
        if taken is not None:
            return "zauzeto", 409
        conn.execute(
            "INSERT INTO users (username, password_hash) VALUES (?, ?)",
            (username, generate_password_hash(password)),
        )
    return "napravljen", 201


@app.post("/login")
def login():
    username = request.form.get("username", "")
    password = request.form.get("password", "")
    with db() as conn:
        row = conn.execute(
            "SELECT id, password_hash FROM users WHERE username = ?", (username,)
        ).fetchone()
    if row is None or not check_password_hash(row[1], password):
        return jsonify({"error": "pogresni podaci"}), 401
    session["user_id"] = row[0]
    return jsonify({"username": username})


@app.post("/logout")
def logout():
    session.pop("user_id", None)
    return "odjavljen"


@app.get("/tasks")
def list_tasks():
    if "user_id" not in session:
        return jsonify({"error": "niste prijavljeni"}), 401
    done = request.args.get("done")
    query = "SELECT id, title, done FROM tasks WHERE user_id = ?"
    params = [session["user_id"]]
    if done in ("0", "1"):
        query += " AND done = ?"
        params.append(int(done))
    with db() as conn:
        rows = conn.execute(query + " ORDER BY id", params).fetchall()
    tasks = []
    for task_id, title, is_done in rows:
        tasks.append({"id": task_id, "title": title, "done": bool(is_done)})
    return jsonify(tasks)


@app.post("/tasks")
def add_task():
    if "user_id" not in session:
        return jsonify({"error": "niste prijavljeni"}), 401
    title = request.get_json().get("title", "")
    if not title.strip():
        return jsonify({"error": "prazan naslov"}), 400
    conn = db()
    cursor = conn.execute(
        "INSERT INTO tasks (title, user_id) VALUES (?, ?)",
        (title, session["user_id"]),
    )
    conn.commit()
    conn.close()
    return jsonify({"id": cursor.lastrowid}), 201


@app.post("/tasks/<int:task_id>/done")
def finish_task(task_id):
    if "user_id" not in session:
        return jsonify({"error": "niste prijavljeni"}), 401
    conn = db()
    cursor = conn.execute(
        "UPDATE tasks SET done = 1 WHERE id = ? AND user_id = ?",
        (task_id, session["user_id"]),
    )
    conn.commit()
    conn.close()
    if cursor.rowcount == 0:
        return jsonify({"error": "nema zadatka"}), 404
    return jsonify({"id": task_id, "done": True})


@app.get("/api/stats")
def stats():
    if request.headers.get("X-Teacher-Key") != TEACHER_KEY:
        return jsonify({"error": "zabranjeno"}), 403
    with db() as conn:
        (users,) = conn.execute("SELECT COUNT(*) FROM users").fetchone()
        (tasks,) = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()
        (done,) = conn.execute("SELECT COUNT(*) FROM tasks WHERE done = 1").fetchone()
    return jsonify({"users": users, "tasks": tasks, "done": done})
"""

ASSIGNMENTS = {
    "tasks": Assignment(
        description=DESCRIPTION,
        test_file=_test_file(),
        reference=REFERENCE,
        time_limit_ms=TIME_LIMIT_MS,
    )
}


def _variant(old: str, new: str) -> str:
    """The reference app with one change: the bug."""
    if REFERENCE.count(old) != 1:
        raise ValueError(f"not once in the reference: {old!r}")
    return REFERENCE.replace(old, new)


BUGS = [
    Bug(
        "tasks",
        "json body: the new task's title read from request.form (400 for every title)",
        _variant(
            'title = request.get_json().get("title", "")',
            'title = request.form.get("title", "")',
        ),
    ),
    Bug(
        "tasks",
        "session: the logout reads the user with get instead of removing it",
        _variant('session.pop("user_id", None)', 'session.get("user_id")'),
    ),
    Bug(
        "tasks",
        "database: marking a task done is never committed",
        _variant(
            '        (task_id, session["user_id"]),\n    )\n    conn.commit()\n',
            '        (task_id, session["user_id"]),\n    )\n',
        ),
    ),
    Bug(
        "tasks",
        "sql: the new task's values passed in the wrong order (title and user_id swapped)",
        _variant('(title, session["user_id"]),', '(session["user_id"], title),'),
    ),
    Bug(
        "tasks",
        "query parameter: the done filter compared with the numbers 0 and 1, not text",
        _variant('if done in ("0", "1"):', "if done in (0, 1):"),
        choice={"hidden": True},
    ),
    Bug(
        "tasks",
        "status code: a wrong password answers 403 instead of 401",
        _variant(
            'return jsonify({"error": "pogresni podaci"}), 401',
            'return jsonify({"error": "pogresni podaci"}), 403',
        ),
    ),
    Bug(
        "tasks",
        "route: the done route's path says task instead of tasks (404)",
        _variant(
            '@app.post("/tasks/<int:task_id>/done")',
            '@app.post("/task/<int:task_id>/done")',
        ),
    ),
    Bug(
        "tasks",
        "sql: the task list selects a column name that does not exist (OperationalError)",
        _variant(
            '"SELECT id, title, done FROM tasks WHERE user_id = ?"',
            '"SELECT id, name, done FROM tasks WHERE user_id = ?"',
        ),
        choice={"test": "samo zavrseni"},
    ),
    Bug(
        "tasks",
        "name: jsonify misspelled in the done route (NameError)",
        _variant(
            'return jsonify({"id": task_id, "done": True})',
            'return jsonfiy({"id": task_id, "done": True})',
        ),
    ),
    Bug(
        "tasks",
        "session: the task list's login check is inverted (401 when logged in, KeyError without)",
        _variant(
            '    if "user_id" not in session:\n'
            '        return jsonify({"error": "niste prijavljeni"}), 401\n'
            '    done = request.args.get("done")\n',
            '    if "user_id" in session:\n'
            '        return jsonify({"error": "niste prijavljeni"}), 401\n'
            '    done = request.args.get("done")\n',
        ),
        choice={"test": "zadaci bez prijave"},
    ),
    Bug(
        "tasks",
        "validation: an empty title is accepted (checked with is None)",
        _variant("if not title.strip():", "if title is None:"),
    ),
    Bug(
        "tasks",
        "json: done returned as the number from the database, not true or false",
        _variant('"done": bool(is_done)', '"done": is_done'),
        choice={"hidden": True},
    ),
    Bug(
        "tasks",
        "sql: the done count read with fetchall, so it is a list in the JSON",
        _variant(
            '"SELECT COUNT(*) FROM tasks WHERE done = 1").fetchone()',
            '"SELECT COUNT(*) FROM tasks WHERE done = 1").fetchall()',
        ),
    ),
    Bug(
        "tasks",
        "validation: the signup checks the length of the username, not the password",
        _variant("len(password) < 6", "len(username) < 6"),
    ),
    Bug(
        "tasks",
        "sql: the signup's parameter is not a tuple (ProgrammingError, wrong number of bindings)",
        _variant(
            '"SELECT id FROM users WHERE username = ?", (username,)',
            '"SELECT id FROM users WHERE username = ?", (username)',
        ),
    ),
]


def main() -> None:
    write_cases(
        OUT,
        LANGUAGE,
        ASSIGNMENTS,
        BUGS,
        mask_comments=lambda text: text,
        first_number=FIRST_NUMBER,
    )


if __name__ == "__main__":
    main()
