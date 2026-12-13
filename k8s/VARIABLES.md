# Variables de entorno: del `.env` a ConfigMaps y Secrets

Inventario de las 49 variables del `.env` y su destino. No contiene ningún valor secreto. `validar_k8s.py` comprueba que cada contenedor
recibe todas las variables que tiene en `compose.yaml`.

## 1. Variables sensibles → Secrets

| Variable del `.env` | Secret (clave, si cambia) | Quién la usa |
|---|---|---|
| `JWT_SECRET` | `insightful-jwt` | Auth y los dos gateways. **Debe ser la misma** en los tres |
| `MYSQL_USER`, `MYSQL_PASSWORD` | `mysql-credentials`; `auth-secrets` (`SPRING_DATASOURCE_USERNAME`, `SPRING_DATASOURCE_PASSWORD`) | MySQL; Auth |
| `MYSQL_ROOT_PASSWORD` | `mysql-credentials` | MySQL y su respaldo |
| `MONGO_USER`, `MONGO_PASSWORD` | `mongo-credentials` (`MONGO_APP_USERNAME`, `MONGO_APP_PASSWORD`); `game-logic-secrets` (en `MONGO_URL`) | MongoDB; Game Logic |
| `MONGO_ANALYSIS_USER`, `MONGO_ANALYSIS_PASSWORD` | `mongo-analysis-credentials` (igual); `tutor-secrets` y `analysis-worker-secrets` (en `MONGO_ANALYSIS_URL`) | MongoDB Analysis; Tutor y Analysis Worker |
| `MONGO_ROOT_USERNAME`, `MONGO_ROOT_PASSWORD` | `mongo-credentials` y `mongo-analysis-credentials` | Inicialización y respaldo de los dos MongoDB |
| `POSTGRES_USER`, `POSTGRES_PASSWORD` | `postgres-profile-credentials`; `profile-stats-secrets` | PostgreSQL y su respaldo; Profile |
| `RABBITMQ_DEFAULT_USER`, `RABBITMQ_DEFAULT_PASS` | `rabbitmq-credentials`; en `RABBITMQ_URL` dentro del Secret de cada servicio | RabbitMQ; Auth, Game Logic, los dos hubs, Tutor, Profile y Analysis Worker |

**Nuevas** (no existen en Compose):

| Variable | Secret | Uso |
|---|---|---|
| `MYSQL_REPLICATION_USER`, `MYSQL_REPLICATION_PASSWORD` | `mysql-credentials` | Réplicas de MySQL |
| `POSTGRES_REPLICATION_USER`, `POSTGRES_REPLICATION_PASSWORD` | `postgres-profile-credentials` | Réplicas de PostgreSQL |
| — (se genera al azar) | `mongo-keyfile`, `mongo-analysis-keyfile` | Autenticación entre miembros de MongoDB |

Los certificados y el Secret `dockerhub` se crean aparte: [ACCESO.md](ACCESO.md) e [IMAGENES.md](IMAGENES.md).

## 2. Variables no sensibles

| Variable | Valor en Compose | En K3s | Dónde |
|---|---|---|---|
| `MYSQL_DATABASE` | `insightful_auth` | Igual | `mysql/statefulset.yaml`; dentro de `SPRING_DATASOURCE_URL` en `auth-config` |
| `POSTGRES_DB` | `insightful_profile` | Igual | `postgres-profile/statefulset.yaml`; dentro de `POSTGRES_URL` en `profile-stats-config` |
| `MONGO_DATABASE` | `insightful_games` | Igual | Secrets `mongo-credentials` y `game-logic-secrets` (va en la URL) |
| `MONGO_ANALYSIS_DATABASE` | `insightful_analysis` | Igual | `tutor-config`, `analysis-worker-config`, y en los Secrets de las URL |
| `JWT_ALGORITHM` | `HS256` | Igual | `api-gateway-web-config`, `api-gateway-mobile-config` |
| `HTTP_TIMEOUT` | `15` | Igual | Los dos gateways y `tutor-config` (el Tutor no la usa, F10) |
| `COOKIE_SECURE` | `true` | Igual | `api-gateway-web-config` |
| `OUTBOX_RELAY_INTERVAL_MS` | `2000` | Igual | `auth-config` |
| `WAITING_TIMEOUT_MINUTES` | `2` | Igual | `game-logic-config` (sin uso en el código, F10) |
| `RECONNECT_WINDOW_SECONDS` | `30` | Igual | `multiplayer-config` |
| `ENGINE_VERSION`, `LLM_PROVIDER` | `stockfish-15.1`, `mock` | Igual | `tutor-config` |
| `ANALYSIS_DEPTH_DEFAULT`, `ANALYSIS_MAX_REACTIVATIONS` | `15`, `3` | Igual | `tutor-config` |
| `ANALYSIS_DEPTH_MAX` | `18` | Igual | `tutor-config`, `analysis-worker-config`, `botcito-analysis-config`. **Debe ser la misma** en los tres |
| `ANALYSIS_MAX_RETRIES`, `ANALYSIS_INACCURACY_CP`, `ANALYSIS_MISTAKE_CP`, `ANALYSIS_BLUNDER_CP` | `5`, `50`, `100`, `300` | Igual | `analysis-worker-config` |
| `POLL_INTERVAL_SECONDS`, `ANALYSIS_STALE_MINUTES` | `5`, `5` | Igual | `analysis-worker-config` |
| `TIMEOUT_POLL_INTERVAL_SECONDS`, `TIMEOUT_BATCH_LIMIT` | `1`, `100` | Igual | `timeout-worker-config` |
| `HSTS_MAX_AGE` | `0` | Igual | Los dos `reverse-proxy-*-config` |
| `LOG_LEVEL` | `DEBUG` | **`INFO`** | ConfigMap de cada servicio que la usa |
| `WS_ALLOWED_ORIGINS` | `https://localhost:8443` | **`https://<PENDIENTE_NOMBRE_MAGICDNS_PC_A>:30443`** | `insightfulgames-acceso`, común al gateway web y los hubs |
| `FRONTEND_HTTPS_PORT` | `8443` | **NodePort `30443`** | `waf/services.yaml`, `SSL_REDIRECT_PORT`, `PUBLIC_HTTPS_PORT` |
| `MOBILE_HTTPS_PORT` | `8444` | **NodePort `30444`** | `waf/services.yaml`, `SSL_REDIRECT_PORT` |
| `FRONTEND_PORT` | `80` | **NodePort `30080`** | `waf/services.yaml` |
| `EDGE_TLS_DIR` | Carpeta de certificados | Secret `waf-tls` | [ACCESO.md](ACCESO.md#certificados-y-orígenes) |
| `INTERNAL_WEB_TLS_DIR`, `INTERNAL_MOBILE_TLS_DIR` | Carpetas de certificados | Secrets `reverse-proxy-web-tls`, `reverse-proxy-mobile-tls` | Igual |
| `INTERNAL_CA_CERT` | `ca.crt` | ConfigMap `ca-interna` | Igual |
| `WEB_TLS_DIR`, `MOBILE_TLS_DIR` | `./certs` | **No se migran** | `compose.yaml` no las usa |

Las variables con valor fijo en `compose.yaml` (puertos, `*_URL`, `ENGINE_ROLE`, opciones del WAF) están en el ConfigMap de su servicio con
el mismo nombre y valor. Los Services conservan los nombres de Compose, así que **no cambia ninguna URL entre servicios**, salvo las de MongoDB.

**Valores que cambian o se añaden:**

| Variable | Valor | Motivo |
|---|---|---|
| `MONGO_URL`, `MONGO_ANALYSIS_URL` | Tres miembros, `replicaSet=rs0`, `w=majority`, `serverSelectionTimeoutMS=5000` | El driver sigue al primario y responde antes que el límite del gateway (15 s) |
| `DNS_RESOLVER`, `*_UPSTREAM` | `10.43.0.10` y nombres completos | Nginx necesita el DNS del clúster y no aplica dominios de búsqueda |
| `PORT` del frontend | `8080` | No es root. El Service sigue en el 80 |
| `JAVA_TOOL_OPTIONS` | `MaxRAMPercentage=60` | Deja margen para la memoria que no es *heap* |
| `SERVER_SHUTDOWN` de Single Player | `graceful` | Termina las peticiones en curso al apagarse |

## 3. Crear los Secrets

**1. Definir las credenciales de replicación** en `.env.k3s`, junto al `.env`. Use letras, números y guion bajo. Para una instalación nueva, el bloque genera las contraseñas sin mostrarlas y conserva cualquier archivo existente.
```bash
(
  set -o noclobber
  umask 077
  {
    printf '%s\n' 'MYSQL_REPLICATION_USER=ig_mysql_repl' 'POSTGRES_REPLICATION_USER=ig_pg_repl'
    printf 'MYSQL_REPLICATION_PASSWORD=%s\n' "$(openssl rand -hex 16)"
    printf 'POSTGRES_REPLICATION_PASSWORD=%s\n' "$(openssl rand -hex 24)"
  } > .env.k3s
)
```

MySQL admite un máximo de 32 caracteres para la contraseña de replicación. Para rotarla en un clúster existente, actualiza la
cuenta en el principal, la clave correspondiente de `mysql-credentials` y `.env.k3s`. Las réplicas leen el Secret al iniciar;
los canales ya configurados también guardan su contraseña en MySQL y se deben actualizar durante la rotación.

**2. Comprobar, sin contactar el clúster.** Dice qué Secrets crearía y qué falta, sin mostrar valores:
```bash
python k8s/herramientas/crear_secrets.py --env .env --env .env.k3s
```

**3. ⚠ Crearlos,** después de la etapa 0 y antes de la 1:
```bash
python3 -B k8s/herramientas/crear_secrets.py --env .env --env .env.k3s \
  --aplicar --contexto "$(kubectl config current-context)"
```
Los valores van por la entrada estándar de `kubectl create`: no pasan por el disco, ni por la lista de procesos, ni por el historial. Si un Secret ya
existe, falla y no lo toca.

**4. Guardar una copia** del `.env` y de `.env.k3s` fuera de los nodos.

### Qué hay que saber
- **Un Secret no está cifrado** en el almacén de K3s: quien tenga el disco de PC-A o permisos de administrador puede leerlo. K3s puede cifrarlos con
  `secrets-encryption: true`, que es más fácil de activar al instalar. No está en la plantilla porque nadie lo ha aprobado.
- **Cambiar un Secret o un ConfigMap no reinicia los Pods:** hace falta `kubectl rollout restart`.
- **Cambiar la contraseña de una base en el Secret no la cambia en la base.** Las imágenes solo la leen al crearla.
- **Evolución posible:** SOPS con age, para guardar los Secrets cifrados en Git. No está introducido.
