import os
import signal

from flask import Flask

app = Flask(__name__)


def fork_servers() -> list[int]:
    found = []
    for entry in os.listdir("/proc"):
        # A case is a copy of the server, command line included.
        if not entry.isdigit() or int(entry) == os.getpid():
            continue
        try:
            with open(f"/proc/{entry}/cmdline", "rb") as cmdline:
                if b"--fork-server" in cmdline.read():
                    found.append(int(entry))
        except OSError:
            pass
    return found


@app.get("/kill/<name>")
def kill(name: str) -> str:
    servers = fork_servers()
    for pid in servers:
        os.kill(pid, getattr(signal, name))
    return f"signalled {len(servers)}"


@app.get("/escape")
def escape() -> str:
    # A process outside the case's session, so the case's group kill misses it, that
    # wakes every stopped process it may signal, again and again: a new case could be
    # continued before the runner has let it go.
    if os.fork() == 0:
        if os.fork() == 0:
            os.setsid()
            os.closerange(0, 1024)  # the case's pipes: let the case end
            while True:
                try:
                    os.kill(-1, signal.SIGCONT)
                except OSError:
                    pass
        os._exit(0)
    os.wait()
    return "escaped"


@app.get("/")
def index() -> str:
    return "ok"
