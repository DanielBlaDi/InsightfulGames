#!/bin/bash
# Arranque de cada instancia de MySQL. La principal es $PRINCIPAL (statefulset.yaml); las otras, réplicas de solo lectura.
# Solo prepara la primera inicialización y la identidad de cada una; la replicación la configura replica.sh.
set -eu
ordinal=${HOSTNAME##*-}

if [ "$HOSTNAME" = "$PRINCIPAL" ]; then
  cp /scripts/01-init.sql /scripts/02-replicacion.sh /docker-entrypoint-initdb.d/
  chmod +x /docker-entrypoint-initdb.d/02-replicacion.sh     # si no, la imagen lo carga en su propio shell
else
  # La base, el usuario y las tablas llegan por replicación. Crearlos también aquí haría divergir a la réplica.
  unset MYSQL_DATABASE MYSQL_USER MYSQL_PASSWORD
fi

# Los binlog no caducan (por defecto, 30 días): una réplica nueva se crea leyéndolos desde el principio.
exec docker-entrypoint.sh mysqld \
  --server-id=$((100 + ordinal)) \
  --gtid-mode=ON --enforce-gtid-consistency=ON \
  --log-bin=binlog --relay-log=relay-bin --binlog-expire-logs-seconds=0 \
  --report-host="$HOSTNAME.mysql-headless"
