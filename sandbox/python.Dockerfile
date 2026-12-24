# The image of the `python` language profile (config.toml). Built by
# `make sandbox-image` from the repository root, because the runner lives in src/.
# The Python version students run on (NFR-11). Pinned to a patch release so a rebuild
# next month does not silently change the interpreter; change it on purpose, with
# `docker build --build-arg PYTHON_VERSION=3.x.y`. Currently 3.12, not the 3.7 of the
# school computers (NFR-12, D13).
ARG PYTHON_VERSION=3.12.15
FROM python:${PYTHON_VERSION}-slim
# A fixed uid, so the --user flag of `docker run` can name it and does not depend on
# what the base image happens to hand out.
RUN useradd --uid 10001 sandbox --no-create-home --shell /usr/sbin/nologin
WORKDIR /sandbox
USER sandbox
# Owned by root and the filesystem is mounted read-only at run time: the program under
# test can read the runner but not change it. No --chown on purpose.
COPY src/hintrun/runner.py /sandbox/runner.py
# The entrypoint is only the interpreter, so one image serves both ways of use:
#   docker run ... image /sandbox/runner.py   JSON request on stdin, JSON lines on stdout
#   docker run ... image /sandbox/student.py  the older one-script-per-container way
# Every language's image needs a Python like this one for the runner (D55).
ENTRYPOINT ["python3"]
