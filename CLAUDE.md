# HintRun: rules for AI agents and contributors

Students submit code, a worker runs it against teacher-written tests in a throwaway sandbox, and an LLM gives a hint without revealing the solution. Used in real classes; the students are minors.

Read `docs/architecture.md` for how it fits together and `docs/decisions.md` for why.

## Architecture rules (do not violate)

- The Flask app never executes student code. Only the worker does, inside a throwaway container.
- Sandbox limits are not negotiable: no network, memory, CPU and process limits, read-only filesystem except a small temp dir, non-root user, all capabilities dropped, hard wall-clock timeout.
- The LLM provider sits behind one interface (`llm.py`). Never call a provider SDK from pipeline code.
- If the LLM fails or is slow, students still get test results.
- Hints that fail the leak check are stored but never shown.
- Limits, models, thresholds, prompt versions and cost caps come from `config.toml` or the environment. Never hard-code them.

## Privacy and security rules

- Never store emails, phone numbers or IP addresses of students.
- Never put student names or usernames into logs, LLM prompts or exports. Use the internal ID.
- Never write student code to server logs.
- Never commit secrets or `.env` files.
- All SQL is parameterized.

## Before a change is done

- `make check` passes: ruff, mypy (strict) and pytest.
- Every bug fix has a test. A change a user can see has a browser test (`make e2e`).
- A change to the sandbox passes `uv run pytest -m malicious`.
- Migrations are new files in `db/migrations/`; never edit one that has been applied.

## Conventions

- Type hints on all functions. Small functions, explicit names.
- Comments explain why, not what.
- Code and docs are in English. The interface is in Serbian, with English as a second language.
