# Estado en memoria y escalabilidad horizontal

Fecha: 2026-12-12. Rama `fix/estabilizacion-pre-k3s` (código en `372ab21`).

Basado en el código y en las pruebas de la fase 1 con **dos instancias** en contenedores
([evidencias](../evidencias/fase1-compose/README.md), `escala.json`). No se probaron tres instancias de ningún servicio ni
nada en Kubernetes. **[P]** = observado en una prueba; **[C]** = leído en el código; **[I]** = inferencia.

## 1. Conclusión

- **Single Player y Multiplayer deben tener exactamente una instancia.** Con dos se pierden avisos y, en Multiplayer, se
  cierran por abandono partidas con los dos jugadores conectados **[P]**.
- **Los demás servicios de aplicación no tienen estado en memoria que impida replicarlos.** Su estado está en las bases de
  datos o es una optimización local.
- **La estabilización resolvió la concurrencia de Game Logic y el abandono tras reiniciar Multiplayer.** No resolvió, ni
  pretendía resolver, el reparto de avisos entre instancias de los hubs.

| Servicio | Estado en memoria que importa | Réplicas viables hoy | Objetivo | ¿Coinciden? |
|---|---|---|---|---|
| API Gateway web | Locks por partida, tareas en curso, WebSocket | Más de 1; probado con 2 | 3 | Sí, con reservas (3.3) |
| Game Logic | Ninguno | Más de 1; probado con 2 | 3 | Sí, con reservas (3.4) |
| Botcito | Procesos Stockfish | Más de 1; probado con 2 | 3 | Sí |
| Botcito Analysis | Procesos Stockfish | Más de 1; misma imagen, **sin prueba propia** | 3 | Sí, por código |
| **Single Player** | Sesiones WebSocket y última versión enviada | **1** | 1 | Sí |
| **Multiplayer** | Sesiones, presencia, plazos y eventos vistos | **1** | 1 | Sí |
| API Gateway móvil | Locks por partida | 1 acordada; más de 1 posible por código | 1 | Sí |
| Auth | Lock local del relay | 1 acordada; probado con 2 | 1 | Sí |
| Profile/Stats | Ninguno | 1 acordada; probado con 2 | 1 | Sí |
| Tutor | Conexión a RabbitMQ | 1 acordada; probado con 2 | 1 | Sí |
| Analysis Worker | Un análisis a la vez | 1 acordada; probado con 2 | 1 | Sí |
| Timeout Worker | Partidas rechazadas y su espera | 1 acordada; probado con 2 | 1 | Sí |
| Frontend | Ninguno | 1 acordada; más de 1 por código | 1 | Sí |
| Reverse proxies | Cupo de login por IP, sesiones TLS | 1 acordada | 1 | Sí |
| WAF | Sesiones TLS | 1 acordada | 1 | Sí |

## 2. Respuestas directas

| Pregunta | Respuesta |
|---|---|
| ¿Dónde está la partida? | Siempre en MongoDB, a través de Game Logic. Ningún reinicio pierde jugadas confirmadas **[C]**; tras una caída de MongoDB se conservaron **[P]** |
| ¿Qué se pierde al reiniciar? | Conexiones WebSocket, plazos de reconexión (se rearman), avisos en vuelo, locks y colas de mensajes por conexión |
| ¿Qué habría que compartir entre réplicas? | Solo lo de los hubs: avisos (`publish`), presencia de jugadores y plazos de abandono |
| ¿Quién gestiona los WebSocket? | Cliente ↔ gateway web ↔ hub. El gateway abre una conexión al hub por cada cliente; ambas mueren si cae cualquiera de los dos |
| ¿Quién controla los temporizadores? | El reloj de la partida, Game Logic y Timeout Worker (persistido). El plazo de reconexión, solo la memoria de Multiplayer |
| ¿Pueden dos instancias procesar lo mismo? | Sí. En Game Logic, Analysis Worker y Profile la base decide un único ganador. En los hubs, no |

## 3. Detalle por servicio

### 3.1 Multiplayer

**Estado actual** (`internal/service/service.go`, `internal/realtime/hub.go`)

| Dato | Dónde | Al reiniciar |
|---|---|---|
| Conexiones por partida y usuario | `hub.go:48` | Se cortan. El navegador reintenta hasta 8 veces con espera creciente (`matchSession.ts:132,148`) |
| Último estado de cada partida | `service.go:37` | Se relee de Game Logic |
| Relación `matchId` → `gameId` | `service.go:38` | Se relee de Game Logic |
| Plazo de reconexión de cada jugador | `service.go:46-47`, `time.AfterFunc` en `:210` | Se rearma con un plazo completo (`RecoverDeadlines`, `:219`) |
| Eventos `game.finished` ya vistos | `service.go:39` | Se olvida; repetir el final solo reenvía el mismo aviso |

**Evidencia con dos instancias**
- **[P]** Partida sin jugadas recientes y los dos jugadores conectados a la instancia 1: al arrancar la 2 termina por
  `abandonment` (`escala-4.log`, sin pausas de la VM). La 2 consulta las partidas activas, no ve conectado al jugador de
  turno y le arma el plazo.
- **[P]** Una partida con una jugada cada 5 s sobrevivió, porque el turno cambia antes de vencer el plazo **[I]**.
- **[P]** Quien se cae de la instancia 1 y reconecta en la 2 pierde por abandono (`escala-1.log`): la 1 no sabe que volvió.
- **[P]** Una jugada publicada en la instancia 1 no llega al rival conectado a la 2 (espera de 8 s).
- **[P]** `game.finished` llegó a la instancia del cliente en 5 de 10 casos: ambas consumen la cola
  `multiplayer.game-finished` (`rabbitmq.go:19`) y RabbitMQ entrega cada mensaje a una sola.

**Qué resolvió la estabilización:** el abandono pendiente ya no se pierde al reiniciar (P5), con pruebas unitarias en
`recovery_test.go`. La prueba con el contenedor (grupo `multiplayer`) **no se ejecutó**.

**Problemas pendientes**
1. **Dos instancias a la vez cierran partidas válidas**, aunque sea por poco tiempo. En K3s puede ocurrir si un nodo queda
   aislado con su contenedor vivo: ver la decisión D-3 de [decisiones-tecnicas.md](decisiones-tecnicas.md).
2. **La memoria crece sin límite.** No hay ningún borrado en `sessions`, `matchToGame` ni `processedEvent` **[C]**. Son
   entradas pequeñas (el proceso ocupa 4 MiB tras las pruebas), pero con el límite de 256 MiB acabaría en `OOMKilled`.
3. Cada reinicio concede un plazo completo nuevo, y quien se desconecta fuera de su turno no tiene plazo.

**Cambios necesarios para escalarlo:** sección 4.

**Réplicas viables: 1**, con estrategia `Recreate`.

### 3.2 Single Player

**Estado actual** (`websocket/GameChannels.java`)

| Dato | Dónde | Al reiniciar |
|---|---|---|
| Sesiones WebSocket por partida | `:23` | Se cortan; al reconectar se envía el estado completo |
| Última versión enviada por partida | `:25`, solo con sesiones abiertas | Se olvida sin consecuencias |

No tiene temporizadores ni ejecuta jugadas: solo reenvía lo que publica el gateway. El turno pendiente del bot lo retoma el
gateway cuando el cliente vuelve a conectarse (`api-gateway/main.py:633`).

**Evidencia con dos instancias**
- **[P]** Un aviso publicado en la instancia 1 no llega al cliente de la 2 (espera de 8 s).
- **[P]** `game.finished` llegó al cliente correcto en 5 de 10 casos, por la cola compartida `single-player.game-finished`.
  Una pausa de 30 s coincidió con el final de este grupo, pero el reparto a medias es el comportamiento normal de RabbitMQ.

**Problemas pendientes:** con dos instancias el jugador vería el tablero detenido hasta recargar. La partida no se daña.
**No hay riesgo de abandonos incorrectos**, así que es más fácil de escalar que Multiplayer.

Además, usa Spring Boot 3.3.5, que por defecto no espera a las peticiones en curso al apagarse **[C]**. Basta con
`SERVER_SHUTDOWN=graceful` en la configuración.

**Réplicas viables: 1.**

### 3.3 API Gateway web

**Estado actual** (`gateway-shared/orchestration/context.py`)
- **Locks por partida (`:19`):** ordenan "jugada → aviso" dentro de un proceso. La garantía real es `expectedVersion` en
  Game Logic, y los hubs descartan los avisos con una versión anterior (`service.go:117`, `GameChannels.java:52`).
- **Tareas en segundo plano (`:37`):** terminan una jugada aunque el cliente se vaya. Al apagar espera hasta 2 × `HTTP_TIMEOUT` (30 s).
- **Cola por WebSocket (`ws_session.py:143`)** y la propia conexión.

**Evidencia:** con dos gateways y un solo hub llegaron 16 de 16 jugadas entre rivales en gateways distintos **[P]**. De 10
pares de jugadas simultáneas, siempre se aplicó una sola; una pausa de 25 s coincidió con esta segunda comprobación **[P]**.

**Problemas pendientes**
- Si cae un Pod, sus WebSocket se cortan y el cliente debe reconectar. No se probó.
- Si un jugador reconecta por otra réplica mientras la primera espera al bot, ambas pueden pedir la jugada. Game Logic
  acepta una y la otra envía al cliente un aviso de error sin consecuencias **[I]**.
- Los locks de partidas que no terminan a través del gateway no se liberan hasta reiniciar **[C]**. Es un consumo menor.

**Cambios necesarios:** ninguno de código para 3 réplicas. `terminationGracePeriodSeconds: 45` ya cubre el apagado.

**Réplicas viables: 3 por diseño**; demostrado con 2.

### 3.4 Game Logic

**Estado actual:** no guarda partidas en memoria. El relay de `game.finished` se ejecuta en cada instancia
(`FinishedEventRelay.java:48`) y reserva cada evento en MongoDB durante 30 s.

**Evidencia con dos instancias (sin pausas de la VM)**
- **[P]** 30 partidas con 8 jugadas simultáneas cada una: un solo ganador en las 30.
- **[P]** 12 creaciones simultáneas con la misma clave, 5 veces: una partida cada vez.
- **[P]** 10 pares de rendiciones simultáneas: se acepta una, y las estadísticas cuentan 10.

**Qué resolvió la estabilización:** P2 (escrituras condicionadas, `MatchWritesImpl.java:22`), P3 (índices únicos,
`UniqueMatchIndexes.java`) y P16 (reserva de eventos). **Antes de estos cambios no era replicable.**

**Problemas pendientes**
- El evento se entrega "al menos una vez". Los tres consumidores lo toleran.
- Cada consulta de partidas vencidas carga en memoria todas las activas (`MatchController.java:417,430`), y Timeout Worker la
  hace cada segundo. Escala con el número de partidas, no con las réplicas.
- Un límite de jugadas en memoria, como el de la rama `Throttling`, se multiplicaría por el número de réplicas.

**Réplicas viables: 3 por diseño**; demostrado con 2. La garantía está en la base, no en el número de instancias.

### 3.5 Botcito y Botcito Analysis

**Estado actual:** un grupo de 2 procesos Stockfish por instancia (`main.py:172`). No guarda nada entre peticiones. Si los
dos están ocupados responde 503 `ENGINE_BUSY` (`:243`), sin cola.

**Evidencia:** dos instancias de Botcito respondieron indistintamente **[P]**. Botcito Analysis usa la misma imagen y el
mismo código, pero no se probó por separado.

**Problemas pendientes:** el Service reparte sin saber qué instancia está libre, así que puede haber 503 con motores libres en otra
réplica **[I]**. Tres réplicas dan 6 jugadas simultáneas por rol.

**Réplicas viables: 3.**

### 3.6 Auth

**Estado actual:** un lock local (`OutboxRelay.java:27`) evita dos pasadas simultáneas en la misma instancia, no entre instancias.

**Evidencia con dos instancias:** 60 registros, 60 perfiles y ningún evento perdido **[P]**. Los dos relays publicaron
duplicados: 63 mensajes para 60 eventos en una ejecución sin pausas, y 90 en otra con una pausa de 21 s.

**Pendiente para más de una réplica:** tolerable, porque Profile descarta los repetidos. Para evitarlos bastaría con reservar
filas (`FOR UPDATE SKIP LOCKED`).

**Réplicas viables: 1 acordada.** Con 2 funciona con mensajes duplicados.

### 3.7 Profile/Stats

**Estado actual:** sin estado en memoria. Guarda los `eventId` aplicados en la misma transacción que los contadores.

**Evidencia:** dos instancias, 60 perfiles con una sola fila de estadísticas cada uno **[P]**. El mismo `game.finished` entregado
12 veces sumó una vez; una pausa de 21 s coincidió con esa ejecución **[P]**.

**Pendiente:** con una cola y un consumidor por instancia, dos instancias no conservan el orden de los eventos. No afecta, porque
solo se suman contadores.

**Réplicas viables: 1 acordada.** Más de 1 es posible.

### 3.8 Tutor y Analysis Worker

- **Tutor:** solo mantiene la conexión a RabbitMQ. 16 solicitudes simultáneas iguales a dos instancias crearon un análisis
  **[P]**, gracias a un índice único.
- **Analysis Worker:** un análisis a la vez por proceso (`processor.py:43`). Reclama el trabajo en MongoDB con un plazo
  renovable. Con dos instancias, 8 análisis se tomaron una vez cada uno **[P]**.
- **Al morir un worker,** el análisis se recupera cuando vence su plazo (`ANALYSIS_STALE_MINUTES`, 5 minutos) **[C]**; no se probó.
- **Cuidado:** si se define `WORKER_ID` debe ser único por Pod. Sin definir, se genera solo (`config.py:55`).

**Réplicas viables: 1 acordada** en ambos. Más de 1 es posible.

### 3.9 Timeout Worker

**Estado actual:** recuerda las partidas rechazadas y cuántos ciclos esperar (`TimeoutService.java:70`). Al reiniciar se olvida y
solo reintenta antes.

**Evidencia:** con dos instancias, 15 partidas vencidas se cerraron una vez, con 15 eventos y 15 victorias **[P]**.

**Réplicas viables: 1 acordada.** Dos solo duplican consultas.

### 3.10 API Gateway móvil, frontend, proxies y WAF

Ninguno se probó con varias instancias.
- **Gateway móvil:** los mismos locks locales que el web, sin WebSocket. Por código admite más de una.
- **Frontend:** sin estado.
- **Reverse proxies:** el cupo de 10 peticiones por segundo en login y registro está en la memoria de cada Nginx. Con N
  réplicas el límite efectivo se multiplica por N.
- **WAF:** las reglas se evalúan por petición, sin estado compartido.

## 4. Cómo escalar los hubs en el futuro

No forma parte de la migración inicial.

| Necesidad | Single Player | Multiplayer |
|---|---|---|
| Que los avisos lleguen a todas las instancias | Sí | Sí |
| Que `game.finished` llegue a todas | Cola exclusiva por instancia | Cola exclusiva por instancia |
| Presencia compartida | No | **Sí** |
| Un único dueño del plazo de abandono | No | **Sí** |

| Opción | Ventaja | Inconveniente |
|---|---|---|
| **A. Difusión por RabbitMQ** (exchange `fanout` y una cola temporal por instancia) | Usa lo que ya existe | No resuelve la presencia ni los plazos |
| **B. Almacén compartido** (Redis: pub/sub, presencia con caducidad y plazos) | Resuelve todo | Otro servicio que operar |
| **C. Enrutar por partida** (hash de `matchId` en el gateway) | Cambia poco los hubs | Al cambiar el número de instancias se mueven partidas |

**Recomendación:** A para Single Player, donde basta. Para Multiplayer, A más **persistir el plazo en Game Logic** como
`reconnectDeadline`, y que lo cierre Timeout Worker. Así Multiplayer deja de decidir abandonos y desaparece el riesgo de dos
instancias, sin añadir Redis. Exige también que la presencia tenga una sola fuente de verdad.

**Orden:** primero los plazos de Multiplayer, porque eliminan el único caso que termina partidas válidas. Después, la difusión.

**Se considerará resuelto** cuando los casos `mp_arranque`, `mp_reconexion`, `mp_reparto` y `sp_reparto` de `escala.py` pasen con dos instancias.
