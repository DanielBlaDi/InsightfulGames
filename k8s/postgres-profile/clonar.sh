#!/bin/bash
# initContainer de cada instancia. La principal es $PRINCIPAL (statefulset.yaml); las demás se crean copiándola.
# Solo actúa si no hay datos: una réplica promovida a principal conserva su papel aunque su Pod se reinicie.
set -eu
[ "$HOSTNAME" = "$PRINCIPAL" ] && exit 0
[ -s "$PGDATA/PG_VERSION" ] && exit 0
principal=$PRINCIPAL.postgres-profile-headless
tmp="$PGDATA.copia"
export PGPASSWORD="$POSTGRES_REPLICATION_PASSWORD"

# -R deja standby.signal y los datos de conexión: al arrancar será una réplica de solo lectura.
until rm -rf "$tmp" && pg_basebackup -h "$principal" -U "$POSTGRES_REPLICATION_USER" -D "$tmp" -X stream -R; do
  echo "esperando a $principal"; sleep 5
done
rm -rf "$PGDATA"
mv "$tmp" "$PGDATA"          # nunca queda una copia a medias en PGDATA
echo "copia de $principal terminada"
