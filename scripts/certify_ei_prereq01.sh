#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
python_exe=${PYTHON:-.venv/bin/python}
test -x "$python_exe"
unset PGHOST PGHOSTADDR PGPORT PGDATABASE PGUSER PGPASSWORD PGSERVICE PGSERVICEFILE PGSYSCONFDIR PGOPTIONS

token=$(openssl rand -hex 16)
name=ct-ei-prereq01-$token
db=calitrans_disposable_$token
POSTGRES_PASSWORD=$(openssl rand -hex 24)
export POSTGRES_PASSWORD
docker=(docker --host=unix:///var/run/docker.sock)
container=$("${docker[@]}" create --name "$name" -p 127.0.0.1::5432 -e POSTGRES_PASSWORD -e "POSTGRES_DB=$db" postgres:17)
cleanup() {
  local result=$? volume
  volume=$("${docker[@]}" inspect --format '{{range .Mounts}}{{if eq .Type "volume"}}{{.Name}}{{end}}{{end}}' "$container")
  "${docker[@]}" rm -fv "$container" >/dev/null
  if "${docker[@]}" ps -aq --no-trunc | grep -Fxq "$container"; then exit 1; fi
  if "${docker[@]}" volume ls -q | grep -Fxq "$volume"; then exit 1; fi
  printf 'Cleanup verified: owned PostgreSQL container and anonymous volume absent\n'
  exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
"${docker[@]}" start "$container" >/dev/null
mapping=$("${docker[@]}" port "$container" 5432/tcp)
[[ "$mapping" =~ ^127\.0\.0\.1:([0-9]+)$ ]]
port=${BASH_REMATCH[1]}
[[ "$port" != 5433 ]]
for _ in {1..40}; do
  if "${docker[@]}" exec "$container" pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1; then break; fi
  sleep 0.5
done
identity=$("${docker[@]}" exec "$container" psql -XAt -v ON_ERROR_STOP=1 -U postgres -d "$db" -c "select current_database(), current_setting('server_version_num')::int/10000, (select count(*) from pg_tables where schemaname not in ('pg_catalog','information_schema'))")
[[ "$identity" = "$db|17|0" ]]
printf 'Verified initially empty PostgreSQL 17 bound to 127.0.0.1:%s\n' "$port"
export INBOX_CERTIFICATION_DATABASE_URL=postgresql://postgres:$POSTGRES_PASSWORD@127.0.0.1:$port/$db
export INBOX_CERTIFICATION_DATABASE_IDENTITY=127.0.0.1:$port/$db
export CALITRANS_QA_DATABASE_IDENTITY=$INBOX_CERTIFICATION_DATABASE_IDENTITY
export CALITRANS_ALLOW_QA_DATA=YES_I_UNDERSTAND_QA_DATA_ONLY
unset DATABASE_URL POSTGRES_PASSWORD
export MIGRATION_TEST_DATABASE_URL="$INBOX_CERTIFICATION_DATABASE_URL"
"$python_exe" -m pytest -q \
  tests/test_migration_runner.py \
  tests/test_db_client_add_row_compatibility.py \
  tests/integration/operations_inbox/test_case_006_one_booking_four_containers.py \
  tests/integration/operations_inbox/test_movement_approval.py \
  -k "not legacy_add_row and not add_row_resolves_to_existing_row"
