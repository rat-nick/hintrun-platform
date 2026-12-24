#!/usr/bin/env bash
# Gets the first HTTPS certificate. Run once on the server, after filling in .env:
#   deploy/init-letsencrypt.sh            real certificate
#   STAGING=1 deploy/init-letsencrypt.sh  test certificate (not trusted, no rate limit)
#
# Why it is a script: nginx will not start without a certificate, and certbot needs a
# running nginx to prove the domain. So: start nginx with a throwaway certificate, get
# the real one through it, replace the throwaway and reload.
set -euo pipefail
cd "$(dirname "$0")/.."

# Not `source .env`: a value such as ADMIN_NAME=Ana Petrovic is valid for compose but
# not for the shell.
env_value() {
  # `|| true`: an absent key is an empty value, not a failure of the script.
  { grep -E "^$1=" .env || true; } | head -n1 | cut -d= -f2- | sed -e 's/^"//' -e 's/"$//'
}
DOMAIN="$(env_value DOMAIN)"
EMAIL="$(env_value LETSENCRYPT_EMAIL)"
: "${DOMAIN:?set DOMAIN in .env}"
: "${EMAIL:?set LETSENCRYPT_EMAIL in .env}"

compose() { docker compose --profile prod "$@"; }
in_certbot() { compose run --rm --no-deps --entrypoint sh certbot -c "$1"; }

if in_certbot "test -f /etc/letsencrypt/renewal/$DOMAIN.conf"; then
  echo "A certificate for $DOMAIN already exists; renewal is automatic. Nothing to do."
  exit 0
fi

echo "1/4 Throwaway certificate, so nginx can start"
in_certbot "mkdir -p /etc/letsencrypt/live/$DOMAIN && openssl req -x509 -nodes -newkey rsa:2048 -days 1 -subj /CN=localhost -keyout /etc/letsencrypt/live/$DOMAIN/privkey.pem -out /etc/letsencrypt/live/$DOMAIN/fullchain.pem"

echo "2/4 Starting the stack"
compose up -d --build

echo "3/4 Asking Let's Encrypt (the domain must point at this server, ports 80 and 443 open)"
# The throwaway must go first, or certbot would create $DOMAIN-0001 next to it.
in_certbot "rm -rf /etc/letsencrypt/live/$DOMAIN /etc/letsencrypt/archive/$DOMAIN /etc/letsencrypt/renewal/$DOMAIN.conf"
staging_flag=()
if [ "${STAGING:-0}" = "1" ]; then staging_flag=(--staging); fi
compose run --rm --no-deps --entrypoint certbot certbot certonly \
  --webroot -w /var/www/certbot -d "$DOMAIN" --email "$EMAIL" \
  --agree-tos --no-eff-email --non-interactive "${staging_flag[@]}"

echo "4/4 Reloading nginx"
compose exec nginx nginx -s reload
echo "Done: https://$DOMAIN"
