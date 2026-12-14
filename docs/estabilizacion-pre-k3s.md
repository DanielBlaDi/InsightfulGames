# Estabilización previa a K3s (fase 1): informe final

Fecha: 2026-12-12. Rama `fix/estabilizacion-pre-k3s`, a partir de `00bb5f7`. El código está en el commit
`372ab21`, local y sin publicar en el remoto. No incluye ninguna migración a K3s.

Documentos relacionados:
[estado en memoria](auditoria/estado-memoria-escalabilidad.md) ·
[preparación para K3s](auditoria/preparacion-k3s.md) ·
[riesgos y pendientes](auditoria/riesgos-pendientes.md) ·
[decisiones](auditoria/decisiones-tecnicas.md) ·
[evidencias](evidencias/fase1-compose/README.md)

## 1. Conclusión

- **El sistema funciona en Docker Compose.** Los 22 servicios arrancan sanos, y los flujos web y móvil se completan.
- **Los defectos críticos conocidos (P1, P2 y P3) están corregidos y comprobados** en contenedores, los tres sin pausas de la VM.
- **No se conoce ningún defecto de aplicación que impida empezar la migración.**
- **La recuperación ante caídas está comprobada solo en parte.** El equipo cerró la ejecución de pruebas porque la VM se congelaba.
  Lo que falta pasa a la fase 3 y no cuenta como aprobado.

## 2. Cambios realizados

| Problema | Solución | Comprobación |
|---|---|---|
| P1 Partidas en curso con el reloj vencido que no se cerraban | Game Logic decide el motivo por el estado; el worker espacia los reintentos | `ExpirationMongoTest`; 15 de 15 partidas cerradas por reloj, en contenedores |
| P2 Escrituras simultáneas que se pisaban | Reemplazo condicionado a `_id` y versión, con hasta 10 relecturas | `ConcurrentWritesMongoTest`; 30 partidas × 8 jugadas simultáneas con dos instancias: un ganador en cada una |
| P3 Creaciones duplicadas | Índices únicos parciales `uq_matchId` y `uq_creationKey` | `UniqueCreationMongoTest`; 5 rondas de 12 creaciones simultáneas: una partida en cada una |
| P5 Abandono perdido al reiniciar Multiplayer | Al arrancar consulta las partidas activas y rearma los plazos | `recovery_test.go`. **Sin prueba en contenedor** |
| P6 DNS de Docker fijo en Nginx | `DNS_RESOLVER` y destinos por variable | Nginx 1.24 con DNS simulado; recorrido completo en Compose |
| P8 Credenciales en logs | Se ocultan en Tutor y Analysis Worker | `test_events.py`; todas sus URL de RabbitMQ aparecen ocultas |
| P11, P12 Usuario root o sin UID | `USER` numérico en todas las imágenes propias | `id -u` distinto de 0 en los 15 contenedores |
| P13 Salud que no detectaba la base caída | `/ready` en Game Logic, Auth y Profile | Pruebas unitarias; Game Logic y Auth pasan a no sanos sin su base |
| P14 Reencolado inmediato | Los errores inesperados pasan por `.wait` y después por `.dlq` | Pruebas con RabbitMQ real |
| P15 Tutor con MongoDB lento | Reintenta los índices en segundo plano | `test_health.py` |
| P16 Eventos duplicados | El relay reserva cada evento 30 s | Dos instancias: 10 rendiciones, 10 partidas en estadísticas |
| P19 Señales de apagado | `exec uvicorn` en Tutor y Analysis Worker | Comprobado con `sh`. **Sin prueba en contenedor** |
| P20 Orígenes WebSocket | Los dos hubs validan `WS_ALLOWED_ORIGINS` | Ambos rechazan un origen ajeno con 403 |
| Imágenes | Externas fijadas por digest; propias con `IMAGE_TAG` | Las 15 se construyen y coinciden con el código |

**Siguen pendientes de la auditoría inicial:** P4 (hubs con una sola instancia), P17 (carga de todas las partidas activas) y lo propio de los
manifiestos: P7, P9 y P10.

## 3. Resultados de las pruebas

Criterio acordado: **una prueba afectada por una pausa de la VM no se da por aprobada**, aunque el resultado fuera correcto. Aquí figura como
"correcta con pausa". Las pausas se cruzaron con la hora de cada grupo.

### 3.1 Pruebas automáticas

| Conjunto | Resultado |
|---|---|
| Analysis Worker | 109 correctas, con MongoDB y RabbitMQ reales |
| Tutor | 72 correctas |
| Gateway web | 368 correctas |
| Gateway móvil | 138 correctas, **10 omitidas** |
| Botcito | 48 correctas |
| Frontend | 73 correctas |
| Multiplayer | Correctas, también con detector de carreras |
| Game Logic, Timeout Worker, Single Player, Auth, Profile | Correctas (salida 0). El registro no guarda el recuento |
| Validador de proxy y WAF | 85 de 85 |
| Validador de `k8s/` | **191 de 193**: falta `WS_ALLOWED_ORIGINS` en los dos hubs. No se repitió tras la validación en Docker |

Auth, Profile, Botcito, frontend y el validador de proxy fallaron en el primer intento por el entorno de prueba (faltaban archivos del
repositorio, Stockfish, la compilación previa y `git`). Pasaron al corregirlo, sin tocar el código.

### 3.2 Funcionamiento en Compose

| Prueba | Resultado | Estado |
|---|---|---|
| 22 servicios sanos, sin reinicios ni falta de memoria | 22 de 22 | Aprobada |
| Flujos completos (registro, partidas local, bot y multijugador, análisis, estadísticas, borrado) | 20 de 20 | Aprobada |
| Recorrido web y móvil en ventanas estables | Web 36/36 y móvil 15/15, dos veces | Aprobada |
| TLS, WAF y segmentación | 84 de 84 | Aprobada. Solo se conserva la salida recortada |
| Concurrencia con una instancia | 4 de 4 | Aprobada |
| Concurrencia con dos instancias de Game Logic | 4 de 4 | Aprobada |

### 3.3 Recuperación

| Prueba | Resultado | Estado |
|---|---|---|
| Auth arranca sin MySQL | Se reinicia hasta que MySQL vuelve; lista 8 s después | Aprobada |
| Caída de MongoDB | 7 de 7; se conservan las jugadas | Correcta con pausa (2,5 s) |
| Caída de MySQL | 5 de 5; las sesiones emitidas siguen sirviendo | Correcta con pausa (9,5 s) |
| Caída corta de PostgreSQL (21 s) | 6 de 6; estadísticas y perfil se aplican después | Correcta con pausa (46,5 s) |
| Caída de RabbitMQ | 10 de 11 | **Incompleta**, con pausas |
| Caída larga de PostgreSQL | Interrumpida a mitad | **Incompleta** |
| Caída de MongoDB Analysis | — | **No ejecutada** |
| Muerte de Multiplayer, Game Logic, Single Player y procesos de análisis | — | **No ejecutada** |
| Reinicio completo, señales de apagado, secretos en logs tras las caídas | — | **No ejecutada** |

**El fallo de RabbitMQ** fue de la prueba: esperaba 90 s a que el worker recogiera el análisis sin broker, pero por diseño espera
`ANALYSIS_STALE_MINUTES` (5 minutos). El resto de ese grupo fue correcto: la partida termina, el evento queda pendiente y se
aplica una vez, y los consumidores se reconectan.

### 3.4 Dos instancias

| Servicio | Resultado | Estado |
|---|---|---|
| Multiplayer | Cierra partidas con los dos jugadores conectados; pierde avisos | **Falla: solo admite una** |
| Single Player | Pierde avisos | **Falla: solo admite una** |
| Gateway web | 16 de 16 jugadas entre gateways | Correcta con pausa (25 s) |
| Tutor, Botcito, Analysis Worker, Timeout Worker | Sin duplicados | Aprobada |
| Auth y Profile | 60 registros, 60 perfiles | Aprobada |
| Profile: mismo evento entregado 12 veces | Cuenta una | Correcta con pausa (21 s) |

Los fallos de los hubs son una limitación conocida y no un error de la estabilización. Se mantienen con una instancia.

## 4. Problemas conocidos

| Problema | Efecto | Clasificación |
|---|---|---|
| Single Player y Multiplayer solo admiten una instancia | Corte breve del juego en vivo al recrearse | Aceptado |
| Profile descarta a `.dlq` los eventos tras 5 reintentos, y nadie los reprocesa | Estadísticas o perfiles perdidos si PostgreSQL cae demasiado tiempo | Riesgo abierto |
| Multiplayer no libera la memoria de partidas terminadas | Consumo creciente | Mejora futura |
| Con una base caída, algunas respuestas tardan 15 s en dar 503 | Espera larga para el usuario | Mitigable por configuración |
| Auth termina si MySQL no está al arrancar | Reinicios hasta que vuelve | Aceptado |
| `WAITING_TIMEOUT_MINUTES` es obligatoria, pero no se lee | La espera está fija en 2 minutos | Mejora futura |

### Comportamientos que conviene conocer

- **Los eventos se entregan "al menos una vez".** Si una instancia muere entre publicar y confirmar, el evento se repite y los consumidores lo toleran.
- **Cada reinicio de Multiplayer concede un plazo de reconexión completo.** Quien se desconecta fuera de su turno no tiene plazo.
- **Game Logic no arranca si la base tiene partidas duplicadas:** lista los `gameId` y no borra nada. Para volver a una versión anterior
  hay que eliminar antes `uq_matchId` y `uq_creationKey`.
- **Los servicios tardan unos 2,5 minutos en aparecer como no sanos** en Compose tras caer su base, por los 10 reintentos del healthcheck.
- `side` ausente o inválido en una rendición ahora da 400 antes de comprobar si la partida existe.

## 5. Limitaciones del entorno

- **La VM se congela.** Entre las 17:14 y las 18:15 UTC hubo 45 pausas que suman 24 minutos, cerca del 40 % del tiempo, con una máxima de 167 s. El
  kernel registró las 4 CPU bloqueadas a la vez, lo que apunta al equipo anfitrión y no a la aplicación.
- **Los tiempos medidos no son fiables** como referencia de rendimiento o de recuperación.
- **Nunca se probaron tres instancias** de ningún servicio.
- **No se probó con el emulador de Android.** Se comprobó la API móvil a través de su WAF.
- **No se hicieron pruebas de carga** en esta fase.

## 6. ¿Se puede pasar a la fase 2?

| Condición acordada | Situación |
|---|---|
| Cambios auditados | ✅ |
| Pruebas esenciales con resultados y evidencias | 🟡 Funcionales y de concurrencia, sí. De recuperación, en parte; cerradas por decisión del equipo |
| Fallos críticos resueltos | ✅ P1, P2 y P3 |
| Pendientes identificados y clasificados | ✅ [riesgos-pendientes.md](auditoria/riesgos-pendientes.md) |
| Informe final | ✅ Este documento |

**Técnicamente es razonable empezar.** Las pruebas pendientes miden cómo se recupera el sistema, y esa recuperación cambia en Kubernetes: habría que
repetirlas allí de todos modos. El riesgo aceptado es encontrar en K3s un fallo de recuperación que también exista en Compose.

**Antes de empezar hacen falta:** un commit base publicado, un clúster accesible, un registro de imágenes y la aprobación explícita del equipo.
