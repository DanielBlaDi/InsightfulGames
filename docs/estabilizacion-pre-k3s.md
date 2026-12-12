# Estabilización previa a K3s (fase 1)

Fecha: 2026-12-12. Rama `fix/estabilizacion-pre-k3s`, a partir de `00bb5f7`. No incluye ninguna migración a K3s.

## Estado

- P1, P2 y P3 corregidos y probados con MongoDB real y dos instancias de Game Logic.
- **Falta la validación con Docker Compose.** El equipo usado no tiene Docker: no se construyó ninguna imagen ni se
  arrancaron los 22 servicios. La fase 1 no debe darse por cerrada hasta hacerlo (ver "Validación pendiente").

## Cambios por problema

| Problema | Solución | Evidencia |
|---|---|---|
| P1 Partidas en curso con el reloj vencido | Game Logic decide el motivo por el estado: en espera `expired`, en curso `timeout`. El worker espacia los reintentos de una partida rechazada (2, 4… 64 ciclos) | `ExpirationMongoTest` (falla en el código original), `TimeoutServiceTest`, escenario integrado |
| P2 Concurrencia | Toda escritura es un reemplazo condicionado a `_id` + `version`, con relectura y revalidación (10 intentos) | `ConcurrentWritesMongoTest` (6 de 6 fallan en el original); 30 de 30 jugadas simultáneas en dos instancias con un solo ganador |
| P3 Creación idempotente | Índices únicos parciales `uq_matchId` y `uq_creationKey` | `UniqueCreationMongoTest`; 12 creaciones simultáneas, 1 partida |
| P5 Abandono tras reiniciar Multiplayer | Al arrancar consulta las partidas activas y rearma los plazos | `recovery_test.go`; escenario con SIGKILL |
| P6 DNS de Docker en Nginx | `DNS_RESOLVER` y destinos por variable, con los valores de Compose por defecto | Nginx 1.24 real con un DNS `*.svc.cluster.local` simulado |
| P8 Credenciales en logs | Formateador que oculta credenciales en Tutor y Analysis Worker | `test_events.py` |
| P11, P12 Usuario no root | `USER` numérico en los cinco servicios Java, Multiplayer, gateways y frontend | **Solo revisado; falta construir** |
| P13 Salud | `/ready` en Game Logic, Auth y Profile (503 sin su base). `/health` sigue indicando solo que el proceso vive | Pruebas unitarias; en Game Logic, con MongoDB detenido |
| P14 Reencolado inmediato | Un error inesperado pasa por `.wait` y, agotados los intentos, por `.dlq` | Pruebas con RabbitMQ real |
| P15 Tutor con Mongo lento | Reintenta los índices en segundo plano | `test_health.py` |
| P16 Eventos duplicados | El relay reserva cada evento de forma atómica (30 s) | 49 partidas, 49 mensajes con dos instancias y un corte de RabbitMQ |
| P19 Señales | `exec uvicorn` en Tutor y Analysis Worker | Comprobado con `sh`; **falta en el contenedor** |
| P20 Orígenes WS | Single Player y Multiplayer validan `WS_ALLOWED_ORIGINS` | Prueba de rechazo en Single Player |
| Imágenes | Externas fijadas por versión y digest; propias con `IMAGE_TAG` (`dev` por defecto) | `docker compose config` |

## Comportamientos que conviene conocer

- **P16 es "al menos una vez", no "exactamente una".** Si una instancia muere entre publicar y confirmar, el evento se
  repite. Profile lo descarta por `eventId`; Single Player y Multiplayer repiten el mismo final sin otro efecto (con
  prueba en ambos).
- **P5:** cada reinicio concede la ventana de reconexión completa. Quien nunca abrió el WebSocket también puede perder
  por abandono tras un reinicio. Si alguien se desconecta fuera de su turno, no hay plazo hasta que vence el reloj
  (ya era así).
- **P3:** si la base ya tiene duplicados, Game Logic no arranca y lista los `gameId`; no borra nada. Para volver a una
  versión anterior hay que eliminar antes `uq_matchId` y `uq_creationKey`.
- **RabbitMQ caído** no afecta a `/ready`: las partidas siguen y el evento sale cuando vuelve.
- **MongoDB colgado** (sin cerrar conexiones): `/ready` puede agotar el tiempo en vez de dar 503. La sonda falla igual.
- `side` ausente o inválido en una rendición ahora da 400 antes de comprobar si la partida existe.

## Pruebas ejecutadas

| Conjunto | Antes | Después |
|---|---|---|
| Game Logic (MongoDB real) | 55 correctas | 67 correctas |
| timeout-worker | — | 14 correctas |
| Multiplayer (Go) | correctas | correctas, también `go vet` y `-race` en `service` |
| Single Player | — | 33 correctas |
| Auth | — | 17 correctas |
| Profile | 13 errores de 21 | 23 correctas |
| Tutor | 63 errores, 4 correctas | 72 correctas |
| Analysis Worker | 97 correctas, 9 omitidas | 109 correctas, 0 omitidas (MongoDB y RabbitMQ reales) |
| Gateway web | 367 de 368 | 368 correctas (ver nota) |
| Gateway móvil | 138 correctas, 10 omitidas | igual |
| Validador de proxy y WAF | no arrancaba en Linux | 85 de 85 |
| Validador de K8s | 193 de 193 | **191 de 193** (ver abajo) |
| Escenario integrado | — | 18 de 18 |

- **Escenario integrado:** procesos reales sin contenedores: gateway web, dos Game Logic, Single Player, Multiplayer,
  timeout-worker, MongoDB 7.0.14 y RabbitMQ 3.12.1 (Compose usa 3.13). No participaron Auth, Profile, Tutor, Botcito,
  el frontend, los proxies ni el WAF.
- **Gateway web:** algunas ejecuciones dan 1 o 2 fallos en pruebas con límite de 5 s, también con el código original. La
  máquina virtual se congela hasta 60 s; un proceso testigo registró pausas que coinciden con esos fallos. Con uvicorn
  real se entregaron 1000 de 1000 jugadas.
- **Errores de las propias pruebas, corregidos:** Profile (H2 no reconoce `TIMESTAMPTZ`), Tutor (parámetro eliminado),
  integración del Analysis Worker (cliente equivocado y recuento en caché) y ruta `Backend/` en el validador del proxy.
- **No ejecutado:** pruebas del frontend (no hay Node) y las 10 omitidas del gateway móvil.

## Validación pendiente con Docker

Requiere Docker con Compose v2, unos 5 GB de RAM libres, `.env` y certificados (ver `deployment.md`).

1. `docker compose build` y `docker compose up -d`; los 22 servicios sanos.
2. `docker compose exec <servicio> id -u` distinto de 0 en los Java y Multiplayer.
3. Registro, inicio de sesión, partida local, contra el bot y multijugador, análisis del tutor y perfil, en web y móvil.
4. Orígenes ajenos rechazados y reglas del WAF activas.
5. `docker compose stop tutor-component analysis-worker`: terminan sin esperar los 10 s ni salir con 137.
6. `docker compose stop mysql` (y `postgres`): Auth y Profile pasan a no sanos y se recuperan al volver.
7. `docker compose restart` completo sin pérdida de datos ni mensajes en las `.dlq`.

Si ya existe un volumen de MongoDB, comprobar antes que no haya `matchId` ni `creationKey` repetidos.

## Correcciones para los manifiestos de K3s (no aplicadas)

- ConfigMap de Single Player y Multiplayer: falta `WS_ALLOWED_ORIGINS`. Son los 2 fallos del validador, y se deben a
  este cambio. Sin la variable, los hubs solo aceptan al gateway, que no envía `Origin`.
- `game-logic`: la `readinessProbe` debe usar `/ready`; `startup` y `liveness` siguen en `/health`.
- P9: la NetworkPolicy del gateway web debe admitir también `frontend-component` (SSR) en el puerto 8080.
- P10: `game-logic` ya declara 3 réplicas. Mantener en 1 hasta cerrar la validación con Docker.
- Imágenes: sustituir `:dev` por el tag del commit.
- P6: `DNS_RESOLVER` con la IP de CoreDNS y destinos con nombre completo (`<servicio>.<namespace>.svc.cluster.local:<puerto>`).
- P7: el WAF confía en las IP fijas de Compose (`backend/waf/real-ip.conf`). En K3s hay que montar otro fichero con el
  rango de Pods del proxy y conservar la IP de origen (`externalTrafficPolicy: Local`).
- P20: las llamadas internas no llevan autenticación; hoy las protege la red. Hasta tener un token o mTLS, las
  NetworkPolicy son obligatorias.

**Solo comprobable en K3s:** NetworkPolicy, IP real tras el Service, CoreDNS, `runAsNonRoot`, sondas y reparto entre réplicas.

## Bases de datos

No se cambió la topología. Situación del esquema:

| Base | Quién crea el esquema | Riesgo |
|---|---|---|
| MySQL (Auth) | `users`: script de primer arranque; `outbox_events`: Auth al iniciar | Con un volumen existente el script no se repite |
| PostgreSQL (Profile) | Todo en el script de primer arranque; Hibernate solo valida | Igual; un cambio de esquema exige migración manual |
| MongoDB y MongoDB Analysis | Usuario por script; índices por Game Logic y Tutor | Los índices solo pueden crearse en el primario |

Para separar lecturas y escrituras más adelante:

- **MongoDB:** URI con `replicaSet` y `w=majority`. Las lecturas previas a una escritura, por `matchId` o `creationKey` y
  las del relay deben ir al primario; solo historiales y listados admiten `secondaryPreferred`.
- **MongoDB Analysis:** la toma de trabajos del worker, siempre al primario; la consulta de análisis terminados puede ir a la réplica.
- **MySQL y PostgreSQL:** hoy hay un único `DataSource`. Hace falta otro de solo lectura y marcar las consultas con
  `@Transactional(readOnly = true)`. El inicio de sesión, el outbox y `processed_events` deben usar el primario.
- Con primario y una réplica **no hay conmutación automática**; en MongoDB, dos miembros no bastan para elegir primario.
- Conviene adoptar una herramienta de migraciones (Flyway) antes de replicar.

## Réplicas previstas

Gateway web, Game Logic, Botcito de juego y Botcito de análisis: 3. Single Player y Multiplayer: 1, porque guardan las
sesiones en memoria. El resto, sin cambios.

## Otros pendientes

- `WAITING_TIMEOUT_MINUTES` es obligatoria en `.env`, pero Game Logic no la lee: la espera está fija en 2 minutos.
- El gateway móvil y los hubs conservan un `/health` estático: depender de otros servicios provocaría caídas en cadena.
