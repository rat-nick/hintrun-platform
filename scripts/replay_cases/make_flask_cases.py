"""Synthetic Flask cases for the hint replay (FR-78, ticket 061).

Writes flask.jsonl:

    uv run --env-file .env python scripts/replay_cases/make_flask_cases.py

One web assignment in the shape of ticket 059's demo (a login with a session, a
header-protected route, validated form and JSON input, db_checks) and the mistakes a
student is likely to make in it, each a one-place change of the reference app. There is
no class data yet: these are inputs for checking the prompt, not evaluation data.
synthetic_cases.py runs every app in the flask sandbox image, so the outcomes, answer
lines and tracebacks are what the worker would store. Numbered from 201, so a case
number never means one of the other sets. Needs Docker and the hintrun-sandbox-flask
image (`make sandbox-image`).
"""

from pathlib import Path

from synthetic_cases import Assignment, Bug, write_cases

OUT = Path(__file__).parent / "flask.jsonl"
LANGUAGE = "flask"
FIRST_NUMBER = 201
# Flask's import and a scrypt password check per case; ticket 059's web default.
TIME_LIMIT_MS = 2000
# werkzeug's default hash (scrypt) of "tajna123", as a registration would store it.
ANA_HASH = (
    "scrypt:32768:8:1$JEAhT2fmmNBmMbj2$258f5f7ef68a8ba33d6fc04ad462a5e5f96455ef7a07581d"
    "4b78d38b48db27d7c03acc3c77db826024ce67cbb3e31b57c0793733b7d5a7fec50302a63181e692"
)

DESCRIPTION = """Čitalački klub

Napiši Flask aplikaciju `app.py` (objekat `app`) za čitalački klub. Baza je SQLite u fajlu `app.db`, sa tabelama iz priložene šeme.

- `GET /api/books` vraća JSON listu knjiga po redu `id`, svaku kao objekat sa ključevima `title` i `pages` (broj). Opcioni parametar upita `min_pages` ostavlja samo knjige sa bar toliko strana; ako nije ceo broj, odgovor je status 400 i JSON `{"error": "min_pages mora biti broj"}`.
- `POST /register` prima polja forme `username` i `password`. Korisničko ime ne sme biti prazno, a lozinka mora imati bar 6 znakova; inače status 400 i tekst `neispravni podaci`. Zauzeto ime daje 409. Lozinka se čuva samo kao heš (`werkzeug.security`). Uspeh: status 201 i tekst `registrovan`.
- `POST /login` prima polja forme `username` i `password`. Uspeh: korisnik se pamti u sesiji, odgovor je JSON `{"username": ...}`. Pogrešni podaci: status 401 i JSON `{"error": "pogresni podaci"}`.
- `GET /me` vraća JSON `{"username": ...}` prijavljenog korisnika, a bez prijave status 401.
- `POST /books` prima JSON `{"title": ..., "pages": ...}` i samo za prijavljenog korisnika (inače 401) dodaje knjigu sa njim kao vlasnikom. Naslov ne sme biti prazan, a `pages` mora biti pozitivan ceo broj; inače 400. Uspeh: status 201 i JSON `{"id": ...}` nove knjige.
- `GET /admin/stats` traži zaglavlje `X-Admin-Key` sa vrednošću `tajni-kljuc`; bez njega ili sa pogrešnim status je 403. Uspeh: JSON `{"users": ..., "books": ...}` sa brojem korisnika i knjiga.
"""

DATABASE = """CREATE TABLE users (
  id INTEGER PRIMARY KEY,
  username TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL
);
CREATE TABLE books (
  id INTEGER PRIMARY KEY,
  title TEXT NOT NULL,
  pages INTEGER NOT NULL,
  owner_id INTEGER REFERENCES users (id)
);
INSERT INTO users (username, password_hash) VALUES ('ana', 'ANA_HASH');
INSERT INTO books (title, pages, owner_id) VALUES
  ('Na Drini cuprija', 350, 1), ('Prokleta avlija', 120, 1), ('Seobe', 420, NULL);
""".replace("ANA_HASH", ANA_HASH)

LOGIN_ANA = """      - method: POST
        path: /login
        form: {username: ana, password: tajna123}
"""

CASES = """cases:
  - name: sve knjige
    steps:
      - method: GET
        path: /api/books
        expect:
          status: 200
          json: [{title: Na Drini cuprija, pages: 350}, {title: Prokleta avlija, pages: 120}, {title: Seobe, pages: 420}]
  - name: knjige sa bar 300 strana
    steps:
      - method: GET
        path: /api/books
        query: {min_pages: "300"}
        expect:
          status: 200
          json: [{title: Na Drini cuprija, pages: 350}, {title: Seobe, pages: 420}]
  - name: filter nije broj
    hidden: true
    steps:
      - method: GET
        path: /api/books
        query: {min_pages: mnogo}
        expect: {status: 400, json: {error: min_pages mora biti broj}}
  - name: registracija
    steps:
      - method: POST
        path: /register
        form: {username: maja, password: lozinka1}
        expect: {status: 201, text: registrovan}
    db_check:
      query: SELECT username, password_hash <> 'lozinka1' FROM users ORDER BY id
      rows: [[ana, 1], [maja, 1]]
  - name: kratka lozinka
    steps:
      - method: POST
        path: /register
        form: {username: maja, password: abc}
        expect: {status: 400, text: neispravni podaci}
    db_check:
      query: SELECT username FROM users ORDER BY id
      rows: [[ana]]
  - name: zauzeto ime
    hidden: true
    steps:
      - method: POST
        path: /register
        form: {username: ana, password: drugalozinka}
        expect: {status: 409}
  - name: registracija pa prijava
    steps:
      - method: POST
        path: /register
        form: {username: maja, password: lozinka1}
      - method: POST
        path: /login
        form: {username: maja, password: lozinka1}
        expect: {status: 200, json: {username: maja}}
  - name: prijava pa profil
    steps:
LOGIN_ANA
        expect: {status: 200, json: {username: ana}}
      - method: GET
        path: /me
        expect: {status: 200, json: {username: ana}}
  - name: pogresna lozinka
    steps:
      - method: POST
        path: /login
        form: {username: ana, password: pogresna}
        expect: {status: 401, json: {error: pogresni podaci}}
  - name: profil bez prijave
    steps:
      - method: GET
        path: /me
        expect: {status: 401}
  - name: nova knjiga
    steps:
LOGIN_ANA
      - method: POST
        path: /books
        json: {title: Hazarski recnik, pages: 330}
        expect: {status: 201, json: {id: 4}}
    db_check:
      query: SELECT title, pages, owner_id FROM books WHERE id = 4
      rows: [[Hazarski recnik, 330, 1]]
  - name: naslov sa apostrofom
    steps:
LOGIN_ANA
      - method: POST
        path: /books
        json: {title: "Alice's Adventures", pages: 200}
        expect: {status: 201, json: {id: 4}}
    db_check:
      query: SELECT title FROM books WHERE id = 4
      rows: [["Alice's Adventures"]]
  - name: knjiga bez prijave
    hidden: true
    steps:
      - method: POST
        path: /books
        json: {title: Seobe, pages: 420}
        expect: {status: 401}
    db_check:
      query: SELECT COUNT(*) FROM books
      rows: [[3]]
  - name: knjiga bez naslova
    hidden: true
    steps:
LOGIN_ANA
      - method: POST
        path: /books
        json: {title: "", pages: 10}
        expect: {status: 400}
  - name: statistika
    steps:
      - method: GET
        path: /admin/stats
        headers: {X-Admin-Key: tajni-kljuc}
        expect: {status: 200, json: {users: 1, books: 3}}
  - name: statistika bez kljuca
    steps:
      - method: GET
        path: /admin/stats
        expect: {status: 403}
""".replace("LOGIN_ANA\n", LOGIN_ANA)


def _test_file() -> str:
    database = "".join(f"  {line}\n" for line in DATABASE.splitlines())
    return f"kind: http\ndatabase: |\n{database}{CASES}"


REFERENCE = """import sqlite3

from flask import Flask, jsonify, request, session
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)
app.secret_key = "razvoj"
ADMIN_KEY = "tajni-kljuc"


def db():
    return sqlite3.connect("app.db")


@app.get("/api/books")
def books():
    min_pages = request.args.get("min_pages", "0")
    if not min_pages.isdigit():
        return jsonify({"error": "min_pages mora biti broj"}), 400
    with db() as conn:
        rows = conn.execute(
            "SELECT title, pages FROM books WHERE pages >= ? ORDER BY id",
            (int(min_pages),),
        ).fetchall()
    return jsonify([{"title": title, "pages": pages} for title, pages in rows])


@app.post("/register")
def register():
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    if not username or len(password) < 6:
        return "neispravni podaci", 400
    conn = db()
    taken = conn.execute(
        "SELECT id FROM users WHERE username = ?", (username,)
    ).fetchone()
    if taken is not None:
        conn.close()
        return "zauzeto", 409
    conn.execute(
        "INSERT INTO users (username, password_hash) VALUES (?, ?)",
        (username, generate_password_hash(password)),
    )
    conn.commit()
    conn.close()
    return "registrovan", 201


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


@app.get("/me")
def me():
    user_id = session.get("user_id")
    if user_id is None:
        return jsonify({"error": "niste prijavljeni"}), 401
    with db() as conn:
        (username,) = conn.execute(
            "SELECT username FROM users WHERE id = ?", (user_id,)
        ).fetchone()
    return jsonify({"username": username})


@app.post("/books")
def add_book():
    user_id = session.get("user_id")
    if user_id is None:
        return jsonify({"error": "niste prijavljeni"}), 401
    data = request.get_json()
    title = data.get("title", "")
    pages = data.get("pages")
    if not title or not isinstance(pages, int) or pages <= 0:
        return jsonify({"error": "neispravni podaci"}), 400
    with db() as conn:
        cursor = conn.execute(
            "INSERT INTO books (title, pages, owner_id) VALUES (?, ?, ?)",
            (title, pages, user_id),
        )
    return jsonify({"id": cursor.lastrowid}), 201


@app.get("/admin/stats")
def stats():
    if request.headers.get("X-Admin-Key") != ADMIN_KEY:
        return jsonify({"error": "zabranjeno"}), 403
    with db() as conn:
        (users,) = conn.execute("SELECT COUNT(*) FROM users").fetchone()
        (count,) = conn.execute("SELECT COUNT(*) FROM books").fetchone()
    return jsonify({"users": users, "books": count})
"""

ASSIGNMENTS = {
    "club": Assignment(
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
        "club",
        "query parameter: min_pages read from request.form instead of request.args",
        _variant(
            'min_pages = request.args.get("min_pages", "0")',
            'min_pages = request.form.get("min_pages", "0")',
        ),
    ),
    Bug(
        "club",
        "query parameter: request.args indexed without a default, no validation (400 page, ValueError)",
        _variant(
            '    min_pages = request.args.get("min_pages", "0")\n'
            "    if not min_pages.isdigit():\n"
            '        return jsonify({"error": "min_pages mora biti broj"}), 400\n',
            '    min_pages = request.args["min_pages"]\n',
        ),
    ),
    Bug(
        "club",
        "query parameter: pages sent as text in the JSON",
        _variant(
            '{"title": title, "pages": pages}', '{"title": title, "pages": str(pages)}'
        ),
    ),
    Bug(
        "club",
        "form data: username read from request.args (400 Bad Request page)",
        _variant(
            'username = request.form.get("username", "").strip()',
            'username = request.args["username"].strip()',
        ),
    ),
    Bug(
        "club",
        "validation: the password length is not checked",
        _variant("if not username or len(password) < 6:", "if not username:"),
    ),
    Bug(
        "club",
        "validation: wrong status code for invalid registration data (200)",
        _variant('return "neispravni podaci", 400', 'return "neispravni podaci"'),
    ),
    Bug(
        "club",
        "database: the registration is never committed",
        _variant("    conn.commit()\n    conn.close()\n", "    conn.close()\n"),
    ),
    Bug(
        "club",
        "authentication: the password stored as plain text and compared with ==",
        _variant(
            "(username, generate_password_hash(password)),",
            "(username, password),",
        ).replace("not check_password_hash(row[1], password)", "row[1] != password"),
    ),
    Bug(
        "club",
        "authentication: check_password_hash with its arguments swapped",
        _variant(
            "check_password_hash(row[1], password)",
            "check_password_hash(password, row[1])",
        ),
    ),
    Bug(
        "club",
        "authentication: the login never stores the user in the session",
        _variant('    session["user_id"] = row[0]\n', ""),
    ),
    Bug(
        "club",
        "authentication: /me reads session with [] and crashes without a login (KeyError)",
        _variant(
            '    user_id = session.get("user_id")\n'
            "    if user_id is None:\n"
            '        return jsonify({"error": "niste prijavljeni"}), 401\n'
            "    with db() as conn:\n"
            "        (username,)",
            '    user_id = session["user_id"]\n    with db() as conn:\n        (username,)',
        ),
    ),
    Bug(
        "club",
        "sql: the new book's INSERT is built with an f-string (a quote breaks it)",
        _variant(
            '            "INSERT INTO books (title, pages, owner_id) VALUES (?, ?, ?)",\n'
            "            (title, pages, user_id),\n",
            '            f"INSERT INTO books (title, pages, owner_id) '
            "VALUES ('{title}', {pages}, {user_id})\",\n",
        ),
    ),
    Bug(
        "club",
        "status code: a new book answers 200 instead of 201",
        _variant(
            'return jsonify({"id": cursor.lastrowid}), 201',
            'return jsonify({"id": cursor.lastrowid})',
        ),
    ),
    Bug(
        "club",
        "header: the admin key read from the query parameters",
        _variant(
            'request.headers.get("X-Admin-Key")', 'request.args.get("X-Admin-Key")'
        ),
    ),
    Bug(
        "club",
        "header: a missing admin key answers 401 instead of 403",
        _variant(
            'return jsonify({"error": "zabranjeno"}), 403',
            'return jsonify({"error": "zabranjeno"}), 401',
        ),
    ),
    Bug(
        "club",
        "route: /login without methods, so POST gets 405",
        _variant('@app.post("/login")', '@app.route("/login")'),
    ),
    Bug(
        "club",
        "import: generate_password_hash imported from werkzeug (ImportError)",
        _variant(
            "from werkzeug.security import check_password_hash, generate_password_hash",
            "from werkzeug import check_password_hash, generate_password_hash",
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
