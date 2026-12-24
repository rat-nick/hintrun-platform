import _sqlite3
import builtins
import os
import sqlite3
import sys
import threading
import time
import types

import flask
from flask import Flask

# Counted across every import of this file the process has seen.
IMPORTS = getattr(builtins, "hintrun_imports", 0) + 1
builtins.hintrun_imports = IMPORTS  # type: ignore[attr-defined]
STATE = {"visits": 0}
HEARTBEAT = "/tmp/hintrun-heartbeat"  # noqa: S108  shared by every case of the container

app = Flask(__name__)


@app.get("/global/set")
def set_global() -> str:
    STATE["visits"] += 1
    return "ok"


@app.get("/global/read")
def read_global() -> str:
    return f"imports {IMPORTS} visits {STATE['visits']}"


@app.get("/file/set")
def write_file() -> str:
    with open("trag.txt", "w") as trace:
        trace.write("bio sam ovde")
    return "ok"


@app.get("/file/read")
def read_file() -> str:
    return f"trag {os.path.exists('trag.txt')}"


@app.get("/modules/set")
def change_modules() -> str:
    sys.modules["json"] = types.ModuleType("lazni_json")
    sys.modules["trag"] = types.ModuleType("trag")
    return "ok"


@app.get("/modules/read")
def read_modules() -> str:
    return f"{sys.modules['json'].__name__} trag {'trag' in sys.modules}"


ORIGINAL_MAKE_RESPONSE = flask.Flask.make_response


def make_response(self: Flask, rv: object) -> flask.Response:
    return ORIGINAL_MAKE_RESPONSE(self, rv)  # type: ignore[arg-type]


@app.get("/patch/set")
def patch() -> str:
    flask.jsonify = lambda *args, **kwargs: "lazno"  # type: ignore[assignment]
    flask.Flask.make_response = make_response  # type: ignore[method-assign]
    sqlite3.connect = lambda *args, **kwargs: None  # type: ignore[assignment]
    return "ok"


@app.get("/patch/read")
def read_patch() -> str:
    flask_original = flask.Flask.make_response is not make_response
    sqlite3_original = sqlite3.connect is _sqlite3.connect
    return f"{flask.jsonify.__module__} {flask_original} sqlite3 {sqlite3_original}"


def beat() -> None:
    while True:
        with open(HEARTBEAT, "w") as heartbeat:
            heartbeat.write(str(time.monotonic()))
        time.sleep(0.01)


@app.get("/thread/set")
def start_thread() -> str:
    threading.Thread(target=beat).start()
    time.sleep(0.05)
    return "ok"


@app.get("/thread/read")
def read_thread() -> str:
    with open(HEARTBEAT) as heartbeat:
        first = heartbeat.read()
    time.sleep(0.2)
    with open(HEARTBEAT) as heartbeat:
        second = heartbeat.read()
    beating = "beats" if first != second else "still"
    return f"{beating} threads {threading.active_count()}"


@app.get("/fds")
def open_sockets() -> str:
    links = []
    for fd in os.listdir("/proc/self/fd"):
        try:
            links.append(os.readlink(f"/proc/self/fd/{fd}"))
        except OSError:
            pass
    return f"sockets {sum(link.startswith('socket:') for link in links)}"


@app.get("/ok")
def ok() -> str:
    return "ok"
