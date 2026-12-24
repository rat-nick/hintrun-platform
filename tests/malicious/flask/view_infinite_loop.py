from flask import Flask

app = Flask(__name__)


@app.get("/")
def index() -> str:
    while True:
        pass


@app.get("/ok")
def ok() -> str:
    return "ok"
