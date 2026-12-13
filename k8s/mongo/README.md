# MongoDB de Game Logic: Replica Set de 3 miembros

> **Estado: aprobado (1 primario + 2 secundarios) y preparado, sin desplegar.** Está en la etapa `1-datos`. La formación del grupo, la
> conmutación y el respaldo se han comprobado en contenedores ([DATOS.md](../DATOS.md), sección 7), no en Kubernetes.
>
> `k8s/mongo-analysis` es igual con otros nombres (Secrets `mongo-analysis-*`, usado por Tutor y Analysis Worker).

## 1. Archivos

| Archivo | Contenido |
|---|---|
| `statefulset.yaml` | StatefulSet `mongo`: 3 miembros (`mongo-0..2`) de `mongo:7` (misma versión que Compose), uno por nodo, cada uno con su propio PVC |
| `services.yaml` | Service headless `mongo-headless` (nombres DNS estables por miembro) |
| `rs-init-configmap.yaml` | Script idempotente que inicia el Replica Set `rs0` y crea los usuarios root y de Game Logic |
| `pdb.yaml` | PodDisruptionBudget `maxUnavailable: 1`: un drenado nunca deja al Replica Set sin mayoría |
| `networkpolicy.yaml` | Al puerto 27017 solo llegan Game Logic, los propios miembros y el respaldo; los miembros solo salen hacia los otros |
| `secrets.example.yaml` | Plantilla de los Secrets `mongo-credentials` y `mongo-keyfile` (solo marcadores `<...>`) |
| `kustomization.yaml` | Se puede renderizar sola: `kubectl kustomize k8s/mongo` |

## 2. Diseño

- **Un miembro por nodo.** La antiafinidad es **obligatoria** (`requiredDuringScheduling...`, `kubernetes.io/hostname`),
  no una preferencia. Si dos miembros compartieran nodo, la caída de ese nodo dejaría 1 de 3 votos y no habría
  primario. Consecuencia: con menos de 3 nodos disponibles, un miembro queda `Pending` (es lo deseado).
- **Almacenamiento independiente.** `volumeClaimTemplates` crea `data-mongo-0`, `data-mongo-1` y `data-mongo-2`
  (RWO, 10Gi, StorageClass por defecto: en K3s, `local-path`, que guarda el volumen en el disco de un nodo).
  Cada miembro conserva sus datos aunque su Pod se recree. Los PVC no se borran al borrar el StatefulSet.
- **Nombres estables.** `mongo-N.mongo-headless.insightfulgames.svc.cluster.local`. Se usan en la configuración del
  Replica Set y en la cadena de conexión. **No hay Service ClusterIP `mongo`** a propósito: el driver tiene que
  conocer los tres miembros para descubrir el primario y seguirlo cuando cambie.
- **Autenticación entre miembros con keyfile** (`--keyFile`, implica `--auth`). Un initContainer copia el Secret a un
  `emptyDir` en memoria con permisos 400, como exige `mongod`.
- **Inicio del Replica Set (`rs-init`).** Un segundo contenedor en cada Pod que solo actúa en `mongo-0`:
  1. espera a que respondan los tres miembros;
  2. si no hay Replica Set, ejecuta `replSetInitiate` (mongo-0 con prioridad 2, para que sea el primario inicial);
  3. cuando mongo-0 es primario, crea el usuario root y después el de Game Logic (`readWrite` sobre
     `MONGO_APP_DATABASE`, la misma lógica que `database/mongo/init-mongo.sh`).

  Usa la *excepción de localhost* de MongoDB: con `--keyFile` y sin usuarios, solo una conexión desde 127.0.0.1 del
  propio miembro puede iniciar el Replica Set y crear el primer usuario. Por eso va dentro del Pod y no en un Job.
  Por eso también `mongod` **no** recibe `MONGO_INITDB_ROOT_*`: la imagen crearía el root en cada miembro por
  separado, mongo-1 y mongo-2 tendrían datos y `replSetInitiate` los rechazaría. Si el Pod se reinicia, el script
  detecta que ya hay usuarios y solo comprueba el de la aplicación.
- **Sondas.** `startupProbe` y `livenessProbe` con `ping`; `readinessProbe` con `hello` (Ready solo si el miembro es
  primario o secundario). `hello` y `ping` no requieren autenticación.
- **Sin root:** usuario 999 (`mongodb` de la imagen oficial), sin escalada de privilegios ni capabilities.

## 3. Conexión de Game Logic

`MONGO_URL` (Secret `game-logic-secrets`) lleva la lista de miembros. La plantilla está en `k8s/secrets.example.yaml`.
- `replicaSet=rs0`: el driver sigue al primario tras una elección.
- `w=majority`: una escritura confirmada sobrevive a la caída del primario.
- `serverSelectionTimeoutMS=5000`: sin primario, responde con error en 5 s en lugar de 30 s, antes del límite del gateway (15 s).
- No requiere cambiar código.

## 4. Qué debería pasar si cae un nodo (hipótesis, sin probar)

| Situación | Comportamiento esperado de MongoDB / Kubernetes |
|---|---|
| Cae el nodo de un **secundario** | Quedan 2/3 votos: el primario sigue aceptando escrituras con `w=majority`. |
| Cae el nodo del **primario** | Los dos secundarios eligen un primario nuevo (en MongoDB 7 la elección suele tardar segundos; `electionTimeoutMillis` = 10 s). Las escrituras fallan o esperan durante la elección. |
| Caen dos nodos | Sin mayoría: no hay primario y Game Logic no puede escribir. Es el límite de un Replica Set de 3. |
| El Pod del nodo caído | **El StatefulSet no lo recrea solo**: un Pod de StatefulSet en un nodo `NotReady` queda en `Terminating`/`Unknown` hasta que el nodo vuelve o alguien ejecuta `kubectl delete pod mongo-N --force` (garantía de "como mucho un Pod por identidad"). Mientras, el Replica Set funciona con 2 miembros. |
| Volumen **de red** (p. ej. Longhorn, Ceph, disco del proveedor) | Tras el borrado forzado, `mongo-N` puede arrancar en otro nodo con su PVC (si la antiafinidad lo permite: con 3 nodos y uno caído, **no hay nodo libre** y queda `Pending` hasta que el nodo vuelva). |
| Volumen **local** (`local-path`, hostPath) | El PVC queda atado al nodo caído: el miembro no puede moverse. Si el nodo no vuelve, hay que borrar el PVC y dejar que el miembro haga *initial sync* desde los otros dos. |

En todos los casos la caída de **un** nodo no debería perder datos confirmados con `w=majority`. Hay que medirlo.

## 5. Verificaciones pendientes en el clúster

- Permisos del `keyfile` con `fsGroup`, y resolución DNS de los tres miembros antes de estar *Ready*.
- `rs.status()`: un primario y dos secundarios, cada uno en un nodo.
- Borrar el Pod del primario: tiempo de elección y errores vistos por Game Logic.
- Apagar un nodo y `kubectl drain`: el PDB solo desaloja un miembro a la vez.
