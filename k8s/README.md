# Kubernetes (K3s): manifiestos de la aplicación

Manifiestos para el clúster K3s de tres nodos del equipo:

- **3 réplicas:** API Gateway web, Game Logic y Botcito (juego y análisis).
- **1 réplica:** Single Player y Multiplayer. Guardan en memoria estado que no se comparte entre Pods (sección 5).
- **Propuesta sin desplegar:** MongoDB Replica Set de 3 miembros en
  [`propuestas/mongodb-replicaset/`](propuestas/mongodb-replicaset/README.md).

Solo se han validado de forma estática. **Ni las réplicas ni la recuperación tras la caída de un nodo se han
probado en un clúster.** No se despliegan MongoDB, RabbitMQ, el WAF, los reverse proxies, Auth, Profile/Stats,
Tutor, timeout-worker, analysis-worker, el gateway móvil ni el frontend. Ningún Service se expone fuera del
clúster.

El procedimiento operativo está en [K3S.md](K3S.md): despliegue por etapas, conexión desde PowerShell, consultas,
pruebas de conectividad y de recuperación, riesgo de duplicación y capacidad.

## 1. Archivos

| Ruta | Contenido |
|---|---|
| `kustomization.yaml` | Configuración completa; equivale a `etapas/3-hubs-websocket` |
| `comun/` | Namespace `insightfulgames` |
| `transformaciones/` | Component de Kustomize: etiquetas comunes e imágenes (único sitio para cambiar el registro) |
| `etapas/1-gateway-game-logic`, `2-botcito`, `3-hubs-websocket` | Despliegue incremental y acumulativo |
| `api-gateway-web/`, `game-logic/`, `botcito/`, `single-player/`, `multiplayer/` | ConfigMap, Deployment, Service y NetworkPolicy de cada componente; PDB solo en los replicados. Cada carpeta se puede aplicar sola |
| `secrets.example.yaml` | Claves de los Secrets, solo con marcadores `<...>`; no se aplica |
| `validar_k8s.py` | Validación estática con controles negativos |
| `propuestas/mongodb-replicaset/` | Replica Set de MongoDB (no incluido en ninguna etapa) |
| `propuestas/acceso-equipo/rbac.yaml` | Cuenta limitada al namespace para el equipo (la aplica infraestructura) |
| `pruebas/conectividad/` | Pods temporales para comprobar las NetworkPolicy |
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
- Se ejecuta con uid 1001, sin escalada de privilegios ni capabilities.
- `terminationGracePeriodSeconds: 45` cubre el `preStop` y la espera de sus tareas en segundo plano.

**Game Logic**
- `MONGO_URL` y `RABBITMQ_URL` vienen del Secret `game-logic-secrets`. Las 3 réplicas usan el mismo MongoDB lógico
  y no tienen volúmenes propios.
- `/health` es estático (no hay Actuator). Al arrancar necesita MongoDB para crear índices, pero una caída
  posterior de MongoDB no lo saca del Service.
- El heap está limitado al 75 % del límite de memoria. La `startupProbe` da hasta 180 s.

**Botcito**
- Una imagen con dos Deployments:
  - `ENGINE_ROLE=game` en el 8086, para la jugada del bot que pide el gateway;
  - `ENGINE_ROLE=analysis` en el 8091, para `analysis-worker`.
- No guarda estado entre peticiones.
- `/health` devuelve 503 si no queda ningún motor Stockfish sano.
- Se ejecuta con uid 10001.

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
- La imagen se ejecuta como root.

**Multiplayer**
- `RABBITMQ_URL` viene del Secret `multiplayer-secrets`.
- `RECONNECT_WINDOW_SECONDS` está fijado en `"30"` (el valor por defecto del código); debe coincidir con el `.env`
  del equipo.
- Guarda en memoria las sesiones, la relación `matchId → gameId`, los eventos procesados y los temporizadores de
  reconexión (`time.AfterFunc`).
- `terminationGracePeriodSeconds: 20` cubre sus 10 s de apagado ordenado.
- No usa `runAsNonRoot`: el usuario de la imagen no tiene UID numérico.

### Recursos (valores iniciales, sin medir)

| Componente | requests CPU / memoria | limits CPU / memoria |
|---|---|---|
| api-gateway-component | 100m / 128Mi | 500m / 256Mi |
| game-logic-component | 250m / 512Mi | 1 / 768Mi |
| single-player-component | 200m / 384Mi | 1 / 640Mi |
| multiplayer-component | 100m / 64Mi | 500m / 256Mi |
| botcito-component, botcito-analysis-component | 250m / 192Mi | 2 / 512Mi |

Los totales por etapa, con 3 nodos y con 2 supervivientes, están en K3S.md, sección 10.

## 3. Dependencias

### Para arrancar (revisado en el código de cada componente)

| Componente | Necesita para llegar a Ready | Necesita para funcionar |
|---|---|---|
| API Gateway web | Secret `insightful-jwt` (≥ 32 bytes) | Auth, Profile, Tutor, Game Logic, Botcito y los hubs (sin ellos, sus rutas responden 503) |
| Game Logic | Secret `game-logic-secrets` y **MongoDB alcanzable** (índices al arrancar). RabbitMQ no bloquea el arranque | MongoDB; RabbitMQ para `game.finished` |
| Botcito | Nada externo | Nada externo |
| Single Player | Secret `single-player-secrets`. El listener de RabbitMQ reintenta (esperado, sin verificar) | Game Logic y RabbitMQ |
| Multiplayer | Secret `multiplayer-secrets` con `RABBITMQ_URL` no vacío. El consumidor reintenta cada 5 s | Game Logic y RabbitMQ |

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
| gateway web | `reverse-proxy-web` |
| Game Logic | los dos gateways, Single Player, Multiplayer, timeout-worker y analysis-worker |
| Single Player | los dos gateways |
| Multiplayer y Botcito de juego | gateway web |
| Botcito de análisis | analysis-worker |

La entrada sigue siendo cliente → WAF → reverse proxy → gateway. Mientras el WAF y el proxy no se migren, solo
se llega al gateway con `kubectl port-forward`.

### Externas e infraestructura

- MongoDB y RabbitMQ: no se despliegan aquí.
- Registro de imágenes accesible desde los 3 nodos.
- NetworkPolicy activa en K3s.

La lista completa de lo que debe aportar infraestructura está en K3S.md, sección 11.

### Relación con Compose

El Hot Spare de Compose (trabajo en una rama aparte) añade un gateway web de respaldo, `api-gateway-component-b`.
En Kubernetes no existe ese segundo servicio: las 3 réplicas están activas detrás del Service
`api-gateway-component`. Cuando se migre `reverse-proxy-web`, su `upstream` debe apuntar solo a ese Service (o a
uno *headless*), y cualquier IP fija de Compose tendrá que pasar a un Service.

## 4. Pendientes de código (otros responsables)

**Game Logic**
1. Las actualizaciones usan `expectedVersion` con "leer, comparar y guardar", sin `@Version` ni actualización
   condicional. Con varias réplicas (y sin los `GameLocks` por Pod del gateway), dos jugadas pueden pisarse.
2. `creationKey` y `matchId` tienen índice parcial **no único**: dos reintentos simultáneos pueden crear dos
   partidas.
3. `FinishedEventRelay` (`@Scheduled`) corre en cada réplica y puede publicar `game.finished` duplicados.
   Profile/Stats deduplica; falta confirmarlo en Single Player y Multiplayer.
4. La readiness no comprueba MongoDB.
5. La imagen se ejecuta como root.

**Single Player:** los avisos (`/internal/single-player/games/{id}/publish`) solo llegan a las sesiones del Pod
local, y `single-player.game-finished` es una cola compartida. Para replicarlo hace falta repartir entre Pods
(*fanout* o pub/sub) o enrutar por `gameId`.

**Multiplayer:**
- La presencia y los temporizadores de reconexión están en memoria. Hace falta un almacén compartido o un dueño
  por partida.
- Para que un abandono se aplique aunque caiga el Pod, el plazo de reconexión debe persistirse.
- `multiplayer.game-finished` es una cola compartida.
- La imagen necesita un UID numérico.
- `WS_ALLOWED_ORIGINS` está vacío, lo que el código interpreta como "cualquier origen".

**Gateway:**
- Las `BackgroundTasks` y los WebSocket quedan atados a su Pod.
- Un rate limiter en memoria (como el de la rama `service-discovery`) multiplicaría su límite por el número de
  réplicas.

**Throttling (Game Logic):** sus contadores de Resilience4j también son por réplica.

## 5. Matriz de replicación

| Componente | Réplicas | ¿Listo? | Bloqueo técnico | Coordinación |
|---|---|---|---|---|
| API Gateway web | 3 | Sí, para HTTP | Estado por Pod (sección 4) | Load Balancer / rate limiting; infraestructura (proxy, WAF) |
| Game Logic | 3 | Con riesgos | Puntos 1 a 4 de Game Logic | Responsable de Game Logic |
| Botcito (juego y análisis) | 3 | Sí | — | `analysis-worker` aún no migrado |
| Single Player | 1 | No | Avisos y cola por Pod | Responsable de Single Player |
| Multiplayer | 1 | No | Presencia y temporizadores en memoria | Responsable de Multiplayer; timeout-worker / Game Logic |
| MongoDB | Fuera de `k8s/` | Propuesta de Replica Set sin desplegar | Inicialización nunca ejecutada | Infraestructura; responsable de Game Logic (`MONGO_URL`) |
| RabbitMQ | Fuera de `k8s/` | No analizado | Punto único de fallo | Infraestructura |

**Si cae un nodo durante una partida (esperado, sin probar):**
- **Componentes replicados:** siguen atendiendo con las otras réplicas.
- **Single Player:** se recrea en otro nodo; al reconectar, el hub envía el estado de Game Logic y el gateway
  reanuda al bot. El reloj sigue corriendo mientras tanto.
- **Multiplayer:** se recrea igual, pero los abandonos pendientes se pierden.
- **MongoDB (hoy, un solo proceso):** si cae su nodo, ninguna partida puede guardar jugadas. Es la primera
  dependencia que hay que resolver.
