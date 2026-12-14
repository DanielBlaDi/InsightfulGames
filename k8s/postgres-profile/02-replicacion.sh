#!/bin/bash
# Usuario con el que las réplicas copian la base. La imagen lo ejecuta una vez, al crear la base en la principal.
set -eu
psql -v ON_ERROR_STOP=1 -v usuario="$POSTGRES_REPLICATION_USER" -v clave="$POSTGRES_REPLICATION_PASSWORD" \
  -U "$POSTGRES_USER" -d "$POSTGRES_DB" <<'SQL'
CREATE ROLE :"usuario" WITH REPLICATION LOGIN PASSWORD :'clave';
SQL
echo "host replication \"$POSTGRES_REPLICATION_USER\" all scram-sha-256" >> "$PGDATA/pg_hba.conf"
