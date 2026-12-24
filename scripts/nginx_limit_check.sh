#!/usr/bin/env bash
# Checks the login and waitlist limits of deploy/nginx/default.conf.template in the nginx image
# of compose.yaml, with a self-signed certificate and a stub for the app (needs Docker).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
IMAGE="$(grep -o 'nginx:[0-9.]*-alpine' "$ROOT/compose.yaml" | head -1)"
NET="nginxcheck$$"
WORK="$(mktemp -d)"
cleanup() { docker rm -f "$NET-app" "$NET-ng" >/dev/null 2>&1 || true; docker network rm "$NET" >/dev/null 2>&1 || true; rm -rf "$WORK"; }
trap cleanup EXIT
docker network create "$NET" >/dev/null
mkdir -p "$WORK/le/live/test.local"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=test.local \
  -keyout "$WORK/le/live/test.local/privkey.pem" -out "$WORK/le/live/test.local/fullchain.pem" 2>/dev/null
cat >"$WORK/stub.conf" <<'C'
server { listen 8000; location / { return 200 "ok"; } }
C
docker run -d --name "$NET-app" --network "$NET" --network-alias app \
  -v "$WORK/stub.conf:/etc/nginx/conf.d/default.conf:ro" "$IMAGE" >/dev/null
docker run -d --name "$NET-ng" --network "$NET" --add-host test.local:127.0.0.1 -e DOMAIN=test.local \
  -v "$ROOT/deploy/nginx/default.conf.template:/etc/nginx/templates/default.conf.template:ro" \
  -v "$ROOT/src/hintrun/static:/srv/static:ro" -v "$WORK/le:/etc/letsencrypt:ro" "$IMAGE" >/dev/null
sleep 2
docker exec "$NET-ng" nginx -t
docker exec "$NET-ng" apk add -q curl
# One shell inside the container: the limit refills over time, so the requests must be quick.
run() { # method path count
  docker exec "$NET-ng" sh -c "for i in \$(seq $3); do curl -sk -o /dev/null -w '%{http_code}\n' -X $1 -d x=1 --resolve test.local:443:127.0.0.1 https://test.local$2; done" | uniq -c | tr '\n' ' '
}
echo "GET /login x70:     $(run GET /login 70)"
echo "POST /login x62:    $(run POST /login 62)   (expect 61 x 200, then 429)"
sleep 65
echo "POST /waitlist x25: $(run POST /waitlist 25)"
echo "429 body:"
docker exec "$NET-ng" curl -sk -X POST -d x=1 --resolve test.local:443:127.0.0.1 https://test.local/waitlist | grep -E "Previ|Too many"
