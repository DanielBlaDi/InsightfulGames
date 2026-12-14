#!/bin/bash
set -euo pipefail

if [ "$HOSTNAME" = "$PRINCIPAL" ]; then
  estado='@@GLOBAL.read_only = 0 AND @@GLOBAL.super_read_only = 0'
else
  estado="@@GLOBAL.read_only = 1 AND @@GLOBAL.super_read_only = 1
    AND EXISTS (SELECT 1 FROM performance_schema.replication_connection_status
                WHERE CHANNEL_NAME = '' AND SERVICE_STATE = 'ON' AND LAST_ERROR_NUMBER = 0)
    AND EXISTS (SELECT 1 FROM performance_schema.replication_applier_status
                WHERE CHANNEL_NAME = '' AND SERVICE_STATE = 'ON')"
fi

MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -h127.0.0.1 -uroot -N -B --connect-timeout=3 \
  --database="$MYSQL_DATABASE" -e "
    SELECT ($estado)
      AND EXISTS (SELECT 1 FROM information_schema.tables
                  WHERE table_schema = DATABASE() AND table_name = 'users');
  " | grep -qx 1
