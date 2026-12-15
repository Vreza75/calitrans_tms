#!/usr/bin/env bash
# Expanded PostgreSQL 17 certification: the whole test tree, each
# database-backed module on its own freshly created disposable database
# (scripts/certify_partitioned.py). Same container controls as
# scripts/certify_ei_prereq01.sh: random name and password, loopback-only
# port, verified initially empty cluster, verified removal.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
python_exe=${PYTHON:-.venv/bin/python}
test -x "$python_exe"
unset PGHOST PGHOSTADDR PGPORT PGDATABASE PGUSER PGPASSWORD PGSERVICE PGSERVICEFILE PGSYSCONFDIR PGOPTIONS DATABASE_URL

token=$(openssl rand -hex 16)
name=ct-expanded-$token
POSTGRES_PASSWORD=$(openssl rand -hex 24)
export POSTGRES_PASSWORD
docker=(docker --host=unix:///var/run/docker.sock)
container=$("${docker[@]}" create --name "$name" -p 127.0.0.1::5432 -e POSTGRES_PASSWORD \
  -e LANG=en_US.utf8 -e POSTGRES_INITDB_ARGS=--locale=en_US.UTF-8 postgres:17)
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
identity=$("${docker[@]}" exec "$container" psql -XAt -v ON_ERROR_STOP=1 -U postgres -d postgres -c "select current_setting('server_version_num')::int/10000, (select count(*) from pg_database where datname like 'calitrans!_%' escape '!')")
[[ "$identity" = "17|0" ]]
printf 'Verified PostgreSQL 17 with no calitrans databases, bound to 127.0.0.1:%s\n' "$port"
# The cluster's identity, read out of band through the container itself
# (local socket, not the published port): certify_partitioned.py refuses
# any other cluster behind 127.0.0.1:$port.
CERT_CLUSTER_SYSTEM_IDENTIFIER=$("${docker[@]}" exec "$container" psql -XAt -v ON_ERROR_STOP=1 -U postgres -d postgres -c "select system_identifier from pg_control_system()")
[[ "$CERT_CLUSTER_SYSTEM_IDENTIFIER" =~ ^[0-9]+$ ]]
# Connections through the published loopback port arrive over the Docker
# bridge, so PostgreSQL reports the container's bridge address as its
# server address (ARCH-31-03). Read that address from this container
# (exactly one network) and let certify_partitioned.py accept it alone.
CERT_EXPECTED_SERVER_ADDRESS=$("${docker[@]}" inspect --format '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' "$container")
CERT_EXPECTED_SERVER_ADDRESS=${CERT_EXPECTED_SERVER_ADDRESS% }
[[ "$CERT_EXPECTED_SERVER_ADDRESS" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]
export CERT_CLUSTER_SYSTEM_IDENTIFIER CERT_EXPECTED_SERVER_ADDRESS CERT_EXPECTED_POSTGRES_MAJOR=17
export CERT_ADMIN_DATABASE_URL=postgresql://postgres:$POSTGRES_PASSWORD@127.0.0.1:$port/postgres
unset POSTGRES_PASSWORD
"$python_exe" scripts/certify_partitioned.py "$@"
