# Preparación técnica para K3s

Fecha: 2026-12-12. Análisis sobre el código, `compose.yaml` y `k8s/`. **No se ha aplicado nada a un clúster.**

Estados: ✅ implementado · 🟡 preparado en parte · ❌ por desarrollar. "Implementado" significa que el archivo existe y es coherente
con el código, no que esté probado en K3s.

Los valores propios de K3s (`10.43.0.10` para el DNS, `10.42.0.0/16` para los Pods) son los de una instalación por defecto y hay que
confirmarlos. Las decisiones D-n están en [decisiones-tecnicas.md](decisiones-tecnicas.md) y los pendientes en
[riesgos-pendientes.md](riesgos-pendientes.md).

> **Este análisis es anterior a los manifiestos.** Los 22 servicios ya los tienen: el estado actual está en
> [k8s/README.md](../../k8s/README.md) y en el [informe de preparación](../preparacion-fase2-k3s.md). Cambiaron después la topología de las bases
> (1 + 2, secciones 2, 9, 10 y 12) y la entrada (NodePort, sección 8). Sigue vigente el resto, en especial las lecturas en réplicas (sección 12).

## 1. Resumen

| Aspecto | Estado | Situación |
|---|---|---|
| Código de aplicación | ✅ | No requiere cambios para la migración inicial |
| Imágenes propias | 🟡 | Las 15 se construyen, sin root. Falta etiqueta inmutable y registro |
| Manifiestos | 🟡 | 6 de 22 servicios, con correcciones pendientes |
| ConfigMaps y Secrets | 🟡 | Existen para esos 6 |
| NetworkPolicies | 🟡 | Solo entrada, y solo para esos 6 |
| Borde (WAF, TLS, proxies) | 🟡 | Las imágenes admiten la configuración; faltan manifiestos, certificados y la entrada |
| Bases y RabbitMQ | ❌ | Solo hay una propuesta de MongoDB, con otra topología |
| Replicación de bases | ❌ | Diseñada en la sección 12 |
| Respaldos | ❌ | No existen |

## 2. Inventario de los 22 servicios

| # | Servicio | Puerto | Usuario | Recurso | Réplicas | Manifiesto | Qué falta |
|---|---|---|---|---|---|---|---|
| 1 | `waf-web` | 8080, 8443 | 101 | Deployment | 1 | ❌ | Todo; entrada y certificado público |
| 2 | `waf-mobile` | 8443 | 101 | Deployment | 1 | ❌ | Igual |
| 3 | `reverse-proxy-web` | 8000, 8443 | 101 | Deployment | 1 | ❌ | Todo; DNS y destinos |
| 4 | `reverse-proxy-mobile` | 8090, 8443 | 101 | Deployment | 1 | ❌ | Igual |
| 5 | `frontend-component` | 80 | 1000 | Deployment | 1 | ❌ | Todo; usar `PORT=8080` |
| 6 | `api-gateway-component` | 8080 | 1001 | Deployment | 3 | 🟡 | NetworkPolicy del frontend |
| 7 | `api-gateway-mobile` | 8090 | 10001 | Deployment | 1 | ❌ | Todo |
| 8 | `auth-component` | 8081 | 10001 | Deployment | 1 | ❌ | Todo |
| 9 | `game-logic-component` | 8082 | 10001 | Deployment | 3 | 🟡 | `/ready`, memoria, `runAsNonRoot` |
| 10 | `single-player-component` | 8083 | 10001 | Deployment `Recreate` | 1 | 🟡 | `WS_ALLOWED_ORIGINS`, memoria, `runAsNonRoot` |
| 11 | `multiplayer-component` | 8084 | 10001 | Deployment `Recreate` | 1 | 🟡 | `WS_ALLOWED_ORIGINS`, `runAsNonRoot` |
| 12 | `tutor-component` | 8085 | 10001 | Deployment | 1 | ❌ | Todo |
| 13 | `botcito-component` | 8086 | 10001 | Deployment | 3 | 🟡 | Memoria solicitada |
| 14 | `botcito-analysis-component` | 8091 | 10001 | Deployment | 3 | 🟡 | Memoria solicitada |
| 15 | `profile-stats-component` | 8087 | 10001 | Deployment | 1 | ❌ | Todo |
| 16 | `timeout-worker` | 8088 | 10001 | Deployment | 1 | ❌ | Todo; sin Service |
| 17 | `analysis-worker` | 8089 | 10001 | Deployment | 1 | ❌ | Todo; sin Service |
| 18 | `rabbitmq` | 5672 | 999 | StatefulSet | 1 | ❌ | Todo |
| 19 | `mongo` | 27017 | 999 | StatefulSet | 1 + 1 | 🟡 | Adaptar la propuesta de 3 miembros |
| 20 | `mongo-analysis` | 27017 | 999 | StatefulSet | 1 + 1 | ❌ | Igual que `mongo` |
| 21 | `mysql` | 3306 | 999 | StatefulSet | 1 + 1 | ❌ | Todo |
| 22 | `postgres-profile` | 5432 | 70 | StatefulSet | 1 + 1 | ❌ | Todo |

"1 + 1" es primario más réplica. La réplica se añade en la última etapa de datos. Los usuarios de las bases son los habituales de
cada imagen oficial y deben confirmarse al escribir el manifiesto.

## 3. Imágenes

**✅ Implementado**
- 15 imágenes propias construidas a partir de 13 Dockerfiles (los dos Botcito comparten uno y los dos proxies otro).
- Todas usan un usuario numérico distinto de root y bases fijadas por digest.
- Las 15 imágenes probadas coinciden con el código actual (`imagenes-vs-arbol.txt`).
- 7 servicios usan 5 imágenes externas, también fijadas por digest.

**❌ Falta**
- **Etiqueta inmutable:** `IMAGE_TAG=$(git rev-parse --short=12 HEAD)`. El código probado es el de `372ab21` (D-9).
- **Registro (D-8):** casi 5 GB sin descontar las capas compartidas. Si es privado, `imagePullSecrets` o `registries.yaml`.
- **Integración continua:** no hay. Para empezar basta un script: construir, etiquetar, publicar y actualizar
  `k8s/transformaciones/kustomization.yaml`, único lugar donde se definen las imágenes.

```bash
export IMAGE_TAG=$(git rev-parse --short=12 HEAD)
COMPOSE_PARALLEL_LIMIT=2 docker compose build
# después: docker tag / docker push de las 15 imágenes al registro elegido
```

Las imágenes son de la arquitectura de la máquina que construye (amd64). Si algún nodo es ARM hacen falta imágenes multiplataforma.

## 4. Manifiestos necesarios

Se mantiene la estructura de `k8s/`: una carpeta por componente, etiquetas `app.kubernetes.io/name` iguales al nombre del Service, y etapas acumulativas.

| Carpeta | Estado | Contenido |
|---|---|---|
| `comun/`, `transformaciones/` | 🟡 | Añadir las imágenes nuevas y la política de denegación por defecto |
| `api-gateway-web/`, `game-logic/`, `botcito/`, `single-player/`, `multiplayer/` | 🟡 | Correcciones M1 a M7 |
| `auth/`, `profile-stats/`, `tutor/`, `timeout-worker/`, `analysis-worker/` | ❌ | Deployment, ConfigMap, NetworkPolicy y Service (salvo los workers) |
| `api-gateway-mobile/`, `frontend/` | ❌ | Deployment, ConfigMap, Service, NetworkPolicy |
| `reverse-proxy/`, `waf/` | ❌ | Dos Deployments cada una, ConfigMap, Services, NetworkPolicy |
| `rabbitmq/`, `mongo/`, `mongo-analysis/`, `mysql/`, `postgres-profile/` | ❌ | StatefulSet, Service *headless*, ConfigMap de inicialización, NetworkPolicy, CronJob de respaldo |

**Ajustes comunes**
- `enableServiceLinks: false`. Kubernetes inyecta variables con el nombre de cada Service (`RABBITMQ_PORT=tcp://...`), que pueden
  chocar con las que leen las imágenes oficiales.
- `runAsNonRoot`, `allowPrivilegeEscalation: false` y `capabilities: drop ALL`. Ya es posible en todas las imágenes propias.
- PodDisruptionBudget solo donde hay 3 réplicas.

## 5. ConfigMaps y Secrets

| Servicio | ConfigMap | Secret |
|---|---|---|
| Gateway web ✅ | URLs internas, `JWT_ALGORITHM`, `HTTP_TIMEOUT`, `COOKIE_SECURE`, `WS_ALLOWED_ORIGINS` | `insightful-jwt` |
| Gateway móvil ❌ | URLs internas, `JWT_ALGORITHM`, `HTTP_TIMEOUT` | `insightful-jwt` |
| Auth ❌ | `SERVER_PORT`, `SPRING_DATASOURCE_URL`, `OUTBOX_RELAY_INTERVAL_MS` | `insightful-jwt`; usuario y clave de MySQL, `RABBITMQ_URL` |
| Game Logic 🟡 | `SERVER_PORT`, `JAVA_TOOL_OPTIONS` | `MONGO_URL`, `RABBITMQ_URL` |
| Single Player 🟡 | `GAME_LOGIC_URL`, **`WS_ALLOWED_ORIGINS`**, **`SERVER_SHUTDOWN`** | `RABBITMQ_URL` |
| Multiplayer 🟡 | `GAME_LOGIC_URL`, `RECONNECT_WINDOW_SECONDS`, **`WS_ALLOWED_ORIGINS`** | `RABBITMQ_URL` |
| Tutor ❌ | `ENGINE_VERSION`, `ANALYSIS_*`, `LLM_PROVIDER`, `MONGO_ANALYSIS_DATABASE` | `MONGO_ANALYSIS_URL`, `RABBITMQ_URL` |
| Analysis Worker ❌ | `GAME_LOGIC_URL`, `BOTCITO_ANALYSIS_URL`, `ANALYSIS_*`, `POLL_INTERVAL_SECONDS` | `MONGO_ANALYSIS_URL`, `RABBITMQ_URL` |
| Profile ❌ | `SERVER_PORT`, `POSTGRES_URL` | Usuario y clave de PostgreSQL, `RABBITMQ_URL` |
| Timeout Worker ❌ | `GAME_LOGIC_URL`, `TIMEOUT_*` | — |
| Botcito ×2 ✅ | `ENGINE_*` | — |
| Frontend ❌ | `API_GATEWAY_URL`, `PORT=8080` | — |
| Proxies ❌ | `DNS_RESOLVER`, `*_UPSTREAM`, `PUBLIC_HTTPS_PORT`, `HSTS_MAX_AGE`, `real-ip.conf` | `tls.crt` y `tls.key` internos |
| WAF ❌ | Las variables de Compose y la CA interna (`ca.crt`, pública) | `tls.crt` y `tls.key` públicos |
| Bases y RabbitMQ ❌ | Scripts de `database/` | Credenciales de administración y de aplicación |

- **En negrita,** lo que falta en ConfigMaps que ya existen. En Multiplayer, sin `WS_ALLOWED_ORIGINS` se acepta **cualquier** origen
  (`http.go:165`); en Single Player, solo el propio.
- `RECONNECT_WINDOW_SECONDS`, `HTTP_TIMEOUT` y `WS_ALLOWED_ORIGINS` del repositorio coinciden con el `.env` actual. El `.env` usa
  `LOG_LEVEL=DEBUG`; en K3s debe ser `INFO`.
- `WS_ALLOWED_ORIGINS` cambiará con el dominio público (D-5). Debe ser idéntico en el gateway y los dos hubs, o el tablero se cierra con código 4403.
- Los Secrets se crean con `kubectl`, nunca en Git. Un cambio en un ConfigMap no reinicia los Pods: usar `configMapGenerator` o `rollout restart`.

## 6. Services y DNS interno

✅ Los nombres y puertos de Compose se conservan, así que **no cambia ninguna URL de la aplicación**.

- Service normal para todo lo que recibe llamadas. Timeout Worker y Analysis Worker no necesitan.
- `frontend-component`: puerto 80 hacia el 8080 del contenedor. Evita depender de que el nodo permita puertos bajos sin root.
- Bases: un Service `mongo`, `mongo-analysis`, `mysql` y `postgres-profile` que apunte **solo al primario**, más uno *headless* para
  la replicación. MongoDB, en cambio, se conecta con la lista de miembros y `replicaSet`.
- Los WebSocket no necesitan afinidad de sesión: cada hub tiene una réplica y el gateway no comparte estado entre conexiones.

## 7. NetworkPolicies

En Compose, `private_api` y `private_back` son redes `internal`: **los servicios internos tampoco pueden salir a Internet**. Las políticas
actuales solo limitan la entrada, así que hoy no se conservaría esa parte.

**❌ Base:** denegar toda entrada y salida en el namespace, y permitir DNS (UDP y TCP 53 hacia `kube-system`).

**Matriz de conexiones** (de ella salen las reglas de entrada y de salida):

| Destino | Puerto del Pod | Orígenes | Estado |
|---|---|---|---|
| `waf-web` / `waf-mobile` | 8080, 8443 / 8443 | Exterior | ❌ |
| `reverse-proxy-web` | 8443 | `waf-web` | ❌ |
| `reverse-proxy-mobile` | 8443 | `waf-mobile` | ❌ |
| `frontend-component` | 8080 | `reverse-proxy-web` | ❌ |
| `api-gateway-component` | 8080 | `reverse-proxy-web`, **`frontend-component`** | 🟡 Falta el frontend |
| `api-gateway-mobile` | 8090 | `reverse-proxy-mobile` | ❌ |
| `auth-component`, `profile-stats-component`, `tutor-component` | 8081, 8087, 8085 | Los dos gateways | ❌ |
| `game-logic-component` | 8082 | Los dos gateways, los dos hubs, los dos workers | ✅ |
| `single-player-component` | 8083 | Los dos gateways | ✅ |
| `multiplayer-component`, `botcito-component` | 8084, 8086 | Gateway web | ✅ |
| `botcito-analysis-component` | 8091 | `analysis-worker` | ✅ |
| `rabbitmq` | 5672 | Auth, Game Logic, los dos hubs, Tutor, Profile, Analysis Worker | ❌ |
| `mongo` | 27017 | Game Logic y sus miembros | 🟡 En la propuesta |
| `mongo-analysis` | 27017 | Tutor, Analysis Worker y sus miembros | ❌ |
| `mysql` | 3306 | Auth y su réplica | ❌ |
| `postgres-profile` | 5432 | Profile y su réplica | ❌ |

Los CronJob de respaldo también necesitan permiso hacia su base. Esta matriz es **más estricta** que Compose, donde todos los
servicios de `private_back` se ven entre sí.

**Son obligatorias:** Game Logic, los hubs, Tutor y Profile confían en la cabecera `X-User-Id` sin autenticar al que llama.

## 8. WAF, TLS y reverse proxies

```
cliente ─TLS público─► WAF ─TLS interno, verificado─► reverse proxy ─HTTP─► frontend / gateways
```

### WAF
- 🟡 La imagen se configura con variables y sirve sin cambios. Conservar `ALLOWED_METHODS`, que difiere entre web y móvil.
- `BACKEND=https://reverse-proxy-web:8443` debe quedar con el **nombre corto**: Nginx verifica que coincida con el certificado, emitido solo para `reverse-proxy-web`.
- Resuelve ese nombre al arrancar, así que el Service del proxy debe existir antes.
- Sonda: `/healthz` por HTTPS en el 8443.

### Resolución DNS en los proxies
- ✅ `DNS_RESOLVER` y los destinos ya son variables (P6). Se comprobó con Nginx real y un DNS simulado, no con CoreDNS.
- ❌ Valores para K3s. Nginx no aplica los dominios de búsqueda, así que necesita nombres completos:

```
DNS_RESOLVER=10.43.0.10
WEB_GATEWAY_UPSTREAM=api-gateway-component.insightfulgames.svc.cluster.local:8080
FRONTEND_UPSTREAM=frontend-component.insightfulgames.svc.cluster.local:80
MOBILE_GATEWAY_UPSTREAM=api-gateway-mobile.insightfulgames.svc.cluster.local:8090
```

### Certificados
| Certificado | Situación | Para K3s |
|---|---|---|
| Interno de cada proxy | Válido para su nombre; vence el 2028-01-13 | ✅ Sirve; pasar a Secret |
| CA interna | Vence el 2036-12-09 | ✅ Solo `ca.crt` como ConfigMap. `ca.key` nunca va al clúster |
| Público | Autofirmado; `localhost`, `127.0.0.1`, `::1`, `10.0.2.2` | ❌ Emitir otro para el nombre real (D-5) |

Nginx corre con el usuario 101: los Secrets necesitan `fsGroup: 101` para que pueda leer la clave. Los proxies generan su configuración al
arrancar, así que con `readOnlyRootFilesystem` harían falta volúmenes temporales.

### IP real del cliente
La IP atraviesa dos saltos, y el límite de 10 peticiones por segundo en login depende de ella:
1. **Cliente → WAF.** Con un Service `LoadBalancer`, por defecto el WAF puede ver la IP de un nodo. ❌ Usar `externalTrafficPolicy: Local`
   y comprobar que ServiceLB la respeta. Alternativa: WAF con `hostPort`.
2. **WAF → proxy.** El WAF envía `X-Real-IP`, y el proxy solo lo acepta de `10.20.1.13` y `10.20.1.14`, las IP fijas de Compose
   (`backend/waf/real-ip.conf`). ❌ En K3s, otro `real-ip.conf` montado desde un ConfigMap:

```nginx
set_real_ip_from 10.42.0.0/16;   # rango de Pods; seguro solo si la NetworkPolicy deja entrar únicamente al WAF
real_ip_header X-Real-IP;
```

**Si falla,** todos los usuarios comparten un cupo y un pico de accesos bloquea los inicios de sesión.

✅ Las demás cabeceras no cambian: `Host`, `X-Forwarded-*`, y `X-User-Id` vaciada en el borde.

## 9. Almacenamiento

| Volumen | Uso actual | Propuesto | Volúmenes |
|---|---|---|---|
| `mongo` | 317 MB | 10 Gi | 1 + 1 |
| `mongo-analysis` | 317 MB | 10 Gi | 1 + 1 |
| `mysql` | 219 MB | 5 Gi | 1 + 1 |
| `postgres-profile` | 49 MB | 5 Gi | 1 + 1 |
| `rabbitmq` | 0,3 MB | 2 Gi | 1 |

Total: 32 Gi sin réplicas y 62 Gi con ellas, más los respaldos. El uso actual es casi todo espacio que las bases reservan al crearse.

- ❌ `volumeClaimTemplates` con `ReadWriteOnce`. K3s trae `local-path`: no limita el tamaño y ata el volumen al nodo (D-6).
- Primario y réplica en nodos distintos, con antiafinidad obligatoria.
- RabbitMQ guarda sus datos según el nombre del nodo. Un StatefulSet lo mantiene estable (`rabbitmq-0`).
- Los scripts de inicialización **solo se ejecutan con el volumen vacío**.

## 10. Recursos y capacidad

Los límites actuales de `k8s/` son estimaciones. La columna "en reposo" es una lectura puntual de `docker stats`, sin carga.

| Servicio | En reposo | Solicitud CPU / memoria | Límite CPU / memoria |
|---|---|---|---|
| Game Logic | 323 MiB | 250m / 512Mi | 1 / 768Mi |
| Auth | 431 MiB | 250m / 512Mi | 1 / 768Mi |
| Profile | 398 MiB | 250m / 512Mi | 1 / 768Mi |
| Single Player | 207 MiB | 200m / 384Mi | 1 / 640Mi |
| Timeout Worker | 214 MiB | 100m / 256Mi | 500m / 512Mi |
| Botcito, cada rol | 240 MiB | 250m / **256Mi** | 2 / 512Mi |
| Gateways | 39-42 MiB | 100m / 128Mi | 500m / 256Mi |
| Tutor, Analysis Worker | 49-55 MiB | 100m / 96Mi | 500m / 256Mi |
| Multiplayer | 4 MiB | 100m / 64Mi | 500m / 256Mi |
| Frontend | 45 MiB | 100m / 128Mi | 500m / 256Mi |
| WAF, cada uno | 54-59 MiB | 100m / 128Mi | 500m / 512Mi |
| Reverse proxy, cada uno | 6 MiB | 50m / 32Mi | 250m / 128Mi |
| RabbitMQ | 142 MiB | 200m / 256Mi | 1 / 1Gi |
| MongoDB, cada miembro | 81 MiB | 250m / 512Mi | 1 / 1Gi |
| MySQL, cada miembro | 436 MiB | 250m / 768Mi | 1 / 1,5Gi |
| PostgreSQL, cada miembro | 45 MiB | 100m / 256Mi | 500m / 512Mi |

**Memoria de Java.** Los manifiestos dan el 75 % del límite al *heap*. En Game Logic son 576 Mi, y quedan 192 Mi para todo lo demás de la
JVM, que suele necesitar más. Bajar a `MaxRAMPercentage=60` (M5). MongoDB necesita también una caché acotada (`--wiredTigerCacheSizeGB`).

**Total solicitado**

| | Pods | CPU | Memoria |
|---|---|---|---|
| Aplicación y borde | 25 | 4,15 | 5,8 Gi |
| Bases y RabbitMQ sin réplicas | 5 | 1,05 | 2,3 Gi |
| Réplicas de las cuatro bases | 4 | 0,85 | 2,0 Gi |
| **Total** | **34** | **6,05** | **10,1 Gi** |

Capacidad, reservando 400m y 900 Mi por nodo para el sistema. Es una suma global: no tiene en cuenta el reparto exacto por nodo.

| Nodos | 3 nodos, sin réplicas | 3 nodos, con réplicas | 2 supervivientes, con réplicas |
|---|---|---|---|
| 2 CPU / 4 u 8 GiB | No cabe (CPU) | No cabe | No cabe |
| 4 CPU / 4 GiB | Cabe, justo | No cabe (memoria) | No cabe |
| **4 CPU / 8 GiB** | Cabe | Cabe | Cabe |

**Mínimo recomendado: 3 nodos de 4 CPU y 8 GiB.**

## 11. Sondas

| Servicio | startup y liveness | readiness | Estado |
|---|---|---|---|
| Game Logic | `/health` | **`/ready`** | 🟡 La readiness usa `/health` |
| Auth, Profile | `/health` | `/ready` | ❌ Rutas listas, sin manifiesto |
| Gateways, hubs, frontend | `/health` | `/health` | 🟡 |
| Botcito | `/health` | `/health` (503 sin motores) | ✅ |
| **Tutor, Analysis Worker** | **Conexión TCP** | `/health` | ❌ |
| Timeout Worker | `/health` (refleja el ciclo de trabajo) | `/health` | ❌ |
| Proxies | `/health` en 8000 u 8090 | Igual | ❌ |
| WAF | `/healthz` en 8443, HTTPS | Igual | ❌ |
| RabbitMQ | `rabbitmq-diagnostics ping`, con tiempo ≥ 10 s | `check_port_connectivity` | ❌ |
| Bases | Comandos de los healthcheck de Compose | Igual; en MongoDB, `hello` | ❌ |

- **En Tutor y Analysis Worker `/health` depende de MongoDB.** Como liveness provocaría reinicios en cadena cuando cae la base.
- Auth tardó 39 s en arrancar. Los servicios Java necesitan una `startupProbe` de hasta 180 s.
- **Si MySQL no está, Auth termina y reinicia.** En Docker se recuperó unos 8 s después de volver MySQL, tras 5 reinicios. Kubernetes
  espera cada vez más entre reinicios, hasta 5 minutos: conviene un `initContainer` que espere a la base. Lo mismo para Profile y Game Logic.

## 12. Bases de datos: migración y replicación

❌ Nada implementado. Se hace en dos pasos: **primero una instancia de cada base; después, la réplica.** Así los problemas de la aplicación en K3s
no se mezclan con los de replicación.

### Paso 1: una instancia
1. StatefulSet, Service, Secret y ConfigMap con los scripts de `database/`.
2. **MongoDB arranca ya como Replica Set de un miembro** (`replicaSet=rs0` en la URL). Añadir el segundo no exigirá cambiar la aplicación.
3. Si se conservan datos (D-7), con la aplicación detenida: `mongodump`/`mongorestore`, `mysqldump`, `pg_dump`. Antes, comprobar que no hay
   `matchId` ni `creationKey` duplicados: Game Logic no arrancaría.
4. Respaldo programado y **una restauración probada** antes de seguir.

### Paso 2: réplica

| | MongoDB y MongoDB Analysis | MySQL | PostgreSQL |
|---|---|---|---|
| Mecanismo | Replica Set | Asíncrona con GTID | Streaming físico |
| Segundo miembro | `votes: 0`, `priority: 0` (D-1) | `read_only` y `super_read_only` | `pg_basebackup` y `standby.signal` |
| Credenciales | `keyfile` | Usuario de replicación | Usuario y `pg_hba.conf` |
| Si cae el primario | Reconfigurar a mano | Promover y cambiar el Service | `pg_promote()` y cambiar el Service |
| Pérdida posible | Lo no replicado | Lo no replicado | Lo no replicado |
| Conexión de la aplicación | Lista de miembros y `replicaSet` | Service del primario | Service del primario |

La propuesta de `k8s/propuestas/mongodb-replicaset/` es para **tres** miembros. Para dos hay que cambiar el número de réplicas, la lista de
miembros en `rs-init.js` y los votos. Se pueden reutilizar el `keyfile`, la creación de usuarios y las sondas.

**`w=majority` con un solo miembro con voto** solo garantiza que el primario guardó el dato, no que llegó a la réplica. Es coherente con la
topología acordada, pero no debe presentarse como protección ante la pérdida del primario.

### Lecturas en la réplica (cambio de código, no necesario para migrar)

| Servicio | Puede leer de la réplica | Debe leer del primario |
|---|---|---|
| Game Logic | Historial por usuario (`MatchController.java:128`) | Lectura de partida por id, `matchId` o `creationKey`, vencidas, activas y relay |
| Tutor | Análisis terminados | Crear y consultar el estado |
| Analysis Worker | Nada | Todo |
| Profile | `getProfile` y `getStats` | Eventos y borrado |
| Auth | Nada recomendable | Registro, **login** y outbox |

**Cuidado con un atajo habitual:** enviar a la réplica todo lo marcado `@Transactional(readOnly = true)`. En Auth incluiría el login
(`AuthService.java:70`), y quien acaba de registrarse recibiría un 401.

## 13. Dependencias

| Servicio | Para arrancar | Para funcionar |
|---|---|---|
| Auth | MySQL con `users` creada | RabbitMQ (el outbox retiene) |
| Profile | PostgreSQL con sus tablas | RabbitMQ |
| Game Logic | MongoDB | RabbitMQ (el outbox retiene) |
| Tutor | — (reintenta MongoDB) | MongoDB Analysis, RabbitMQ |
| Analysis Worker | — | MongoDB Analysis, RabbitMQ, Game Logic, Botcito Analysis |
| Botcito ×2 | — | — |
| Hubs | Su configuración | Game Logic, RabbitMQ |
| Timeout Worker | Su configuración | Game Logic |
| Gateways | `JWT_SECRET` y su configuración | Los servicios que llaman |
| Frontend | `API_GATEWAY_URL` | Gateway web |
| Proxies | Certificados | Frontend y gateways |
| WAF | Certificados y el Service de su proxy | Su proxy |

En K3s no existe `depends_on`. El orden solo importa en el primer despliegue; después, cada servicio debe tolerar que falte otro.

## 14. Orden recomendado

Las etapas actuales de `k8s/etapas/` empiezan por el gateway y Game Logic, sin incluir las bases. Habría que **reordenarlas** así:

| Etapa | Qué | Para avanzar |
|---|---|---|
| **0. Base** | Namespace, Secrets, políticas por defecto, registro | Un Pod descarga una imagen; la política bloquea lo prohibido y deja pasar DNS |
| **1. Datos** | RabbitMQ y las cuatro bases, una instancia | Reinicio sin pérdida y respaldo restaurado |
| **2. Dominio** | Auth, Profile, Botcito ×2, Game Logic (1 réplica), Tutor | `/ready` correcto; registro crea perfil |
| **3. Hubs y workers** | Single Player, Multiplayer, Timeout Worker, Analysis Worker | Todas las colas con consumidor; una partida vence por reloj |
| **4. Gateways y frontend** | Los dos gateways (1 réplica) y el frontend | Partidas completas por `port-forward` |
| **5. Borde** | Proxies, WAF, certificados, entrada | Canal seguro, IP real y WebSocket desde fuera |
| **6. Réplicas de aplicación** | Botcito, después Game Logic y gateway web, a 3 | Sin errores al actualizar un componente |
| **7. Réplicas de bases** | PostgreSQL, MySQL, MongoDB Analysis, MongoDB | Réplica al día y promoción documentada |

- **Cada etapa termina con todo funcionando** y se puede retirar sin afectar a la anterior.
- **Game Logic y el gateway empiezan con 1 réplica** para separar los fallos de configuración de los de concurrencia.
- **MongoDB va el último** porque es la base cuyo fallo detiene las partidas.

## 15. Cambios de código y configuración

| Cambio | Tipo | ¿Necesario para migrar? |
|---|---|---|
| Ninguno en la aplicación | Código | — |
| Correcciones M1 a M8 y `SERVER_SHUTDOWN` | Configuración | Sí |
| `real-ip.conf` para K3s | Configuración | Sí |
| `serverSelectionTimeoutMS=5000` en `MONGO_URL` | Configuración | Recomendado: hoy espera 30 s, más que el límite del gateway (15 s) |
| Separar lecturas y escrituras | Código | No |
| Escalar los hubs | Código | No |
| Liberar memoria en Multiplayer | Código | No |
