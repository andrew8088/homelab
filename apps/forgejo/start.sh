#!/bin/sh
set -eu
umask 077
cd /var/lib/gitea
mkdir -p keys data repositories "$HOME" "$TMPDIR"
export GITEA_APP_INI="$PWD/app.ini"
for key in SECRET_KEY INTERNAL_TOKEN JWT_SECRET; do
  if [ ! -s "keys/$key" ]; then
    if [ -e keys/provisioned ]; then
      echo "Missing server key. Restore the full Forgejo data directory." >&2
      exit 1
    fi
    /app/gitea/gitea generate secret "$key" > "keys/$key.new"
    mv "keys/$key.new" "keys/$key"
  fi
done
cp /settings/app.ini app.ini
export GITEA_WORK_DIR=/var/lib/gitea
/app/gitea/gitea migrate --config "$PWD/app.ini"
if [ ! -e keys/provisioned ]; then
  /app/gitea/gitea admin user create --config "$PWD/app.ini" --username andrew --email andrew@burgess.io --admin --random-password --must-change-password=false >/dev/null
  touch keys/provisioned
fi
exec /app/gitea/gitea web --config "$PWD/app.ini"
