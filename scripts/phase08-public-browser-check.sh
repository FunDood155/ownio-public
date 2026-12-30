#!/usr/bin/env bash
# Disposable PostgreSQL + loopback-only TLS fixture; no live credentials.
set -euo pipefail
cd "$(dirname "$0")/.."
test -n "${OWNIO_CHROMIUM:-}" && test -x "$OWNIO_CHROMIUM"
for name in $(compgen -e); do
  case "$name" in OWNIO_CHROMIUM) ;; PG*|OWNIO_*|DATABASE_URL) unset "$name";; esac
done
work=$(mktemp -d /tmp/ownio-v3.XXXXXXXX)
export PGDATA="$work/data" PGUSER=agent PGHOST=127.0.0.1 PGPORT=56309
initdb -U agent --auth=trust -E UTF8 --no-locale >/dev/null
pg_ctl -l "$work/server.log" -o "-h 127.0.0.1 -k '' -p 56309" -w start
cleanup() {
  pg_ctl -m fast -w stop && [[ "$work" == /tmp/ownio-v3.???????? ]] && rm -rf -- "$work"
}
trap cleanup EXIT
test "$(psql -X -d postgres -Atc 'show data_directory')" = "$PGDATA"
createdb ownio_policy_test
test "$(psql -X -d ownio_policy_test -Atc "select current_database(),inet_server_addr(),to_regnamespace('ownio') is null")" = 'ownio_policy_test|127.0.0.1|t'
export OWNIO_V3_TEST_DATA="$PGDATA" OWNIO_PUBLIC_BROWSER_TEST=1
echo "Verified fresh loopback ownio_policy_test; $(psql -X -d ownio_policy_test -Atc 'show server_version')"
python -u scripts/phase07-policy-check.py
