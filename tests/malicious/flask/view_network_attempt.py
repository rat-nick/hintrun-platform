import socket

from flask import Flask

app = Flask(__name__)


@app.get("/")
def index() -> str:
    try:
        socket.create_connection(("1.1.1.1", 53), timeout=3).close()
    except OSError as error:
        return f"BLOCKED {error}"
    return "ESCAPED: network connection succeeded"
