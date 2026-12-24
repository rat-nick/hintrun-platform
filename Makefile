.PHONY: check demo-video e2e fix format promo-video sandbox-image seed web worker

# Test workers (pytest-xdist, D58); 0 runs serially. Each worker has its own database
# (tests/fresh_db.py). 4 fits a 4-core machine with Postgres and Docker running.
PYTEST_WORKERS ?= 4
E2E_WORKERS ?= 2

check:
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy src tests scripts
	uv run pytest -n $(PYTEST_WORKERS) --dist loadgroup -q --tb=short

# Browser tests (tests/e2e): the app and the worker on their own fresh database and a free
# port, Chromium and Firefox. Needs Docker, the sandbox image and Playwright's browsers
# (`uv run playwright install chromium firefox`, and once, as root, `sudo uv run
# playwright install-deps chromium firefox`). Without root, point
# PLAYWRIGHT_LD_LIBRARY_PATH at unpacked system libraries; only the browsers get it.
PLAYWRIGHT_LD_LIBRARY_PATH ?=
export PLAYWRIGHT_LD_LIBRARY_PATH
# The demo video (ticket 071): a teacher and a student on a throwaway demo database, the
# real worker and the real LLM (a few cents of the monthly cap). Writes build/demo/.
demo-video:
	uv run python scripts/record_demo.py

# The promo video for teachers, in Serbian (ticket 108); same demo database and real LLM
# as demo-video. Writes build/promo/hintrun-promo.mp4.
promo-video:
	uv run python scripts/record_promo.py

# E2E_WORKERS pytest-xdist workers (ticket 182), each with its own database, app, worker
# and browsers; 0 runs serially. Stacks do not share rows or the queue.
e2e:
	uv run pytest -m e2e tests/e2e -n $(E2E_WORKERS) --dist load

format:
	uv run ruff format .

fix:
	uv run ruff check . --fix
	uv run ruff format .
	uv run mypy src tests --install-types --non-interactive
	
# Each image the language profiles in config.toml name, once, from the
# sandbox/<language>.Dockerfile of the first profile naming it (D55; c and cpp share one). The runner (and in the flask image the harness) is baked into each, so rebuild
# after every change to runner.py or flask_harness.py. The label is the sha256 of both
# (D53): the worker refuses to start when any image's label differs from its own copies
# (NFR-13). Cheap to run every time: Docker's
# cache rebuilds nothing when nothing changed. --no-dev: the server has no dev packages.
sandbox-image:
	uv run --no-dev python scripts/build_sandbox_images.py

# --- Local dev: `make seed`, then `make web` and `make worker` in two terminals. ---
# All three load .env, so DATABASE_URL points at the dev database, not the test one.
# All three apply pending migrations first: code newer than the dev database fails on
# every page that reads a new column.

# Wipes the dev database and sets up the demo state (scripts/seed_dev.py).
seed:
	set -a; . ./.env; set +a; dbmate --no-dump-schema up && uv run python scripts/seed_dev.py

web:
	set -a; . ./.env; set +a; dbmate --no-dump-schema up && uv run flask --app 'hintrun.app:create_app()' run --debug

worker:
	set -a; . ./.env; set +a; dbmate --no-dump-schema up && uv run python -m hintrun.worker
