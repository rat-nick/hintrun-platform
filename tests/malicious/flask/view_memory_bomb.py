from flask import Flask

app = Flask(__name__)


@app.get("/")
def index() -> str:
    buffer = []
    while True:
        buffer.append(" " * 10**7)  # 10 MB more each time


@app.get("/ok")
def ok() -> str:
    return "ok"
