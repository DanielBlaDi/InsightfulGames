#!/bin/bash
# Contenedor "replica-init": convierte en réplica de $PRINCIPAL a una instancia recién creada. En $PRINCIPAL no hace nada.
#
# Solo actúa sobre una instancia VACÍA (sin bases de usuario y sin replicación configurada). Así, una réplica
# promovida a principal conserva su papel aunque su Pod se reinicie.
set -u
[ "$HOSTNAME" = "$PRINCIPAL" ] && exec sleep infinity
if [[ ! "$MYSQL_REPLICATION_PASSWORD" =~ ^[A-Za-z0-9_]{1,32}$ ]]; then
  echo "replica-init: MYSQL_REPLICATION_PASSWORD debe tener de 1 a 32 caracteres alfanuméricos o guiones bajos" >&2
  exit 1
fi
export MYSQL_PWD="$MYSQL_ROOT_PASSWORD"
principal=$PRINCIPAL.mysql-headless
sql() { mysql -h127.0.0.1 -uroot -N -B "$@"; }

configurar() {
  # Por TCP: el servidor temporal que usa la imagen durante la inicialización no escucha en la red.
  sql -e 'SELECT 1' >/dev/null 2>&1 || return 1
  estado=$(sql -e 'SHOW REPLICA STATUS') || return 1
  base=$(sql -e "SELECT COUNT(*) FROM information_schema.schemata WHERE schema_name NOT IN ('information_schema','mysql','performance_schema','sys')") || return 1
  if [ -n "$estado" ] || [ "$base" != 0 ]; then
    echo "replica-init: instancia ya inicializada; no se toca"
    return 0
  fi
  # Si la principal no tiene todavía el usuario de replicación, aún se está inicializando.
  MYSQL_PWD="$MYSQL_REPLICATION_PASSWORD" mysql -h "$principal" -u "$MYSQL_REPLICATION_USER" --ssl-mode=REQUIRED -e 'SELECT 1' >/dev/null 2>&1 || return 1
  # Descarta el historial de la inicialización local solo si existe y aún no hay bases de usuario.
  historial=$(sql -e "SELECT @@GLOBAL.gtid_executed <> '' OR @@GLOBAL.gtid_purged <> ''") || return 1
  if [ "$historial" = 1 ]; then
    sql -e 'RESET BINARY LOGS AND GTIDS' || return 1
  fi
  # Persiste el modo de solo lectura antes de dejar configurado un canal que sobreviva al reinicio.
  sql <<SQL || return 1
SET PERSIST super_read_only=ON;
CHANGE REPLICATION SOURCE TO SOURCE_HOST='$principal', SOURCE_PORT=3306,
  SOURCE_USER='$MYSQL_REPLICATION_USER', SOURCE_PASSWORD='$MYSQL_REPLICATION_PASSWORD',
  SOURCE_SSL=1, SOURCE_AUTO_POSITION=1;
START REPLICA;
SQL
  echo "replica-init: replicando desde $principal"
}

until configurar; do echo "replica-init: esperando a MySQL local y a $principal"; sleep 5; done
exec sleep infinity
