# The image of the `flask` language profile (config.toml, FR-73, D62): the python
# image's base plus a pinned Flask, the runner and the Flask harness. Built by
# `make sandbox-image` from the repository root, because both scripts live in src/.
ARG PYTHON_VERSION=3.12.15
FROM python:${PYTHON_VERSION}-slim

# Flask and its dependencies at exact versions with their sha256 sums
# (sandbox/flask-requirements.txt, made with `uv pip compile --generate-hashes`), so a
# rebuild next month installs the same code. Installed as root: the sandbox user can
# import them but not change them, and the filesystem is read-only at run time anyway.
COPY sandbox/flask-requirements.txt /tmp/flask-requirements.txt
RUN pip install --no-cache-dir --no-deps --require-hashes \
        --requirement /tmp/flask-requirements.txt \
    && rm /tmp/flask-requirements.txt

# A fixed uid, as in every sandbox image: the --user flag of `docker run` names it.
RUN useradd --uid 10001 sandbox --no-create-home --shell /usr/sbin/nologin
WORKDIR /sandbox
USER sandbox
# Owned by root; the worker checks both against its own copies (D53).
COPY src/hintrun/runner.py /sandbox/runner.py
COPY src/hintrun/flask_harness.py /sandbox/flask_harness.py
ENTRYPOINT ["python3"]
