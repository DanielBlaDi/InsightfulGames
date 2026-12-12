# Propuesta: MongoDB de Game Logic como Replica Set de 3 miembros

> **Estado: propuesta sin desplegar y sin probar.** No está en `k8s/kustomization.yaml`, así que `kubectl apply -k k8s/`
> no la aplica. Solo se ha validado de forma estática (`k8s/validar_k8s.py`, bloque "Mongo RS", y
> `kubectl kustomize`). Nada de lo que sigue sobre la recuperación tras fallos está demostrado hasta probarlo en el
> clúster K3s del equipo.
>
> **Decisión pendiente (D-1 en `docs/auditoria/decisiones-tecnicas.md`):** el equipo acordó primario + secundario,
> y esta propuesta usa tres miembros. Con dos, el secundario debe ir sin voto (`votes: 0`, `priority: 0`):
> hay que cambiar `replicas`, la lista de miembros de `rs-init.js` y los votos. El `keyfile`, la creación de usuarios
> y las sondas se reutilizan. Hasta decidirlo no se adapta ni se despliega.

## 1. Archivos

| Archivo | Contenido |
|---|---|
| `statefulset.yaml` | StatefulSet `mongo`: 3 miembros (`mongo-0..2`) de `mongo:7` (misma versión que Compose), uno por nodo, cada uno con su propio PVC |
| `services.yaml` | Service headless `mongo-headless` (nombres DNS estables por miembro) |
| `rs-init-configmap.yaml` | Script idempotente que inicia el Replica Set `rs0` y crea los usuarios root y de Game Logic |
| `pdb.yaml` | PodDisruptionBudget `maxUnavailable: 1`: un drenado nunca deja al Replica Set sin mayoría |
| `networkpolicy.yaml` | Al puerto 27017 solo llegan Game Logic y los propios miembros |
| `secrets.example.yaml` | Plantilla de los Secrets `mongo-credentials` y `mongo-keyfile` (solo marcadores `<...>`) |
| `kustomization.yaml` | Para revisar la propuesta: `kubectl kustomize k8s/propuestas/mongodb-replicaset` |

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

## 3. Cambio necesario en Game Logic (solo configuración)

El Secret `game-logic-secrets` pasaría a tener la lista de miembros:

```
mongodb://<usuario>:<clave>@mongo-0.mongo-headless:27017,mongo-1.mongo-headless:27017,mongo-2.mongo-headless:27017/<base>?replicaSet=rs0&authSource=<base>&w=majority&retryWrites=true
```

- `replicaSet=rs0`: el driver sigue al primario tras una elección.
- `w=majority`: una escritura confirmada sobrevive a la caída del primario (con `w=1` se podría perder una jugada
  confirmada al cliente pero no replicada).
- `retryWrites=true` (por defecto en drivers modernos): reintenta **una vez** una escritura que coincidió con una
  elección. No resuelve los problemas de concurrencia de Game Logic descritos en `k8s/README.md` (`@Version`).
- No requiere cambiar código. El responsable de Game Logic debe confirmar el comportamiento de los timeouts de su
  driver durante una elección (por defecto `serverSelectionTimeoutMS` = 30 s).

Además, la NetworkPolicy `game-logic` no necesita cambios (la salida no está restringida).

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

## 5. Migración desde el MongoDB actual (un solo nodo)

1. Ventana de mantenimiento: parar las escrituras (Game Logic a 0 réplicas).
2. `mongodump` de la base de Game Logic desde el MongoDB actual.
3. Crear los Secrets y aplicar la propuesta; esperar a que rs-init termine (`kubectl logs mongo-0 -c rs-init`).
4. `mongorestore` contra el primario (cadena con `replicaSet=rs0`).
5. Cambiar `MONGO_URL` en `game-logic-secrets` y volver a escalar Game Logic.
6. Mantener el volumen antiguo hasta verificar la migración.

## 6. Secrets

```bash
openssl rand -base64 756 > keyfile          # fuera del repositorio
kubectl -n insightfulgames create secret generic mongo-keyfile --from-file=keyfile=./keyfile
kubectl -n insightfulgames create secret generic mongo-credentials \
  --from-literal=MONGO_ROOT_USERNAME='<...>' --from-literal=MONGO_ROOT_PASSWORD='<...>' \
  --from-literal=MONGO_APP_DATABASE='<...>' --from-literal=MONGO_APP_USERNAME='<...>' \
  --from-literal=MONGO_APP_PASSWORD='<...>'
```

Los valores son los de `MONGO_ROOT_*`, `MONGO_DATABASE`, `MONGO_USER` y `MONGO_PASSWORD` del `.env`. No se suben
al repositorio: `.gitignore` excluye `k8s/**/secrets.yaml`, `k8s/**/*.secret.yaml` y `k8s/**/keyfile`, pero lo
más seguro es generar el `keyfile` fuera del repositorio y borrarlo tras crear el Secret.

## 7. Qué debe decidir o proporcionar infraestructura

- **StorageClass** (`storageClassName`): de red o local, con o sin `WaitForFirstConsumer`, y tamaño (10Gi es un
  valor inicial). Cambia la recuperación descrita en la sección 4.
- **3 nodos programables** para la antiafinidad obligatoria (si el plano de control tiene *taint*, no cuenta).
- **CNI con NetworkPolicy**, para que `networkpolicy.yaml` se aplique de verdad.
- **Copias de seguridad** (`mongodump` programado o snapshots de volumen): un Replica Set replica también los
  borrados accidentales; no es una copia de seguridad.
- Si se prefiere un **operador** (MongoDB Community Operator, Percona) en lugar de StatefulSet propio.

## 8. Verificaciones pendientes en el clúster

- Que `rs-init` complete en un clúster real: excepción de localhost tras `replSetInitiate`, permisos del keyfile
  con `fsGroup`, resolución DNS de los tres miembros antes de estar *Ready* (`publishNotReadyAddresses`).
- `rs.status()`: un primario y dos secundarios, cada uno en un nodo distinto (`kubectl get pods -o wide`).
- Borrar el Pod del primario: tiempo de elección y errores vistos por Game Logic.
- Apagar un nodo: comportamiento de la sección 4 con la StorageClass elegida.
- `kubectl drain` de un nodo: el PDB solo desaloja un miembro a la vez.
- Reinicio de los tres Pods: el Replica Set vuelve sin repetir la inicialización.
