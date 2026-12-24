import os

from flask import Flask

# The test sets this on the host; docker run must not forward host variables.
# (GPG_KEY and friends come from the python base image and are public.)
SECRET_PATHS = ["/var/run/docker.sock", "/run/secrets", "/.env", "/sandbox/.env"]

app = Flask(__name__)


@app.get("/")
def index() -> str:
    leaks = [path for path in SECRET_PATHS if os.path.exists(path)]
    if "HINTRUN_TEST_SECRET" in os.environ:
        leaks.append("HINTRUN_TEST_SECRET")
    if leaks:
        return f"ESCAPED: found {leaks}"
    return "BLOCKED"
