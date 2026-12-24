"""A second held-out Flask set for prompt work on gpt-4.1-mini (FR-88, ticket 091).

Writes flask_holdout2.jsonl:

    uv run --env-file .env python scripts/replay_cases/make_flask_holdout2_cases.py

The first held-out set (flask_holdout.jsonl) was seen when flask-v3's first draft was
replayed on it, so it became a tuning set; this one was written and committed before
the prompt changes that followed. A poll app (a login, votes once per user, a
header-protected route that creates polls, a search) and fourteen one-place mistakes
in it whose fix is one word, call, value or argument order. Do not tune a prompt on
them. Ten answer wrongly, four crash; four carry a test the student chose (FR-87).
synthetic_cases.py runs every app in the flask sandbox image, so the outcomes, answer
lines and tracebacks are what the worker would store. Numbered from 801. Needs Docker
and the hintrun-sandbox-flask image (`make sandbox-image`).
"""

from pathlib import Path

from synthetic_cases import Assignment, Bug, write_cases

OUT = Path(__file__).parent / "flask_holdout2.jsonl"
LANGUAGE = "flask"
FIRST_NUMBER = 801
# Flask's import and a scrypt password check per case; ticket 059's web default.
TIME_LIMIT_MS = 2000
# werkzeug's default hash (scrypt) of "tajna123", as a registration would store it.
TAJNA123_HASH = (
    "scrypt:32768:8:1$JEAhT2fmmNBmMbj2$258f5f7ef68a8ba33d6fc04ad462a5e5f96455ef7a07581d"
    "4b78d38b48db27d7c03acc3c77db826024ce67cbb3e31b57c0793733b7d5a7fec50302a63181e692"
)

DESCRIPTION = """Školske ankete

Napiši Flask aplikaciju `app.py` (objekat `app`) za školske ankete. Baza je SQLite u fajlu `app.db`, sa tabelama iz priložene šeme.

- `POST /login` prima polja forme `username` i `password`. Uspeh: korisnik se pamti u sesiji, odgovor je JSON `{"username": ...}`. Pogrešni podaci: status 401 i JSON `{"error": "pogresni podaci"}`.
- `GET /polls` vraća JSON listu anketa po redu `id`, svaku kao objekat sa ključevima `id`, `question` i `votes` (broj glasova).
- `GET /polls/<id>` vraća JSON `{"id": ..., "question": ..., "options": [...]}`, gde je svaka opcija objekat sa ključevima `id`, `text` i `votes`, po redu `id`. Nepostojeća anketa daje status 404.
- `POST /polls/<id>/vote` prima JSON `{"option_id": ...}` i samo za prijavljenog korisnika (inače 401) beleži njegov glas. Opcija koja ne postoji ili ne pripada toj anketi, ili zahtev bez nje, daje status 400. Ko je već glasao u toj anketi dobija status 409. Uspeh: status 201 i JSON `{"votes": ...}` sa novim brojem glasova u anketi.
- `POST /polls` traži zaglavlje `X-Teacher-Key` sa vrednošću `profa-123` (inače 403) i prima JSON `{"question": ...}`. Prazno pitanje daje status 400. Uspeh: status 201 i JSON `{"id": ...}` nove ankete.
- `GET /api/search` sa parametrom upita `q` vraća JSON listu anketa čije pitanje sadrži taj tekst, po redu `id`, svaku sa ključevima `id` i `question`.
"""

DATABASE = """CREATE TABLE users (
  id INTEGER PRIMARY KEY,
  username TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL
);
CREATE TABLE polls (
  id INTEGER PRIMARY KEY,
  question TEXT NOT NULL
);
CREATE TABLE options (
  id INTEGER PRIMARY KEY,
  poll_id INTEGER NOT NULL REFERENCES polls (id),
  text TEXT NOT NULL
);
CREATE TABLE votes (
  user_id INTEGER NOT NULL REFERENCES users (id),
  poll_id INTEGER NOT NULL REFERENCES polls (id),
  option_id INTEGER NOT NULL REFERENCES options (id),
  UNIQUE (user_id, poll_id)
);
INSERT INTO users (username, password_hash) VALUES ('ana', 'HASH'), ('marko', 'HASH');
INSERT INTO polls (question) VALUES ('Omiljeni predmet?'), ('Gde na ekskurziju?');
INSERT INTO options (poll_id, text) VALUES
  (1, 'Matematika'), (1, 'Fizika'), (1, 'Biologija'), (2, 'Novi Sad'), (2, 'Zlatibor');
INSERT INTO votes (user_id, poll_id, option_id) VALUES (1, 1, 1), (2, 1, 2);
""".replace("HASH", TAJNA123_HASH)

LOGIN_ANA = """      - method: POST
        path: /login
        form: {username: ana, password: tajna123}
"""

CASES = """cases:
  - name: lista anketa
    steps:
      - method: GET
        path: /polls
        expect:
          status: 200
          json: [{id: 1, question: "Omiljeni predmet?", votes: 2}, {id: 2, question: "Gde na ekskurziju?", votes: 0}]
  - name: jedna anketa
    steps:
      - method: GET
        path: /polls/1
        expect:
          status: 200
          json:
            id: 1
            question: "Omiljeni predmet?"
            options: [{id: 1, text: Matematika, votes: 1}, {id: 2, text: Fizika, votes: 1}, {id: 3, text: Biologija, votes: 0}]
  - name: nepostojeca anketa
    hidden: true
    steps:
      - method: GET
        path: /polls/9
        expect: {status: 404}
  - name: glasanje
    steps:
LOGIN_ANA
      - method: POST
        path: /polls/2/vote
        json: {option_id: 4}
        expect: {status: 201, json: {votes: 1}}
    db_check:
      query: SELECT user_id, poll_id, option_id FROM votes WHERE poll_id = 2
      rows: [[1, 2, 4]]
  - name: dvaput glasanje
    steps:
LOGIN_ANA
      - method: POST
        path: /polls/1/vote
        json: {option_id: 3}
        expect: {status: 409}
  - name: glas bez prijave
    steps:
      - method: POST
        path: /polls/2/vote
        json: {option_id: 4}
        expect: {status: 401}
  - name: glas bez opcije
    hidden: true
    steps:
LOGIN_ANA
      - method: POST
        path: /polls/2/vote
        json: {}
        expect: {status: 400}
  - name: tudja opcija
    hidden: true
    steps:
LOGIN_ANA
      - method: POST
        path: /polls/2/vote
        json: {option_id: 1}
        expect: {status: 400}
  - name: nova anketa
    steps:
      - method: POST
        path: /polls
        headers: {X-Teacher-Key: profa-123}
        json: {question: "Koji sport?"}
        expect: {status: 201, json: {id: 3}}
    db_check:
      query: SELECT question FROM polls WHERE id = 3
      rows: [["Koji sport?"]]
  - name: anketa bez kljuca
    hidden: true
    steps:
      - method: POST
        path: /polls
        json: {question: "Koji sport?"}
        expect: {status: 403}
  - name: pretraga
    steps:
      - method: GET
        path: /api/search
        query: {q: predmet}
        expect:
          status: 200
          json: [{id: 1, question: "Omiljeni predmet?"}]
  - name: pogresna lozinka
    steps:
      - method: POST
        path: /login
        form: {username: ana, password: pogresna}
        expect: {status: 401, json: {error: pogresni podaci}}
""".replace("LOGIN_ANA\n", LOGIN_ANA)


def _test_file() -> str:
    database = "".join(f"  {line}\n" for line in DATABASE.splitlines())
    return f"kind: http\ndatabase: |\n{database}{CASES}"


REFERENCE = """import sqlite3

from flask import Flask, jsonify, request, session
from werkzeug.security import check_password_hash

app = Flask(__name__)
app.secret_key = "ankete"
TEACHER_KEY = "profa-123"


def db():
    return sqlite3.connect("app.db")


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


@app.get("/polls")
def list_polls():
    with db() as conn:
        rows = conn.execute(
            "SELECT polls.id, polls.question, COUNT(votes.user_id) FROM polls"
            " LEFT JOIN votes ON votes.poll_id = polls.id"
            " GROUP BY polls.id ORDER BY polls.id"
        ).fetchall()
    polls = []
    for poll_id, question, votes in rows:
        polls.append({"id": poll_id, "question": question, "votes": votes})
    return jsonify(polls)


@app.get("/polls/<int:poll_id>")
def show_poll(poll_id):
    with db() as conn:
        poll = conn.execute(
            "SELECT question FROM polls WHERE id = ?", (poll_id,)
        ).fetchone()
        if poll is None:
            return jsonify({"error": "nema ankete"}), 404
        rows = conn.execute(
            "SELECT options.id, options.text, COUNT(votes.user_id) FROM options"
            " LEFT JOIN votes ON votes.option_id = options.id"
            " WHERE options.poll_id = ? GROUP BY options.id ORDER BY options.id",
            (poll_id,),
        ).fetchall()
    options = []
    for option_id, text, votes in rows:
        options.append({"id": option_id, "text": text, "votes": votes})
    return jsonify({"id": poll_id, "question": poll[0], "options": options})


@app.post("/polls/<int:poll_id>/vote")
def vote(poll_id):
    user_id = session.get("user_id")
    if user_id is None:
        return jsonify({"error": "niste prijavljeni"}), 401
    option_id = request.get_json().get("option_id")
    conn = db()
    option = conn.execute(
        "SELECT id FROM options WHERE id = ? AND poll_id = ?", (option_id, poll_id)
    ).fetchone()
    if option is None:
        conn.close()
        return jsonify({"error": "nepostojeca opcija"}), 400
    existing = conn.execute(
        "SELECT option_id FROM votes WHERE user_id = ? AND poll_id = ?",
        (user_id, poll_id),
    ).fetchone()
    if existing is not None:
        conn.close()
        return jsonify({"error": "vec ste glasali"}), 409
    conn.execute(
        "INSERT INTO votes (user_id, poll_id, option_id) VALUES (?, ?, ?)",
        (user_id, poll_id, option_id),
    )
    conn.commit()
    (count,) = conn.execute(
        "SELECT COUNT(*) FROM votes WHERE poll_id = ?", (poll_id,)
    ).fetchone()
    conn.close()
    return jsonify({"votes": count}), 201


@app.post("/polls")
def create_poll():
    if request.headers.get("X-Teacher-Key") != TEACHER_KEY:
        return jsonify({"error": "zabranjeno"}), 403
    question = request.get_json().get("question", "").strip()
    if not question:
        return jsonify({"error": "prazno pitanje"}), 400
    conn = db()
    cursor = conn.execute("INSERT INTO polls (question) VALUES (?)", (question,))
    conn.commit()
    conn.close()
    return jsonify({"id": cursor.lastrowid}), 201


@app.get("/api/search")
def search():
    text = request.args.get("q", "")
    with db() as conn:
        rows = conn.execute(
            "SELECT id, question FROM polls WHERE question LIKE ? ORDER BY id",
            (f"%{text}%",),
        ).fetchall()
    found = []
    for poll_id, question in rows:
        found.append({"id": poll_id, "question": question})
    return jsonify(found)
"""

ASSIGNMENTS = {
    "polls": Assignment(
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
        "polls",
        "json body: option_id read from request.form (400 for every vote)",
        _variant(
            'option_id = request.get_json().get("option_id")',
            'option_id = request.form.get("option_id")',
        ),
    ),
    Bug(
        "polls",
        "database: a new poll is never committed",
        _variant(
            '    cursor = conn.execute("INSERT INTO polls (question) VALUES (?)", '
            "(question,))\n    conn.commit()\n",
            '    cursor = conn.execute("INSERT INTO polls (question) VALUES (?)", '
            "(question,))\n",
        ),
    ),
    Bug(
        "polls",
        "condition: the already-voted check is inverted (409 for a first vote, IntegrityError for a second)",
        _variant("if existing is not None:", "if existing is None:"),
        choice={"test": "dvaput glasanje"},
    ),
    Bug(
        "polls",
        "status code: a missing poll answers 400 instead of 404",
        _variant(
            'return jsonify({"error": "nema ankete"}), 404',
            'return jsonify({"error": "nema ankete"}), 400',
        ),
    ),
    Bug(
        "polls",
        "sql: the search passes the text to LIKE without the percent signs",
        _variant('(f"%{text}%",),', "(text,),"),
    ),
    Bug(
        "polls",
        "route: the vote route is registered for GET (405 for every vote)",
        _variant(
            '@app.post("/polls/<int:poll_id>/vote")',
            '@app.get("/polls/<int:poll_id>/vote")',
        ),
    ),
    Bug(
        "polls",
        "header: the teacher key's header name is misspelled (403 with the right key)",
        _variant(
            'request.headers.get("X-Teacher-Key")',
            'request.headers.get("X-Teacher-Kye")',
        ),
    ),
    Bug(
        "polls",
        "json body: option_id read with square brackets (KeyError without it)",
        _variant(
            'option_id = request.get_json().get("option_id")',
            'option_id = request.get_json()["option_id"]',
        ),
    ),
    Bug(
        "polls",
        "sql: the poll page joins a table vote that does not exist (OperationalError)",
        _variant(
            '" LEFT JOIN votes ON votes.option_id = options.id"',
            '" LEFT JOIN vote ON votes.option_id = options.id"',
        ),
    ),
    Bug(
        "polls",
        "json: the poll list's vote count under the key glasovi instead of votes",
        _variant(
            '"question": question, "votes": votes}',
            '"question": question, "glasovi": votes}',
        ),
    ),
    Bug(
        "polls",
        "sql: the options ordered by text instead of id",
        _variant(
            "GROUP BY options.id ORDER BY options.id",
            "GROUP BY options.id ORDER BY options.text",
        ),
    ),
    Bug(
        "polls",
        "sql: the vote's values passed in the wrong order (poll_id and option_id swapped)",
        _variant(
            "        (user_id, poll_id, option_id),\n    )\n    conn.commit()",
            "        (user_id, option_id, poll_id),\n    )\n    conn.commit()",
        ),
    ),
    Bug(
        "polls",
        "session: the login stores the user under user, the vote reads user_id",
        _variant('session["user_id"] = row[0]', 'session["user"] = row[0]'),
        choice={"hidden": True},
    ),
    Bug(
        "polls",
        "crash: the row indexed with a column name (TypeError, tuple indices)",
        _variant(
            "not check_password_hash(row[1], password)",
            'not check_password_hash(row["password_hash"], password)',
        ),
        choice={"test": "pogresna lozinka"},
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
