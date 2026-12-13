# Kubernetes (K3s): manifiestos de la aplicación

Manifiestos para el clúster K3s de tres nodos del equipo, adaptados al código de `fix/estabilizacion-pre-k3s`:

- **3 réplicas:** API Gateway web, Game Logic y Botcito (juego y análisis).
- **1 réplica:** Single Player y Multiplayer. Guardan en memoria estado que no se comparte entre Pods (sección 5).
- **Propuesta sin desplegar:** MongoDB Replica Set de 3 miembros en
  [`propuestas/mongodb-replicaset/`](propuestas/mongodb-replicaset/README.md). Falta decidir entre dos y tres
  miembros (D-1 en [`docs/auditoria/decisiones-tecnicas.md`](../docs/auditoria/decisiones-tecnicas.md)).

En un K3d local de un nodo se han probado el API server (las 3 etapas), el gateway y Botcito con 3 réplicas, sus
NetworkPolicy y la recuperación al borrar un Pod del gateway o de Botcito de juego
([evidencias](../docs/evidencias/fase2-k3d/README.md)). **Game Logic, los hubs y la recuperación tras la caída de
un nodo no se han probado en ningún clúster.** No se despliegan MongoDB, RabbitMQ, el WAF, los reverse proxies, Auth, Profile/Stats,
Tutor, timeout-worker, analysis-worker, el gateway móvil ni el frontend. Ningún Service se expone fuera del
clúster.

El procedimiento operativo está en [K3S.md](K3S.md): despliegue por etapas, conexión desde PowerShell, consultas,
pruebas de conectividad y de recuperación, riesgo de duplicación y capacidad.

## 1. Archivos

| Ruta | Contenido |
|---|---|
| `kustomization.yaml` | Configuración completa; equivale a `etapas/3-hubs-websocket` |
| `comun/` | Namespace `insightfulgames` y ConfigMap `insightfulgames-origen-publico` (sección 2) |
| `transformaciones/` | Component de Kustomize: etiquetas comunes e imágenes (único sitio para cambiar registro y etiqueta) |
| `etapas/1-gateway-game-logic`, `2-botcito`, `3-hubs-websocket` | Despliegue incremental y acumulativo |
| `api-gateway-web/`, `game-logic/`, `botcito/`, `single-player/`, `multiplayer/` | ConfigMap, Deployment, Service y NetworkPolicy de cada componente; PDB solo en los replicados. Cada carpeta se renderiza sola; para aplicarla hace falta antes `comun/` |
| `secrets.example.yaml` | Claves de los Secrets, solo con marcadores `<...>`; no se aplica |
| `validar_k8s.py` | Validación estática con controles negativos |
| `propuestas/mongodb-replicaset/` | Replica Set de MongoDB (no incluido en ninguna etapa) |
| `propuestas/acceso-equipo/rbac.yaml` | Cuenta limitada al namespace para el equipo (la aplica infraestructura) |
| `pruebas/conectividad/` | Pods temporales para comprobar las NetworkPolicy |
| `pruebas/ws_origen.py`, `pruebas/recuperacion_p1.sh` | Prueba del origen WebSocket del gateway y prueba P1 (borra un solo Pod del gateway o de Botcito de juego, en el contexto indicado, con un cliente que llama al Service) |
| `PRUEBAS-3-NODOS.md` | Procedimiento de las pruebas en el clúster de tres nodos (preparado, sin ejecutar) |
| `herramientas/k3s.ps1`, `herramientas/capacidad.py` | Consultas de solo lectura y cálculo de capacidad |

Los Services conservan los nombres y puertos de Compose, así que las URLs que ya usan los componentes
(`GAME_LOGIC_URL`, `SINGLE_PLAYER_URL`, `MULTIPLAYER_URL`, `BOTCITO_URL`) no cambian:
- `api-gateway-component:8080`
- `game-logic-component:8082`
- `single-player-component:8083`
- `multiplayer-component:8084`
- `botcito-component:8086`
- `botcito-analysis-component:8091`

`validar_k8s.py` comprueba que las variables de los ConfigMaps coinciden con `compose.yaml`.

## 2. Componentes

Todas las imágenes declaran un `USER` numérico. Los seis Deployments usan `runAsNonRoot` con ese mismo UID
(10001; 1001 en el gateway), sin escalada de privilegios y con `capabilities: drop ALL`. `validar_k8s.py` lee el
UID de cada Dockerfile y lo compara.

### Replicados (gateway, Game Logic, Botcito)

- **Reparto:** 3 réplicas con `topologySpreadConstraints` (`maxSkew: 1`, `kubernetes.io/hostname`,
  `ScheduleAnyway`). Una réplica por nodo cuando es posible; si cae un nodo, se recrean en los otros dos. Al
  volver el nodo no se reequilibran solas.
- **Sondas:** `startupProbe` para el arranque, `readinessProbe` para sacar el Pod del Service y `livenessProbe`
  (más tolerante que la readiness) para reiniciarlo.
- **Actualizaciones:** `RollingUpdate` con `maxUnavailable: 0`, `preStop: sleep 5` y PDB `maxUnavailable: 1`.

**API Gateway web**
- `JWT_SECRET` viene del Secret `insightful-jwt`: el mismo de Auth y del gateway móvil.
- `/health` no consulta dependencias. Solo responde cuando el arranque ha validado `JWT_SECRET`, `JWT_ALGORITHM`
  y `WS_ALLOWED_ORIGINS`.
- `terminationGracePeriodSeconds: 45` cubre el `preStop` y la espera de sus tareas en segundo plano.

**Game Logic**
- `MONGO_URL` y `RABBITMQ_URL` vienen del Secret `game-logic-secrets`. Las 3 réplicas usan el mismo MongoDB lógico
  y no tienen volúmenes propios.
- **Dos rutas de salud:**
  - `/health` es estático y lo usan la `startupProbe` (hasta 180 s) y la liveness. Así, reiniciar el Pod no se
    toma por remedio de una base caída.
  - `/ready` hace `ping` a MongoDB y lo usa la readiness. Si MongoDB no responde, las réplicas salen del Service.
    RabbitMQ no cuenta, porque el outbox retiene los eventos.
- `MONGO_URL` debe llevar `serverSelectionTimeoutMS=5000` (`secrets.example.yaml`). Sin él, con MongoDB caído cada
  operación espera 30 s, más que el `HTTP_TIMEOUT` del gateway.
- **Apagado y memoria:**
  - Heap al 60 % del límite (460 Mi de 768 Mi).
  - `SERVER_SHUTDOWN=graceful`, con `terminationGracePeriodSeconds: 40`.

**Botcito**
- Una imagen con dos Deployments:
  - `ENGINE_ROLE=game` en el 8086, para la jugada del bot que pide el gateway;
  - `ENGINE_ROLE=analysis` en el 8091, para `analysis-worker`.
- No guarda estado entre peticiones.
- `/health` devuelve 503 si no queda ningún motor Stockfish sano.
- Solicita 256Mi: en reposo ocupa unos 240 MiB.

### Hubs WebSocket (Single Player, Multiplayer)

- **Despliegue:** 1 réplica con estrategia `Recreate`, para que nunca haya dos hubs repartiendo conexiones en una
  actualización.
- **Tolerations** `not-ready`/`unreachable` de 30 s, en lugar de 300 s, para recrear antes el Pod si cae su nodo.
  Si el nodo queda aislado pero vivo, pueden coexistir dos hubs (K3S.md, sección 9).
- **Sin PDB y sin `topologySpreadConstraints`:** con una sola réplica no aportan nada, y el PDB bloquearía el
  drenado del nodo.

**Single Player**
- `RABBITMQ_URL` viene del Secret `single-player-secrets`.
- Guarda en memoria las sesiones de `GameChannels`; la partida está en Game Logic.
- Usa Spring Boot 3.3.5, que corta las peticiones al apagarse salvo que se indique. Lleva `SERVER_SHUTDOWN=graceful`
  y `terminationGracePeriodSeconds: 40`. Heap al 60 % del límite.

**Multiplayer**
- `RABBITMQ_URL` viene del Secret `multiplayer-secrets`.
- `RECONNECT_WINDOW_SECONDS` está fijado en `"30"` (el valor por defecto del código); debe coincidir con el `.env`
  del equipo.
- Guarda en memoria las sesiones, la relación `matchId → gameId`, los eventos procesados y los temporizadores de
  reconexión (`time.AfterFunc`).
- **Recuperación de plazos (`RecoverDeadlines`):** al arrancar, pide a Game Logic las partidas en curso. Al jugador
  de turno que no esté conectado le da un plazo de reconexión completo. Solo tiene prueba unitaria.
- `terminationGracePeriodSeconds: 20` cubre sus 10 s de apagado ordenado.

### Origen público del navegador

El gateway y los dos hubs leen `WS_ALLOWED_ORIGINS` del ConfigMap `insightfulgames-origen-publico`
(`comun/origen-publico.yaml`), así que no pueden divergir. Si el gateway aceptara un origen que un hub rechaza,
el tablero se cerraría con código 4403. Vacío, cada uno se comportaría distinto:

| Componente | Si `WS_ALLOWED_ORIGINS` está vacío |
|---|---|
| Gateway | No arranca |
| Multiplayer | Acepta cualquier origen |
| Single Player | Acepta solo el propio |

El gateway se conecta a los hubs sin cabecera `Origin`, que ambos aceptan.

El valor actual, `https://localhost:8443`, es provisional hasta que se fije el dominio público (D-5). Un cambio en
el ConfigMap no reinicia los Pods: hay que hacer `rollout restart` de los tres (K3S.md, sección 5.3).

### Recursos

| Componente | En reposo (`docker stats`) | requests CPU / memoria | limits CPU / memoria |
|---|---|---|---|
| api-gateway-component | 39-42 MiB | 100m / 128Mi | 500m / 256Mi |
| game-logic-component | 323 MiB | 250m / 512Mi | 1 / 768Mi |
| single-player-component | 207 MiB | 200m / 384Mi | 1 / 640Mi |
| multiplayer-component | 4 MiB | 100m / 64Mi | 500m / 256Mi |
| botcito-component, botcito-analysis-component | 240 MiB | 250m / 256Mi | 2 / 512Mi |

La columna "en reposo" es una lectura puntual sin carga, tomada de la auditoría
([`preparacion-k3s.md`](../docs/auditoria/preparacion-k3s.md), sección 10). Los límites siguen siendo
estimaciones hasta medir con carga en el clúster (V14). Los totales por etapa, con 3 nodos y con 2
supervivientes, están en K3S.md, sección 10.

## 3. Dependencias

### Para arrancar (revisado en el código de cada componente)

| Componente | Necesita para llegar a Ready | Necesita para funcionar |
|---|---|---|
| API Gateway web | Secret `insightful-jwt` (≥ 32 bytes) y el ConfigMap del origen público | Auth, Profile, Tutor, Game Logic, Botcito y los hubs (sin ellos, sus rutas responden 503) |
| Game Logic | Secret `game-logic-secrets` y **MongoDB respondiendo** (índices al arrancar y `/ready`). RabbitMQ no bloquea | MongoDB; RabbitMQ para `game.finished` |
| Botcito | Nada externo | Nada externo |
| Single Player | Secret `single-player-secrets` y el ConfigMap del origen público. El listener de RabbitMQ reintenta (esperado, sin verificar) | Game Logic y RabbitMQ |
| Multiplayer | Secret `multiplayer-secrets` con `RABBITMQ_URL` no vacío y el ConfigMap del origen público. El consumidor y `RecoverDeadlines` reintentan cada 5 s | Game Logic y RabbitMQ |

### Secrets

Ninguno está en `kustomization.yaml`. Se crean con los valores del `.env` (comandos en K3S.md, sección 5.2). Si
falta uno, el Pod queda en `CreateContainerConfigError`.

| Secret | Claves | Lo usa |
|---|---|---|
| `insightful-jwt` | `JWT_SECRET` | gateway |
| `game-logic-secrets` | `MONGO_URL`, `RABBITMQ_URL` | Game Logic |
| `single-player-secrets` | `RABBITMQ_URL` | Single Player |
| `multiplayer-secrets` | `RABBITMQ_URL` | Multiplayer |

`.gitignore` excluye `k8s/**/secrets.yaml`, `k8s/**/*.secret.yaml` y `k8s/**/keyfile`.

### Segmentación (NetworkPolicy de entrada)

Cada servicio solo acepta, en su puerto, a quienes lo llaman en Compose. Las etiquetas `app.kubernetes.io/name`
de los componentes que se migren después deben coincidir con su nombre en Compose.

| Servicio | Llamadores permitidos |
|---|---|
| gateway web | `reverse-proxy-web` y `frontend-component` (el servidor del frontend pide datos al gateway, `API_GATEWAY_URL`) |
| Game Logic | los dos gateways, Single Player, Multiplayer, timeout-worker y analysis-worker |
| Single Player | los dos gateways |
| Multiplayer y Botcito de juego | gateway web |
| Botcito de análisis | analysis-worker |

La entrada sigue siendo cliente → WAF → reverse proxy → gateway. Mientras el WAF, el proxy y el frontend no se
migren, solo se llega al gateway con `kubectl port-forward`. Solo hay políticas de entrada; las de salida y la
denegación por defecto están pendientes (N2 en
[`riesgos-pendientes.md`](../docs/auditoria/riesgos-pendientes.md)).

### Externas e infraestructura

- MongoDB y RabbitMQ: no se despliegan aquí.
- Registro de imágenes accesible desde los 3 nodos (D-8).
- **Etiqueta de imagen (M4):** todas usan `dev`, una etiqueta que se reutiliza. Se cambiará por el commit
  (`IMAGE_TAG=$(git rev-parse --short=12 HEAD)`) cuando se fije la base (D-9). `validar_k8s.py` lo lista como
  pendiente, sin fallar.
- NetworkPolicy activa en K3s.

La lista completa de lo que debe aportar infraestructura está en K3S.md, sección 11.

### Relación con Compose

El Hot Spare de Compose (trabajo en una rama aparte) añade un gateway web de respaldo, `api-gateway-component-b`.
En Kubernetes no existe ese segundo servicio: las 3 réplicas están activas detrás del Service
`api-gateway-component`. Cuando se migre `reverse-proxy-web`, su `upstream` debe apuntar solo a ese Service (o a
uno *headless*), y cualquier IP fija de Compose tendrá que pasar a un Service.

## 4. Estado del código para la replicación

**Resuelto en `fix/estabilizacion-pre-k3s`.** Comprobado en Compose, no en Kubernetes
([`docs/estabilizacion-pre-k3s.md`](../docs/estabilizacion-pre-k3s.md)):

| Problema anterior | Corrección |
|---|---|
| Game Logic: jugadas simultáneas que se pisaban (P2) | Reemplazo condicionado a `_id` y versión |
| Game Logic: creaciones duplicadas (P3) | Índices únicos parciales `uq_matchId` y `uq_creationKey` |
| Game Logic: `FinishedEventRelay` en cada réplica (P16) | Cada evento lo reserva una instancia durante 30 s. Sigue siendo "al menos una vez" |
| Game Logic: readiness sin MongoDB (P13) | `/ready`, ya usado en la readiness |
| Imágenes con root o sin UID numérico (P11, P12) | `USER 10001:10001`, ya usado con `runAsNonRoot` |
| Hubs sin `WS_ALLOWED_ORIGINS` (P20) | Ambos lo validan; configurado desde el ConfigMap compartido |
| Multiplayer: abandonos perdidos al reiniciar (P5) | `RecoverDeadlines` al arrancar; solo prueba unitaria |

**Sigue pendiente:**
- **Single Player:** los avisos (`/internal/single-player/games/{id}/publish`) solo llegan a las sesiones del Pod
  local, y `single-player.game-finished` es una cola compartida. Para replicarlo hace falta repartir entre Pods
  (*fanout* o pub/sub) o enrutar por `gameId`.
- **Multiplayer:**
  - La presencia y los temporizadores viven en memoria, y `multiplayer.game-finished` es una cola compartida.
  - Con dos instancias se cierran partidas válidas.
  - No libera la memoria de las partidas terminadas (F2).
- **Gateway:** las `BackgroundTasks` y los WebSocket quedan atados a su Pod. Un rate limiter en memoria (como el de
  la rama `service-discovery`) multiplicaría su límite por el número de réplicas.
- **Throttling (Game Logic):** sus contadores de Resilience4j también son por réplica. La rama no está integrada.

## 5. Matriz de replicación

| Componente | Réplicas | ¿Listo? | Bloqueo técnico | Coordinación |
|---|---|---|---|---|
| API Gateway web | 3 | Sí, para HTTP | Estado por Pod (sección 4) | Infraestructura (proxy, WAF, frontend) |
| Game Logic | 3 | Sí en código; probado con 2 instancias en Compose | — | Responsable de Game Logic |
| Botcito (juego y análisis) | 3 | Sí | — | `analysis-worker` aún no migrado |
| Single Player | 1 | No | Avisos y cola por Pod | Responsable de Single Player |
| Multiplayer | 1 | No | Presencia y temporizadores en memoria | Responsable de Multiplayer |
| MongoDB | Fuera de `k8s/` | Propuesta de 3 miembros sin desplegar | Decisión D-1 (2 o 3 miembros) | Infraestructura; responsable de Game Logic (`MONGO_URL`) |
| RabbitMQ | Fuera de `k8s/` | No analizado | Punto único de fallo | Infraestructura |

**Si cae un nodo durante una partida (esperado, sin probar):**
- **Componentes replicados:** siguen atendiendo con las otras réplicas.
- **Single Player:** se recrea en otro nodo; al reconectar, el hub envía el estado de Game Logic y el gateway
  reanuda al bot. El reloj sigue corriendo mientras tanto.
- **Multiplayer:** se recrea y `RecoverDeadlines` da un plazo nuevo al jugador de turno desconectado. El plazo que
  ya llevaba corrido se pierde.
- **MongoDB (hoy, un solo proceso):** si cae su nodo, `/ready` falla en las 3 réplicas de Game Logic y ninguna
  partida puede guardar jugadas. Es la primera dependencia que hay que resolver.
