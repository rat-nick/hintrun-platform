import sqlite3

from flask import Flask, jsonify, redirect, request, session

app = Flask(__name__)
app.secret_key = "samo-za-vezbu"  # noqa: S105 - an exercise, not a secret
API_KEY = "tajni-kljuc"


def db():
    return sqlite3.connect("app.db")


@app.post("/login")
def login():
    with db() as conn:
        row = conn.execute(
            "SELECT password FROM users WHERE username = ?",
            (request.form["username"],),
        ).fetchone()
    if row is None or row[0] != request.form["password"]:
        return jsonify(error="pogresna lozinka"), 401
    session["user"] = request.form["username"]
    return redirect("/me")


@app.get("/me")
def me():
    if "user" not in session:
        return jsonify(error="nisi prijavljen"), 401
    return jsonify(username=session["user"], admin=False)


@app.get("/api/items")
def items():
    if request.headers.get("X-Api-Key") != API_KEY:
        return jsonify(error="nedostaje kljuc"), 401
    limit = int(request.args.get("limit", "10"))
    with db() as conn:
        rows = conn.execute(
            "SELECT name, price FROM items ORDER BY id LIMIT ?", (limit,)
        ).fetchall()
    return jsonify([{"name": name, "price": price} for name, price in rows])


@app.post("/register")
def register():
    username = request.form.get("username", "")
    password = request.form.get("password", "")
    if not username or len(password) < 6:
        return jsonify(error="lozinka mora imati bar 6 znakova"), 400
    with db() as conn:
        conn.execute(
            "INSERT INTO users (username, password) VALUES (?, ?)",
            (username, password),
        )
    return "registrovan", 201
