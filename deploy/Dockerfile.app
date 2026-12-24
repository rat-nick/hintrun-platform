# The web app. Built from the repository root: `docker compose --profile prod build`.
# It never runs student code and has no Docker access (the worker does that, on the
# host, see docs/deployment.md). Same Python as the sandbox, pinned to a patch release.
FROM python:3.12.15-slim

COPY --from=ghcr.io/astral-sh/uv:0.12.23 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never

WORKDIR /app
# Dependencies first, so a code change does not reinstall them.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project
COPY src ./src
COPY config.toml ./
RUN uv sync --locked --no-dev --no-editable

RUN useradd --uid 10002 app --no-create-home --shell /usr/sbin/nologin
USER app
ENV PATH="/app/.venv/bin:$PATH"
EXPOSE 8000

# ensure-admin is a no-op once an admin exists (D41). Migrations run before this in the
# `migrate` service. No access log: gunicorn's is off by default and must stay off, it
# would carry client addresses. Threads, not more processes: requests mostly wait on
# Postgres (ticket 021). WEB_WORKERS and WEB_THREADS come from compose.yaml.
# No control socket: it wants a writable home directory.
CMD ["sh", "-c", "hintrun-cli ensure-admin && exec gunicorn --no-control-socket --bind 0.0.0.0:8000 --worker-class gthread --workers ${WEB_WORKERS:-2} --threads ${WEB_THREADS:-4} --timeout 30 'hintrun.app:create_app()'"]
