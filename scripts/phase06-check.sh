#!/usr/bin/env bash
# Run as a non-root user on a single-user disposable Linux test machine.
set -euo pipefail
cd "$(dirname "$0")/.."
for name in $(compgen -e); do
  case "$name" in
    OWNIO_CHROMIUM|OWNIO_EVIDENCE) ;;
    PG*|OWNIO_*|DATABASE_URL) unset "$name" ;;
  esac
done
stage=${1:-all}
if [[ "$stage" == all ]]; then
  (cd frontend && npm ci --no-audit --no-fund && npm run check && npm run lint && npm test && npm run build)
  for suite in backend browser fleet; do bash scripts/phase06-check.sh "$suite"; done
  exit
fi
case "$stage" in backend|browser|fleet) ;; *) exit 2 ;; esac
work=$(mktemp -d /tmp/ownio-check.XXXXXXXX)
export PGDATA="$work/data" PGUSER=agent PGHOST=127.0.0.1 PGPORT=56291
initdb -U agent --auth=trust -E UTF8 --no-locale >/dev/null
pg_ctl -l "$work/server.log" -o "-h 127.0.0.1 -k '' -p 56291" -w start
cleanup() {
  pg_ctl -m fast -w stop && [[ "$work" == /tmp/ownio-check.???????? ]] && rm -rf -- "$work"
}
trap cleanup EXIT
test "$(psql -X -d postgres -Atc 'show data_directory')" = "$PGDATA"
createdb ownio_test
test "$(psql -X -d ownio_test -Atc "select current_database(),inet_server_addr(),to_regnamespace('ownio') is null")" = 'ownio_test|127.0.0.1|t'
export OWNIO_TEST_DATABASE='host=127.0.0.1 port=56291 user=agent dbname=ownio_test'
echo "Verified fresh loopback ownio_test for $stage"
shift || true
if [[ "$stage" == backend ]]; then
  python -m pytest -q -rs -o asyncio_default_fixture_loop_scope=function tests "$@"
else
  if [[ "$stage" == fleet ]]; then export OWNIO_FAKE_FLEET=1; fi
  cd frontend
  npm run e2e -- "$@"
fi
