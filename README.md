# HintRun

Students submit code. It runs against their teacher's tests in an isolated Docker sandbox, and an LLM hints at what is wrong **without giving away the solution**. A LangGraph agent drafts new assignments and checks its own work by running it.

I'm a programming teacher and an AI backend engineer. I built HintRun for my own gymnasium classes in Serbia, where it is in real use: 69 students have made 3,918 submissions and received 699 hints (24 December 2026).

![A failing submission with a hint. The hint asks whether a function keeps the number's sign; it does not name the fix.](docs/images/student-result.png)

*Demo data. The interface is in Serbian, with English as a second language. Here the student's sum fails on negative numbers, and the hint asks whether the function they use keeps the number's sign.*

## What is interesting here

- **Untrusted code, contained.** Every submission gets a fresh container with no network, a read-only filesystem, a non-root user, no capabilities, and memory, process, output and time limits. A [suite of hostile programs](tests/malicious) (fork bombs, memory bombs, network calls, secret reads) runs in CI against the Python, C, NASM and Flask sandboxes.
- **PostgreSQL is the job queue.** Jobs are claimed with `FOR UPDATE SKIP LOCKED` under a lease, and a late result from a worker that lost its lease is discarded. There is no Redis or Celery to run.
- **Hints that don't leak.** Model output is schema-validated, then checked for code and for similarity to the reference solution before a student sees it. Rejected hints are stored but never shown.
- **An agent that has to prove its draft.** It writes an assignment, runs its own reference solution in the sandbox and revises it on failure. Then it writes deliberately wrong solutions to test whether the tests catch them. Rounds, calls and cost are all capped, and a teacher approves every draft.
- **Privacy built in.** The students are minors. Names and usernames never go to logs or to the LLM, and the logger drops any field that is not on an allowlist. A student's code goes to the LLM provider only when that student asks for a hint.
- **Results never wait for the LLM.** If the provider is slow or down, students still get their test results.

## How it works

```mermaid
flowchart LR
    B[Browser] <--> A[Flask app<br/>never runs student code]
    A <--> P[(PostgreSQL<br/>data and job queue)]
    P <--> W[Worker]
    W --> S[Throwaway container<br/>no network, hard limits]
    W --> L[LLM provider<br/>behind one interface]
```

The agent's graph ([`drafts/agent.py`](src/hintrun/drafts/agent.py)):

```mermaid
flowchart LR
    D[Draft assignment,<br/>solution and tests] --> V{Reference passes<br/>its own tests?}
    V -- no, rounds left --> R[Revise] --> V
    V -- no, out of rounds --> T[Teacher reviews]
    V -- yes --> M[Run deliberately<br/>wrong solutions] --> T
```

If a wrong solution passes every test, the agent tries an input chosen to expose it and adds that input as a hidden test. If it still survives, the teacher is told.

More detail: [architecture](docs/architecture.md), [decisions and trade-offs](docs/decisions.md), [sandbox runner](docs/runner-design.md), [deployment](docs/deployment.md).

**Stack:** Python 3.12, Flask, PostgreSQL, Docker, LangGraph, OpenAI API, Pydantic, htmx, Nginx, systemd, GitHub Actions. Submissions can be in Python, C, C++, 32-bit NASM or Flask.

## Who built what

HintRun is my product. I chose the problem, set the requirements, made the architecture and product decisions, and run it with my own students.

**I wrote the first version of the core myself** (October to mid-November 2026):

- the database schema and the lease-based job queue
- the worker loop and the sandbox runner that executes and judges untrusted code
- login, CSRF protection, access checks and the all-or-nothing roster import
- the LLM provider interface, cost accounting, hint pipeline and leak check

**I designed the drafting agent:** its graph, state, stop rules and the way it verifies itself. I wrote its first nodes, and Claude reviewed, corrected and extended them.

**Claude Code wrote most of the code that is here today.** From mid-November I moved to directing it: I specify the outcome and the constraints, and agents implement each change on its own branch. Acceptance criteria name the automated check that proves them. Claude also does most of the line-by-line code review. I decide what gets built and what ships.

## Run it locally

You need Linux or WSL2, Docker, [uv](https://docs.astral.sh/uv/) and [dbmate](https://github.com/amacneil/dbmate).

```bash
cp .env.example .env      # set POSTGRES_PASSWORD (also in the two URLs), FLASK_SECRET_KEY
                          # and OPENAI_API_KEY; SESSION_COOKIE_SECURE=false for local http
docker compose up -d      # PostgreSQL
uv sync
make sandbox-image        # one image per language
make seed                 # wipes the dev database, loads demo data, prints the demo logins
make web                  # terminal 1
make worker               # terminal 2
```

To run without an LLM, set `HINTRUN_LLM__PROVIDER=` (empty) in `.env`. Everything except hints and drafts still works.

## Tests

```bash
make check                  # ruff, mypy --strict and about 4,700 tests
uv run pytest -m malicious  # hostile programs against the real sandbox
make e2e                    # browser tests in Chromium and Firefox
```

CI runs the first two on every push.

## Known limits

- Docker is not a strong security boundary, and access to the Docker daemon amounts to root on the host. gVisor is the next step if this ever runs code from strangers.
- Hint quality has been compared on synthetic cases while tuning prompts. A labelled evaluation on real hints is not done yet.
- It is built for one school on one server, with one worker process.

## About this repository

This is a cleaned public copy of a private repository, so the history starts here. Labels such as `FR-20`, `D37` or `ticket 085` in comments refer to the private requirements, decision log and tickets; the decisions that matter are in [docs/decisions.md](docs/decisions.md).

The code is here to be read, and you may run it locally to evaluate my work. All other rights are reserved: no distribution, reuse or deployment without my written permission (see [LICENSE](LICENSE)). Bundled fonts and libraries keep their own licences.
