# Bases de datos, RabbitMQ y almacenamiento

Una instalación nueva inicializa PVC vacíos. La migración de datos de Compose requiere un plan de exportación y restauración aparte. El [entorno observado](../docs/p4-readiness.md#incidente-de-replicación-mysql) usó nueve Pods de datos.

## 1. Topología

La tabla corresponde al perfil temporal de dos nodos. El perfil normal de tres nodos añade una copia a cada base. El perfil reducido de tres nodos añade una copia a los dos conjuntos MongoDB.

| Motor | Instancias | Replicación | Si cae el principal |
|---|---|---|---|
| MongoDB (Game Logic) | 1 primario + 1 secundario | Replica Set `rs0`, mayoría de 2 | Se pierde la mayoría si falta un votante |
| MongoDB Analysis (Tutor, Analysis Worker) | 1 + 1 | Replica Set independiente `rs0`, mayoría de 2 | Se pierde la mayoría si falta un votante |
| MySQL (Auth) | 1 principal + 1 réplica | Asíncrona con GTID, por TLS | **Promoción manual** (sección 5) |
| PostgreSQL (Profile) | 1 + 1 | *Streaming* físico asíncrono | **Promoción manual** |
| RabbitMQ | 1 | — | Espera a que vuelva su nodo (sección 6) |

- Cada copia de una base requiere un nodo distinto por antiafinidad obligatoria y su propio volumen. Ante la pérdida de un nodo, el PVC local permanece ligado al disco que lo aloja.
- Las bases SQL replican de forma asíncrona. Una promoción puede perder cambios que aún no hayan llegado. Las aplicaciones MongoDB usan `w=majority` y necesitan los dos miembros del perfil temporal para confirmar esas escrituras.
- Un borrado lógico puede replicarse. Los procedimientos de copia y restauración se conservan en [RESPALDOS.md](RESPALDOS.md).

## 2. Cómo se forma cada grupo

Es automático en el primer arranque, y no se repite si ya hay datos:
- **MongoDB:** `rs-init` inicia el Replica Set desde la instancia 0 y crea los usuarios. Detalle en [mongo/README.md](mongo/README.md).
- **MySQL:** la instancia `PRINCIPAL` crea el esquema y el usuario de replicación. Las otras arrancan vacías y copian todo el historial
  de cambios (`replica.sh`). Por eso los *binlog* no caducan: ocupan poco en esta base, pero hay que vigilar el volumen.
- **PostgreSQL:** las réplicas se clonan de `PRINCIPAL` con `pg_basebackup` (`clonar.sh`).

`PRINCIPAL` es una variable del StatefulSet y debe coincidir con el Service `mysql` o `postgres-profile`. Lo comprueba `validar_k8s.py`.

## 3. Almacenamiento

Los manifiestos usan la clase de almacenamiento predeterminada. El entorno desplegado empleó `local-path` de K3s. Los volúmenes son locales y el aprovisionador usa el disco del nodo asignado. Una solución de almacenamiento distribuido como Longhorn introduciría otra capa de replicación, con coste adicional de memoria, disco y tráfico sobre la tailnet. RabbitMQ mantiene un único volumen y constituye un caso separado.

| Volumen | Tamaño por copia | Copias en el perfil temporal | Copias en el perfil normal |
|---|---:|---:|---:|
| `mongo` y `mongo-analysis` | 10 Gi | 2 por base | 3 por base |
| `mysql` y `postgres-profile` | 5 Gi | 2 por base | 3 por base |
| `rabbitmq` | 2 Gi | 1 | 1 |
| `respaldos` (opcional, PC-A) | 20 Gi | 1 si se habilita | 1 si se habilita |

El perfil temporal reserva 62 GiB de PVC sin respaldos, 30 GiB por nodo para las bases y 2 GiB donde se programe RabbitMQ.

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

La promoción es manual y no se validó en el clúster de referencia. Antes de promover, aísle el primario anterior para impedir escrituras concurrentes, identifique la copia más adelantada por conjunto GTID o LSN aplicado, revise la pérdida de datos aceptable y confirme un respaldo recuperable. Los Services de escritura y la variable `PRINCIPAL` deben apuntar a la misma instancia después de una promoción. La reincorporación del antiguo primario requiere verificar divergencia y preparar una reinicialización controlada si corresponde. No elimine un PVC para diagnosticar replicación.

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


## Verificación de MongoDB

Desde el contexto administrativo, consulte el estado de ambas instancias de cada conjunto. La autenticación usa las variables del contenedor. La salida se limita a metadatos de sincronización.

```bash
for db in mongo mongo-analysis; do
  for i in 0 1; do
    kubectl -n insightfulgames exec "$db-$i" -c rs-init -- mongosh --quiet --nodb --eval '
      const adm = new Mongo("mongodb://127.0.0.1:27017/?directConnection=true").getDB("admin");
      adm.auth(process.env.MONGO_ROOT_USERNAME, process.env.MONGO_ROOT_PASSWORD);
      const s = adm.runCommand({replSetGetStatus: 1});
      if (!s.ok) quit(1);
      print(JSON.stringify({
        conjunto: s.set, mayoria: s.majorityVoteCount,
        miembros: s.members.map(m => ({nombre: m.name.split(".")[0], salud: m.health,
          estado: m.stateStr, optime: m.optimeDate})),
        sincronizacionInicial: !!s.initialSyncStatus, ultimoCommit: s.optimes.lastCommittedWallTime
      }));
    '
  done
done
```

Se espera un `PRIMARY` y un `SECONDARY` con `health: 1` en cada conjunto, mayoría de dos, sincronización inicial completada y optimes comparables. Un secundario en `STARTUP2` o `RECOVERING` todavía requiere comprobación. El retardo observado describe solo el instante consultado. [Resultados del despliegue](../docs/p4-readiness.md#incidente-de-replicación-mysql)
