#!/usr/bin/env bash
# Fresh disposable loopback PostgreSQL with synthetic restricted identities only.
set -euo pipefail
cd "$(dirname "$0")/.."
for name in $(compgen -e); do
  case "$name" in PG*|OWNIO_*|DATABASE_URL) unset "$name";; esac
done
work=$(mktemp -d /tmp/ownio-leadership.XXXXXXXX)
export PGDATA="$work/data" PGUSER=agent PGHOST=127.0.0.1 PGPORT=56329
initdb -U agent --auth=trust -E UTF8 --no-locale >/dev/null
pg_ctl -l "$work/server.log" -o "-h 127.0.0.1 -k '' -p 56329" -w start
cleanup() {
  pg_ctl -m fast -w stop && [[ "$work" == /tmp/ownio-leadership.???????? ]] && rm -rf -- "$work"
}
trap cleanup EXIT
test "$(psql -X -d postgres -Atc 'show data_directory')" = "$PGDATA"
createdb ownio_leadership_test
test "$(psql -X -d ownio_leadership_test -Atc "select current_database(),inet_server_addr(),to_regnamespace('ownio') is null")" = 'ownio_leadership_test|127.0.0.1|t'
export OWNIO_LEADERSHIP_TEST_DATA="$PGDATA" OWNIO_LEADERSHIP_TEST_PORT="$PGPORT"
echo "Verified fresh loopback ownio_leadership_test; $(psql -X -d ownio_leadership_test -Atc 'show server_version')"
python -m pytest -q -o asyncio_default_fixture_loop_scope=function tests/phase07/test_leadership_session.py
