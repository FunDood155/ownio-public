#!/usr/bin/env bash
# Explicitly disposable, local, synthetic PostgreSQL only. Non-root.
set -euo pipefail
cd "$(dirname "$0")/.."
for name in $(compgen -e); do
  case "$name" in OWNIO_CHROMIUM) ;; PG*|OWNIO_*|DATABASE_URL) unset "$name";; esac
done
if [[ $# == 0 ]]; then
  bash "$0" fresh
  bash "$0" populated
  exit
fi
work=$(mktemp -d /tmp/ownio-v3.XXXXXXXX)
export PGDATA="$work/data" PGUSER=agent PGHOST=127.0.0.1 PGPORT=56311
initdb -U agent --auth=trust -E UTF8 --no-locale >/dev/null
pg_ctl -l "$work/server.log" -o "-h 127.0.0.1 -k '' -p 56311" -w start
cleanup() {
  pg_ctl -m fast -w stop && [[ "$work" == /tmp/ownio-v3.???????? ]] && rm -rf -- "$work"
}
trap cleanup EXIT
test "$(psql -X -d postgres -Atc 'show data_directory')" = "$PGDATA"
createdb ownio_lifecycle_test
test "$(psql -X -d ownio_lifecycle_test -Atc "select current_database(),inet_server_addr(),to_regnamespace('ownio') is null")" = 'ownio_lifecycle_test|127.0.0.1|t'
export OWNIO_V3_TEST_DATA="$PGDATA"
echo "Verified fresh loopback ownio_lifecycle_test; $(psql -X -d ownio_lifecycle_test -Atc 'show server_version')"
python -u scripts/phase07-lifecycle-check.py "$@"
