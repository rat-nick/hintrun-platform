# Deployment runbook

From an empty account to a live site, then updates and recovery. Why it is built this
way: D44. Plan one evening (about 3 hours), most of it waiting for DNS and small surprises.

Commands that touch `/opt/hintrun` run as the `hintrun` user (`sudo -u hintrun ...`):
`.env` belongs to it with mode 600, so your own user cannot read it, and `docker compose`
and the scripts in `deploy/` need it.

## 0. Before you start (decisions, no commands)

- **Monthly LLM budget:** set `llm.monthly_cost_cap` in `config.toml` to the real number and
  commit it. At 0 nobody gets a hint.
- **OpenAI API key**, with a hard spending limit in the OpenAI dashboard as well: a second
  fence in case the cap in the code has a bug.
- **School approval:** check that it covers a rented server, its location (choose an EU
  data centre) and sending student code to OpenAI.

## 1. Server and domain

- **Server:** a small VPS, Ubuntu 24.04, 2 vCPU / 4 GB RAM (e.g. Hetzner CX22), EU
  location. The sandbox containers and Postgres need the headroom; the load test (item 15)
  shows whether it is enough.
- **Domain:** create an **A record** (e.g. `hintrun.example.rs`) pointing at the server's
  IPv4 address. Do this first: DNS takes minutes to hours to spread. Check from your laptop
  with `dig +short hintrun.example.rs` before step 5.

## 2. Basic server security

Log in as root once:

```bash
adduser <you> && usermod -aG sudo <you>
# from your laptop: ssh-copy-id <you>@<server-ip>
```

In `/etc/ssh/sshd_config` set `PasswordAuthentication no` and `PermitRootLogin no`, then
`systemctl restart ssh`. **Open a second SSH session as that user and confirm it works
before closing the first one**, or you can lock yourself out.

```bash
sudo ufw allow OpenSSH && sudo ufw allow 80 && sudo ufw allow 443 && sudo ufw enable
sudo apt update && sudo apt upgrade -y
sudo apt install -y unattended-upgrades git make curl
```

Docker publishes container ports past ufw. That is why Postgres is bound to `127.0.0.1` in
`compose.yaml`: the firewall would not protect it otherwise.

## 3. Docker and uv

```bash
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker <you>          # log out and in again
curl -LsSf https://astral.sh/uv/install.sh | sudo env UV_INSTALL_DIR=/usr/local/bin sh
```

uv goes to `/usr/local/bin` so the `hintrun` user can use it too.

## 4. Service user, code and `.env`

```bash
sudo useradd --system --create-home --home-dir /var/lib/hintrun --shell /usr/sbin/nologin hintrun
sudo usermod -aG docker hintrun
sudo git clone <repo-url> /opt/hintrun
sudo chown -R hintrun:hintrun /opt/hintrun
```

If you deploy from a private fork, clone with a read-only GitHub **deploy key** rather than
your personal token.

```bash
cd /opt/hintrun
sudo -u hintrun cp .env.example .env
sudo -u hintrun chmod 600 .env
sudo -u hintrun nano .env
```

Fill in:

| Variable | Value |
|---|---|
| `POSTGRES_PASSWORD` | `python3 -c "import secrets; print(secrets.token_hex(24))"` (URL-safe) |
| `DATABASE_URL` | `postgresql://hintrun:<POSTGRES_PASSWORD>@127.0.0.1:5432/hintrun` |
| `FLASK_SECRET_KEY` | `python3 -c "import secrets; print(secrets.token_hex(32))"` |
| `DOMAIN`, `LETSENCRYPT_EMAIL` | your domain, your email |
| `ADMIN_EMAIL`, `ADMIN_NAME`, `ADMIN_PASSWORD` | the first admin (D41); quote a name with a space: `ADMIN_NAME="Ime Prezime"` |
| `ALERT_WEBHOOK_URL` | optional: install the ntfy app, subscribe to a long random topic, put `https://ntfy.sh/<topic>` here |
| `OPENAI_API_KEY` | leave empty here: only the worker needs it (step 6) |

Never commit `.env`.

## 5. Sandbox image, HTTPS and the stack

```bash
cd /opt/hintrun
sudo -u hintrun make sandbox-image
sudo -u hintrun env STAGING=1 deploy/init-letsencrypt.sh
```

Staging gives an untrusted test certificate, so a mistake does not use up Let's Encrypt's
real rate limit. Open `https://<domain>`: a certificate warning is expected, the login
page is what matters. Then get the real certificate:

```bash
sudo -u hintrun docker compose --profile prod down
sudo -u hintrun docker compose --profile prod run --rm --no-deps --entrypoint sh certbot -c 'rm -rf /etc/letsencrypt/*'
sudo -u hintrun deploy/init-letsencrypt.sh
```

If it fails, it is almost always DNS (not pointing here yet) or port 80 blocked. Look at
`sudo -u hintrun docker compose --profile prod logs nginx`.

## 6. Worker and timers

```bash
cd /opt/hintrun
sudo -u hintrun uv sync --locked --no-dev
sudo install -d -m 755 /etc/hintrun
sudo install -m 600 /dev/null /etc/hintrun/worker.env
sudo nano /etc/hintrun/worker.env
```

`/etc/hintrun/worker.env` (the host reaches Postgres through the loopback port):

```
DATABASE_URL=postgresql://hintrun:<POSTGRES_PASSWORD>@127.0.0.1:5432/hintrun
OPENAI_API_KEY=<key>
```

```bash
sudo cp deploy/systemd/*.service deploy/systemd/*.timer /etc/systemd/system/
sudo install -d -o hintrun -m 700 /var/backups/hintrun
sudo systemctl daemon-reload
sudo systemctl enable --now hintrun-worker hintrun-backup.timer hintrun-check.timer
journalctl -u hintrun-worker -n 20      # expect sandbox_cleanup and no errors
```

## 7. Prove it works (do not skip)

1. **Admin login** at `https://<domain>`. Then remove `ADMIN_PASSWORD` from `.env`; it is
   only read while no admin exists.
2. **One full run:** as a teacher create a class and an assignment, import a test roster,
   log in as a test student, submit a wrong solution. Expected: results, then a hint.
3. **Backup and restore (NFR-5):**
   ```bash
   sudo systemctl start hintrun-backup
   cd /opt/hintrun && sudo -u hintrun deploy/restore-test.sh
   ```
   Repeat after any change to `deploy/backup.sh`.
4. **Alert (NFR-6):** `sudo systemctl stop hintrun-worker && sudo systemctl start hintrun-check`
   should send "PROBLEM" to your phone. Then `sudo systemctl start hintrun-worker && sudo systemctl start hintrun-check`
   should send "OK".
5. **Static caching:** `curl -sI "https://$DOMAIN/static/style.css?v=x"` shows
   `Cache-Control: public, max-age=31536000, immutable`.
6. **Reboot:** `sudo reboot`. Afterwards the site must work without you touching anything.

## Update

```bash
cd /opt/hintrun && sudo deploy/update.sh
```

Once, before the first run (the script is not on the server yet): `cd /opt/hintrun && sudo -u hintrun git pull`.
Run it as root through `sudo`; it refuses otherwise. Overrides go through sudo too, because
sudo drops exported variables: `sudo DEPLOY_LOG=/path WORKER_WAIT=20 deploy/update.sh`.

`deploy/update.sh` pulls first, then starts the pulled copy of itself (so a change to the
script is used at once), which runs in this order and stops at the first failure:
`uv sync --locked --no-dev`, `docker compose --profile prod up -d --build` (migrations run
first), `make sandbox-image` (always: quick when nothing changed), restart of
`hintrun-worker`. It then waits 12 s (`WORKER_WAIT`, longer than the unit's `RestartSec=5`)
and fails unless the worker is active and its `NRestarts` did not change (a crash loop).

Every run that gets past the pull appends one line to `/var/lib/hintrun/deploy.log`
(outside the git checkout; override with `DEPLOY_LOG`; `backup.sh` copies it next to the
dumps): `<UTC time> <full commit> <subject> ok` or `... FAILED:<step>`. **Go-live dates for
the evaluation come from that log: the first line for a commit is when its web app went
live.** A `FAILED` line after `compose-up` means the web app and migrations are live and
the worker needs a look (`journalctl -u hintrun-worker`). A failed `git pull` deploys
nothing and logs nothing.

The nasm image (FR-55) needs the network on its first build: Debian packages and
SASM's `io.inc` and `macro.c` from GitHub at a pinned commit, checked by sha256 (a
changed file fails the build). It runs 32-bit programs, so the server's kernel must keep
IA-32 emulation on: `grep IA32_EMULATION /boot/config-$(uname -r)` shows `=y` (and
`CONFIG_IA32_EMULATION_DEFAULT_DISABLED` is not set, or `ia32_emulation=1` is on the
kernel command line).

The gcc image (C and C++, FR-83) also needs the network on its first build (Debian's gcc
and g++; the image is about 560 MB).

The image comes after `uv sync` and the migrations on purpose: a new image makes the
running worker exit, and systemd must restart it from a finished update (new code, venv
and schema), not a half-done one.

`make sandbox-image` builds each image the language profiles in `config.toml` name, once
(`hintrun-sandbox-python`, `hintrun-sandbox-nasm`, `hintrun-sandbox-gcc` for C and C++,
and `hintrun-sandbox-flask`, D55) and
labels each with the sha256 of `src/hintrun/runner.py` followed by
`src/hintrun/flask_harness.py` (`cat runner.py flask_harness.py | sha256sum`); the worker
compares every configured image's label with its own copies (NFR-13). The flask image
installs Flask from PyPI on its first build (pinned versions, checked by sha256 in
`sandbox/flask-requirements.txt`). If one differs, the worker claims no job and exits;
`journalctl -u hintrun-worker` shows `sandbox_image_mismatch ... image=<the image>
fix=make_sandbox-image`:

- At startup (`reason=label_differs`, `label_missing` or `image_unreadable`): the image is
  older than the checkout, or missing (or Docker is down). Run `sudo -u hintrun make sandbox-image`. systemd
  restarts the worker every 5 s, so it comes up by itself once the image is right; no
  restart needed. Until then submissions wait in the queue, nothing fails.
- While running (followed by `job_released`): the image was rebuilt under a worker that
  still runs the old code. The worker hands the job back uncharged and exits, and
  systemd restarts it from the current checkout. Nothing to do unless it repeats.

## Look at things

- Web: `sudo -u hintrun docker compose --profile prod logs -f app` (JSON lines, D42)
- Worker: `journalctl -u hintrun-worker -f`
- Health: `systemctl status hintrun-check`, `journalctl -u hintrun-check`
- Certificate: `sudo -u hintrun docker compose --profile prod logs certbot`

## Restore after a disaster

Fresh server, steps 1 to 6, then load the newest dump before anyone uses the app:

```bash
cd /opt/hintrun
sudo -u hintrun docker compose exec -T postgres pg_restore -U hintrun -d hintrun --clean --if-exists --no-owner < <dump>
```

The dumps live on the same server until you copy them elsewhere, so a
lost disk means starting from an empty database.

## Most likely surprises

- DNS not yet active when certbot runs.
- A value with a space in `.env` without quotes.
- Running `docker compose` as yourself instead of `hintrun`: "permission denied" on `.env`.
