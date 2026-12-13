# Bases de datos, RabbitMQ y almacenamiento

Las bases empiezan **vacías**: no se importa nada de Compose. No hay nada desplegado.

## 1. Topología

| Motor | Instancias | Replicación | Si cae el principal |
|---|---|---|---|
| MongoDB (Game Logic) | 1 primario + 2 secundarios | Replica Set `rs0`, con votos y mayoría de 2 | **Conmuta solo** |
| MongoDB Analysis (Tutor, Analysis Worker) | 1 + 2 | Igual | **Conmuta solo** |
| MySQL (Auth) | 1 principal + 2 réplicas | Asíncrona con GTID, por TLS | **Promoción manual** (sección 5) |
| PostgreSQL (Profile) | 1 + 2 | *Streaming* físico asíncrono | **Promoción manual** |
| RabbitMQ | 3 nodos en clúster | Colas quorum: cada cola en los 3, con mayoría de 2 | **Sigue sola** con 2 de 3 (sección 6) |

- Cada copia va en un nodo distinto, por antiafinidad **obligatoria**, con su propio volumen. Con un nodo caído, una copia de cada base
  y un nodo de RabbitMQ quedan `Pending`: es lo esperado.
- **Replicar no es respaldar:** un borrado accidental llega a las réplicas en segundos. Los respaldos están en [RESPALDOS.md](RESPALDOS.md).
- Al replicar de forma asíncrona, promover una réplica puede perder las últimas escrituras. MongoDB no pierde lo confirmado: la aplicación
  usa `w=majority`.

## 2. Cómo se forma cada grupo

Es automático en el primer arranque, y no se repite si ya hay datos:
- **MongoDB:** `rs-init` inicia el Replica Set desde la instancia 0 y crea los usuarios. Detalle en [mongo/README.md](mongo/README.md).
- **MySQL:** la instancia `PRINCIPAL` crea el esquema y el usuario de replicación. Las otras arrancan vacías y copian todo el historial
  de cambios (`replica.sh`). Por eso los *binlog* no caducan: ocupan poco en esta base, pero hay que vigilar el volumen.
- **PostgreSQL:** las réplicas se clonan de `PRINCIPAL` con `pg_basebackup` (`clonar.sh`).
- **RabbitMQ:** los 3 nodos arrancan a la vez; `rabbitmq-0` funda el clúster y los otros dos se unen a él (sección 6).

`PRINCIPAL` es una variable del StatefulSet y debe coincidir con el Service `mysql` o `postgres-profile`. Lo comprueba `validar_k8s.py`.

## 3. Almacenamiento

**Pendiente de aprobación (A2).** Los manifiestos no fijan `storageClassName`: usan la clase por defecto del clúster.

| | a) `local-path` (recomendada) | b) Longhorn |
|---|---|---|
| Dónde está el dato | En el disco de un nodo | Copiado en varios nodos |
| Si cae el nodo | Esa copia no se mueve; sirven las otras dos | El volumen se monta en otro nodo |
| Coste | Ninguno: viene con K3s | Más CPU, memoria y disco, y tráfico de réplica por Tailscale |
| Copias de cada dato | 3, las de la propia base | Hasta 9: 3 de la base × 3 del volumen |

**Recomendación: a).** Las bases y RabbitMQ ya se replican solos, y duplicarlo en el disco no compensa.

| Volumen | Tamaño | Volúmenes |
|---|---|---|
| `mongo`, `mongo-analysis` | 10 Gi | 3 + 3 |
| `mysql`, `postgres-profile` | 5 Gi | 3 + 3 |
| `rabbitmq` | 2 Gi | 3 |
| `respaldos` (PC-A) | 20 Gi | 1 |

Suman 32 Gi por nodo, más 20 Gi en PC-A.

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

Clúster de 3 nodos, uno por PC, con la misma imagen, credenciales y puerto que en Compose y un volumen de 2 Gi en cada nodo. Antes era
una sola instancia (riesgo F8): si caía su PC, no había mensajería hasta que volviera, y su volumen no podía moverse a otro nodo.

- **Colas quorum sin cambiar el código.** Al arrancar, cada nodo fija `quorum` como tipo por defecto del vhost `/`. Las aplicaciones
  declaran sus colas sin tipo, así que todas se crean quorum: cada cola guarda una copia en cada nodo y funciona mientras haya 2 de 3.
  Admiten lo que usan las colas de espera (`x-message-ttl` y *dead-letter*). Un nodo no queda listo, y no recibe clientes, hasta que
  está en el clúster y ha hecho ese paso. RabbitMQ 3.13 no permite fijarlo en `rabbitmq.conf` para un vhost que ya existe: lo hace
  `arranque.sh`, en [rabbitmq/configmap.yaml](rabbitmq/configmap.yaml).
- **Los clientes** usan el Service `rabbitmq`, que reparte entre los nodos listos. Si cae uno, se reconectan a otro: Spring AMQP, el
  `connect_robust` de aio-pika y el consumidor de Multiplayer lo hacen solos.
- **Nombres estables:** `rabbit@rabbitmq-N.rabbitmq-headless.insightfulgames.svc.cluster.local`. Los nodos se descubren por esa
  lista fija y se aceptan entre sí por la cookie de Erlang del Secret `rabbitmq-erlang-cookie`. Los puertos 4369 y 25672 solo se
  abren entre ellos.
- **Si cae un nodo,** los otros dos siguen; las colas cuyo líder estaba allí eligen otro al instante. Al volver, el nodo se pone al
  día solo. Su Pod no se mueve a otro PC, porque el volumen es local, y tampoco hace falta.
- **Si un nodo pierde su volumen** (PC reemplazado, o se borran su PVC y su Pod): arranca vacío, espera a que responda otro nodo, le
  pide que olvide su identidad anterior y se une como nuevo. Las colas le copian sus datos. Nunca arranca solo como un segundo
  clúster, salvo `rabbitmq-0` la primera vez.
- **Si se apagan los 3:** al encender, cada nodo espera hasta 5 minutos al último que se apagó, se reinicia y vuelve a esperar. Si
  ese PC no va a volver, en uno de los nodos que esperan:
  ```bash
  kubectl $n exec rabbitmq-0 -- rabbitmqctl force_boot      # ese nodo arrancará sin esperar al que falta
  kubectl $n delete pod rabbitmq-0
  ```
  El otro nodo se une a él. Cuando vuelva el PC que faltaba, su nodo se reincorpora solo.
- **Un nodo aislado** de los otros dos (corte de Tailscale) se detiene (`pause_minority`) y vuelve solo cuando se recupera la red.
- **Mantenimiento:** el PodDisruptionBudget solo deja drenar un nodo a la vez. Antes de detenerse, cada nodo espera hasta 90 s a que
  ninguna cola quorum vaya a quedarse sin mayoría.
- **Latencia:** un mensaje se confirma cuando lo tienen 2 nodos, así que cada publicación suma un viaje de ida y vuelta por Tailscale
  entre PCs. Para el volumen de eventos de la aplicación es suficiente.
- **Si ya estaba desplegado con 1 instancia,** no se actualiza en caliente: cambian el nombre del nodo y el tipo de las colas. Hay
  que crear el Secret `rabbitmq-erlang-cookie` (`crear_secrets.py`), borrar el StatefulSet `rabbitmq` y el PVC `data-rabbitmq-0`, y
  aplicar la etapa 1. Se pierden los mensajes que estuvieran en cola; los eventos que aún estén en el outbox de Auth y Game Logic se
  publican después.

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

**RabbitMQ** (2026-12-13), con 3 contenedores de la misma imagen en el nodo PC-C. Cada uno tenía su propia red, los nombres de
Kubernetes y la configuración, la cookie y `arranque.sh` sacados de los manifiestos renderizados. Tampoco es Kubernetes: los
reinicios del kubelet se hicieron a mano y no había NetworkPolicy.

| Comprobación | Resultado |
|---|---|
| Arranque simultáneo desde cero | Un solo clúster de 3 en unos 3 min: `rabbitmq-0` espera 60 s y lo funda |
| Colas declaradas como las aplicaciones (sin tipo, con TTL y *dead-letter*) | Quorum, con copia en los 3 nodos; redeclarar no falla |
| Matar el nodo líder de una cola | Se sigue publicando y leyendo al instante; no se pierde ningún mensaje |
| El nodo vuelve | Se pone al día solo, sin pérdida |
| Matar los 3 y arrancarlos a la vez | Vuelven con los mensajes; uno falla una vez al arrancar y vuelve en el siguiente reinicio |
| Matar los 3 y no volver el último que se apagó | Los otros dos esperan; con `force_boot` y un reinicio vuelven en segundos, con los mensajes |
| Un nodo vuelve con el volumen vacío y los demás vivos | Se reincorpora solo en unos 45 s y recibe su copia de las colas |
| Un nodo vacío arranca con los demás apagados | Espera, sin formar otro clúster; al volver los demás, se une |
| Un nodo que arrancó solo | No queda listo: no recibe clientes |
| Detener un nodo con otro ya caído | El `preStop` espera: ninguna cola se quedaría sin mayoría |
