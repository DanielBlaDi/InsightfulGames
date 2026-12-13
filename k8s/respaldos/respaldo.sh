#!/bin/bash
# Respaldo lógico de una base con la herramienta de su motor. Uso: respaldo.sh mongo|mysql|postgres
# Escribe primero en un archivo .parcial: un respaldo interrumpido nunca parece válido ni provoca borrados.
set -euo pipefail
case "$RETENCION_DIAS" in ''|*[!0-9]*) echo "RETENCION_DIAS no está definido: $RETENCION_DIAS" >&2; exit 1;; esac
dir="/respaldos/$NOMBRE"
mkdir -p "$dir"
rm -f "$dir"/*.parcial
destino="$dir/$NOMBRE-$(date -u +%Y%m%dT%H%M%SZ)"

case "$1" in
  mongo)     # Replica Set completo, con usuarios; --oplog lo hace coherente en un instante. Lee de un secundario.
    destino="$destino.archive.gz"
    umask 077
    printf 'password: %s\n' "$(jq -Rn 'env.MONGO_ROOT_PASSWORD')" > /tmp/mongodump.yaml
    mongodump --config=/tmp/mongodump.yaml --host="$ORIGEN" --username="$MONGO_ROOT_USERNAME" \
      --authenticationDatabase=admin --readPreference=secondaryPreferred --oplog --gzip --archive="$destino.parcial" ;;
  mysql)     # Solo la base de la aplicación; los usuarios se recrean desde los Secrets.
    destino="$destino.sql.gz"
    MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysqldump -h "$ORIGEN" -u root --single-transaction --set-gtid-purged=OFF \
      --databases "$MYSQL_DATABASE" | gzip > "$destino.parcial" ;;
  postgres)
    destino="$destino.dump"
    PGPASSWORD="$POSTGRES_PASSWORD" pg_dump -h "$ORIGEN" -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc -f "$destino.parcial" ;;
  *) echo "motor desconocido: $1" >&2; exit 1 ;;
esac

[ -s "$destino.parcial" ]
mv "$destino.parcial" "$destino"
echo "respaldo terminado: $destino ($(wc -c < "$destino") bytes)"
find "$dir" -type f -name "$NOMBRE-*" -mtime "+$RETENCION_DIAS" -print -delete
