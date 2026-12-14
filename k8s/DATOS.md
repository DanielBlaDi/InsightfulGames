# Bases de datos y almacenamiento

| Componente | Perfil de dos nodos | Perfil normal de tres nodos |
|---|---:|---:|
| Cada conjunto MongoDB | 2 miembros | 3 miembros |
| MySQL y PostgreSQL | 1 primario y 1 réplica por motor | 1 primario y 2 réplicas por motor |
| RabbitMQ | 1 instancia | 1 instancia |

MongoDB necesita una mayoría de votos. Con dos miembros, la pérdida de cualquiera impide las operaciones de mayoría. MySQL y PostgreSQL replican de forma asíncrona y requieren promoción manual.

## 3. Almacenamiento

Los PVC usan `local-path` por defecto. Cada copia de una base queda en un nodo distinto. Antes de eliminar un PVC, identifique los datos que contiene y verifique un respaldo recuperable. [Respaldos](RESPALDOS.md)

## 5. Promover una réplica (MySQL y PostgreSQL)

Aísle primero el primario anterior y confirme qué réplica tiene el estado más reciente. Coordine el cambio de los Services y la reincorporación del nodo anterior en una ventana con respaldo. La conmutación SQL del clúster de referencia sigue pendiente de prueba.

## 6. RabbitMQ

RabbitMQ usa un solo volumen. Si su nodo deja de estar disponible, revise el envío y consumo de eventos después de recuperar el broker.

## Verificación de MongoDB

Compruebe que cada conjunto tenga un `PRIMARY` y los demás miembros en `SECONDARY`. El ejemplo consulta el ordinal inicial de cada conjunto.

```bash
NS=insightfulgames
for db in mongo mongo-analysis; do
  kubectl -n "$NS" exec "$db-0" -c rs-init -- mongosh --quiet --nodb --eval '
    const admin = new Mongo("mongodb://127.0.0.1:27017/?directConnection=true").getDB("admin");
    admin.auth(process.env.MONGO_ROOT_USERNAME, process.env.MONGO_ROOT_PASSWORD);
    const status = admin.runCommand({replSetGetStatus: 1});
    if (!status.ok) quit(1);
    printjson(status.members.map(m => ({miembro: m.name, estado: m.stateStr, salud: m.health, optime: m.optimeDate})));
  '
done
```

Para MySQL y PostgreSQL, consulte las réplicas:

```bash
kubectl -n "$NS" exec mysql-1 -c mysql -- sh -c \
  'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot -e "SHOW REPLICA STATUS\G" |
   awk "/Replica_(IO|SQL)_Running:|Last_(IO|SQL)_Errno:|Seconds_Behind_Source:/ {print}"'
kubectl -n "$NS" exec postgres-profile-1 -c postgres -- sh -c \
  'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "SELECT status FROM pg_stat_wal_receiver"'
```

En MySQL, ambos hilos deben mostrar `Yes`. Confirme solo lectura y los GTID antes de promover o comparar réplicas. En PostgreSQL, espere `streaming`. [Resultados](../docs/p4-readiness.md#incidente-de-replicación-mysql)
