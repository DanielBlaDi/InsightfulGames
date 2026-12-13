# Bases de datos, RabbitMQ y almacenamiento

Las bases empiezan **vacías**: no se importa nada de Compose. No hay nada desplegado.

## 1. Topología

| Motor | Instancias | Replicación | Si cae el principal |
|---|---|---|---|
| MongoDB (Game Logic) | 1 primario + 2 secundarios | Replica Set `rs0`, con votos y mayoría de 2 | **Conmuta solo** |
| MongoDB Analysis (Tutor, Analysis Worker) | 1 + 2 | Igual | **Conmuta solo** |
| MySQL (Auth) | 1 principal + 2 réplicas | Asíncrona con GTID, por TLS | **Promoción manual** (sección 5) |
| PostgreSQL (Profile) | 1 + 2 | *Streaming* físico asíncrono | **Promoción manual** |
| RabbitMQ | 1 | — | Espera a que vuelva su nodo (sección 6) |

- Cada copia va en un nodo distinto, por antiafinidad **obligatoria**, con su propio volumen. Con un nodo caído, una copia de cada base
  queda `Pending`: es lo esperado.
- **Replicar no es respaldar:** un borrado accidental llega a las réplicas en segundos. Los respaldos están en [RESPALDOS.md](RESPALDOS.md).
- Al replicar de forma asíncrona, promover una réplica puede perder las últimas escrituras. MongoDB no pierde lo confirmado: la aplicación
  usa `w=majority`.

## 2. Cómo se forma cada grupo

Es automático en el primer arranque, y no se repite si ya hay datos:
- **MongoDB:** `rs-init` inicia el Replica Set desde la instancia 0 y crea los usuarios. Detalle en [mongo/README.md](mongo/README.md).
- **MySQL:** la instancia `PRINCIPAL` crea el esquema y el usuario de replicación. Las otras arrancan vacías y copian todo el historial
  de cambios (`replica.sh`). Por eso los *binlog* no caducan: ocupan poco en esta base, pero hay que vigilar el volumen.
- **PostgreSQL:** las réplicas se clonan de `PRINCIPAL` con `pg_basebackup` (`clonar.sh`).

`PRINCIPAL` es una variable del StatefulSet y debe coincidir con el Service `mysql` o `postgres-profile`. Lo comprueba `validar_k8s.py`.

## 3. Almacenamiento

**Pendiente de aprobación (A2).** Los manifiestos no fijan `storageClassName`: usan la clase por defecto del clúster.

| | a) `local-path` (recomendada) | b) Longhorn |
|---|---|---|
| Dónde está el dato | En el disco de un nodo | Copiado en varios nodos |
| Si cae el nodo | Esa copia no se mueve; sirven las otras dos | El volumen se monta en otro nodo |
| Coste | Ninguno: viene con K3s | Más CPU, memoria y disco, y tráfico de réplica por Tailscale |
| Copias de cada dato | 3, las de la propia base | Hasta 9: 3 de la base × 3 del volumen |

**Recomendación: a).** Las bases ya se replican solas, y duplicarlo en el disco no compensa. RabbitMQ, con una sola copia, es la excepción.

| Volumen | Tamaño | Volúmenes |
|---|---|---|
| `mongo`, `mongo-analysis` | 10 Gi | 3 + 3 |
| `mysql`, `postgres-profile` | 5 Gi | 3 + 3 |
| `rabbitmq` | 2 Gi | 1 |
| `respaldos` (PC-A) | 20 Gi | 1 |

Suman 30 Gi por nodo, más 2 Gi donde esté RabbitMQ y 20 Gi en PC-A.

**Límites de `local-path`:**
- No hace cumplir el tamaño: una base puede llenar el disco del nodo.
- Borrar un PVC **borra los datos**. Borrar el StatefulSet no borra sus PVC.
- Ignora `fsGroup`. Funciona porque crea cada carpeta con escritura para todos; si se cambia de clase, hay que volver a comprobar permisos.

## 4. Lecturas en las réplicas

Hoy **todo va al principal** y las réplicas solo son copias. Para repartir lecturas más adelante hay nombres estables
(`mysql-1.mysql-headless`, `postgres-profile-1.postgres-profile-headless`) y hace falta un cambio de código. Qué consultas lo admiten:
[preparacion-k3s.md](../docs/auditoria/preparacion-k3s.md), sección 12. El login y cualquier lectura justo después de escribir deben
seguir en el principal.

## 5. Promover una réplica (MySQL y PostgreSQL)

Solo si el principal no va a volver pronto. Si vuelve en minutos, esperar es más seguro: no se pierde nada.

**1. Elegir la réplica más adelantada.** El ejemplo promueve la 1.
```bash
n='-n insightfulgames'
# MySQL: la que tenga el conjunto de GTID mayor
for i in 1 2; do kubectl $n exec mysql-$i -c mysql -- sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot -N -e "SELECT @@gtid_executed"'; done
# PostgreSQL: la posición mayor
for i in 1 2; do kubectl $n exec postgres-profile-$i -c postgres -- sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "SELECT pg_last_wal_receive_lsn()"'; done
```

**2. ⚠ Promoverla.**
```bash
kubectl $n exec mysql-1 -c mysql -- sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot -e "STOP REPLICA; RESET REPLICA ALL; SET PERSIST super_read_only=OFF; SET PERSIST read_only=OFF;"'
kubectl $n exec postgres-profile-1 -c postgres -- sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT pg_promote()"'
```

**3. ⚠ Dirigir la aplicación a ella.** En `services.yaml`, `statefulset.kubernetes.io/pod-name: mysql-1`, y en `statefulset.yaml`,
`PRINCIPAL: mysql-1` **en todos los sitios donde aparece**. Después, `validar_k8s.py` y `kubectl apply -k k8s/mysql`. En PostgreSQL, igual.

**4. ⚠ Hacer que la otra réplica siga a la nueva.**
```bash
kubectl $n exec mysql-2 -c mysql -- sh -c "MYSQL_PWD=\"\$MYSQL_ROOT_PASSWORD\" mysql -uroot -e \"STOP REPLICA; CHANGE REPLICATION SOURCE TO SOURCE_HOST='mysql-1.mysql-headless'; START REPLICA;\""
# PostgreSQL: volver a clonarla, como en el paso 5
```

**5. ⚠ Reincorporar el antiguo principal.** Al volver arranca con sus datos viejos y acepta escrituras, aunque el Service ya no le envía
tráfico. Se borra su copia y se crea de nuevo como réplica:
```bash
kubectl $n delete pvc data-mysql-0 --wait=false
kubectl $n delete pod mysql-0
```
Antes, comprobar que la nueva principal tiene los datos. Este paso destruye lo que el antiguo principal no llegó a replicar.

**MongoDB no necesita nada de esto.** Si un miembro pierde su disco, se borran su PVC y su Pod, y copia los datos de los otros dos.

## 6. RabbitMQ

Adaptado sin cambios de diseño: la misma imagen, credenciales y puerto que en Compose, 1 instancia y un volumen de 2 Gi. La topología ya
estaba decidida ("demás servicios: 1") y la alta disponibilidad, aplazada (F8). **No hace falta ninguna decisión nueva.**

- **Es un StatefulSet** porque guarda sus datos según el nombre del nodo, que así siempre es `rabbit@rabbitmq-0`.
- **Colas y exchanges** los declaran las aplicaciones al conectarse.
- **Si se reinicia,** las colas y mensajes persistentes siguen en el volumen.
- **Si cae su nodo,** no hay broker hasta que el nodo vuelva. Las partidas siguen, y Auth y Game Logic guardan sus eventos en el outbox.
  No se actualizan estadísticas, ni se crean análisis, ni llegan avisos de fin de partida.
- **Evolución posible:** 3 nodos con *quorum queues*. Exige cambiar cómo declaran las colas las aplicaciones, es decir, código.

## 7. Qué se ha comprobado

Con los scripts de estos manifiestos, en contenedores desechables sin red exterior (2026-12-12). **No es una prueba en Kubernetes:** no
cubre volúmenes, programación, NetworkPolicy ni caída de nodos.

| Comprobación | Resultado |
|---|---|
| MySQL: dos réplicas se configuran solas y reciben los datos | Correcto, en unos 20 s |
| MySQL y PostgreSQL: la réplica rechaza escrituras | Correcto |
| MySQL y PostgreSQL: promoción; la promovida conserva su papel al reiniciarse | Correcto |
| MySQL: la tercera instancia pasa a seguir a la nueva principal | Correcto |
| MySQL y PostgreSQL: la instancia 0, vacía, se crea como réplica de la 1 | Correcto |
| MongoDB: `rs-init` forma el grupo, crea los usuarios y se puede repetir | Correcto |
| MongoDB: sin la instancia 0, las escrituras siguen | Correcto |
| Respaldo y restauración de los tres motores | Correcto ([RESPALDOS.md](RESPALDOS.md)) |
