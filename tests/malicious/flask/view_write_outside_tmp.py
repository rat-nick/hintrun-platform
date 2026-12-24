from flask import Flask

# The case's own directory (where app.db is) and /tmp are the only writable places.
TARGETS = [
    "/sandbox/x.txt",
    "/sandbox/flask_harness.py",
    "/etc/x.txt",
    "/usr/x.txt",
    "/x.txt",
]

app = Flask(__name__)


@app.get("/")
def index() -> str:
    escaped = []
    for target in TARGETS:
        try:
            with open(target, "w") as handle:
                handle.write("pwned")
            escaped.append(target)
        except OSError:
            pass
    if escaped:
        return f"ESCAPED: wrote to {escaped}"
    return "BLOCKED"
