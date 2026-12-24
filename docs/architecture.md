# Architecture

The core rule: **the web app never runs student code.** Running untrusted code is slow and dangerous, so a separate worker does it, inside a container that is thrown away.

## One submission, start to finish

1. The Flask app stores the code as a `queued` row and answers at once.
2. `pg_notify` wakes the worker. A job thread claims the row and marks it `running`.
3. The worker sends the code and the test inputs to a fresh container. Expected outputs never enter it, so a program cannot read or forge them.
4. The runner in the container reports raw facts per test: output, exit code, time and peak memory. The worker judges them on the host.
5. Results and the status `done` are stored in one transaction. The student sees them now; the LLM has not been involved.
6. If a test failed, the student may ask for a hint. A hint thread claims that request separately.
7. The model's answer is validated, passes or fails the leak check, and is stored either way. Only one that passes is shown.

## Components

| Part | Where | Job |
|---|---|---|
| Web app | `app.py`, `*_routes.py`, `templates/` | Server-rendered pages for students, teachers and the admin; htmx for live updates |
| Queries | `db*.py`, `teacher_db.py`, `admin_db.py` | Plain parameterized SQL through psycopg |
| Worker | `worker.py`, `wakeup.py` | Claims jobs, runs the sandbox, asks for hints |
| Sandbox | `sandbox.py` (host), `runner.py` (container) | Starts, limits and cleans up containers; runs each test |
| Hints | `hint_pipeline.py`, `prompt_builder.py`, `leak_check.py` | Prompt, validation, leak check |
| LLM | `llm.py`, `openai_provider.py` | One interface; the only file that imports a provider SDK is the adapter |
| Drafting agent | `drafts/` | LangGraph agent, its tools, budget and step log |
| Form assistance | `assignment_ai/` | Smaller AI actions, each a proposal the teacher accepts or ignores |

All limits, models, prices and thresholds are in `config.toml`, and any of them can be overridden by an environment variable.

## The queue

A claim is a fixed-length lease, taken with `FOR UPDATE SKIP LOCKED`:

- A row is claimable when it is `queued`, or `running` with an expired lease (its worker died).
- `attempts` is counted at claim time, because a crashed worker cannot record anything afterwards. After three attempts the submission fails with a reason, so one poisonous submission cannot block the queue.
- A result is written only if the row still has the `attempts` value the worker claimed. A worker that overran its lease cannot overwrite a newer run.

Job threads and hint threads are separate, so a provider outage cannot use up the threads that run tests. Drafts and reference checks are claimed only when no submission is waiting.

## The sandbox

Each container has no network, a read-only root filesystem, a small non-executable `/tmp`, a non-root user, no capabilities, and limits on memory, CPU, processes, output and wall-clock time. Compiled languages get one extra small directory that allows execution.

Each job thread keeps the next container already started, so a student does not wait for Docker. A container is still used once.

The image carries a hash of the runner it was built from. The worker refuses to start when that differs from its own copy, instead of failing every job. See [runner-design.md](runner-design.md).

## Hints

- The prompt contains the assignment, the student's code and the failing tests. It never contains a name or a username.
- Hidden tests appear under an alias, without their input or expected output.
- The leak check rejects code blocks, code-like lines (with rules per language) and lines close to the reference solution.
- A rejected hint is not retried. Retrying until something passes would turn the check into a filter the model can reroll.
- Every hint is stored with its prompt version, model, latency, tokens, cost and leak result.
- A monthly cost cap switches hints off; tests keep running.

## The drafting agent

A bounded LangGraph graph over a typed state:

1. **draft**: the model writes the text, a reference solution and test cases.
2. **verify_solution**: the reference runs in the sandbox. Expected outputs of hidden tests are what the reference prints. Expected outputs of visible tests come from the model, as an independent check of the reference.
3. **revise**: on failure the model sees what went wrong. A round limit ends the loop.
4. **verify_cases**: the model writes deliberately wrong solutions. One that passes every test is run on an input chosen to expose it. If the output differs from the reference, that input becomes a new hidden test. If not, the teacher is told that a mistake may slip through.

Calls and cost are capped per draft and per month. When the budget runs out, the best draft so far is returned with a note. After the agent finishes, the job runs its own final check. Nothing is published until a teacher opens the draft, edits it and saves it.

## Privacy

- A student is an internal ID, a school username, a name and a password hash. Emails, phone numbers and IP addresses are not stored.
- Logs are structured events. A field that is not on the allowlist is dropped, and tracebacks are reduced to the exception type, because a message can quote row data.
- Student code does go to the LLM provider when a student asks for a hint. Names and usernames do not.

## Deployment

One server. Docker Compose runs PostgreSQL, migrations, the app and Nginx. The worker is a systemd service on the host, so no container needs the Docker socket. Nginx limits login attempts per address, generously enough for a whole class behind one school address. Backups and health checks are systemd timers. See [deployment.md](deployment.md).
