#!/bin/bash
# Usuario con el que las réplicas leen el binlog. La imagen lo ejecuta una vez, al crear la base en la principal.
# Exige TLS: MySQL genera su propio certificado al inicializarse.
set -eu
MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot --socket=/var/run/mysqld/mysqld.sock <<SQL
CREATE USER '${MYSQL_REPLICATION_USER}'@'%' IDENTIFIED BY '${MYSQL_REPLICATION_PASSWORD}' REQUIRE SSL;
GRANT REPLICATION SLAVE ON *.* TO '${MYSQL_REPLICATION_USER}'@'%';
SQL
