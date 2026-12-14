# Evidencias de la fase 2: K3d local de un nodo

Pruebas del 2026-12-12 (19:00 a 19:55, hora de Colombia, UTC-5) sobre la rama `feature/k8s-k3s`. **Lo probado es la
recuperación de Pods dentro de un nodo. La supervivencia ante la caída de un computador sigue pendiente** del clúster
de tres nodos.

> **Dos configuraciones.** Las secciones 1 a 7 (registros `00` a `25`) son de la configuración anterior a la
> reorganización de `k8s/` en 22 servicios: etapas `1-gateway-game-logic` a `3-hubs-websocket` y ConfigMap
> `insightfulgames-origen-publico`, sin denegación de red por defecto. Se conservan tal como se registraron. La
> sección 8 (registros `26` a `35`) repite las comprobaciones con la configuración integrada. La sección 9 (`36` a
> `41`) es un laboratorio de varios nodos que no llegó a ejecutar pruebas. Ninguna de las configuraciones
> ejecuta las bases, Game Logic, los hubs, los workers ni el borde.

- **Commit probado:** `dce5153`, más la corrección de `k8s/comun/kustomization.yaml` hecha durante la prueba (sección 3).
  `backend/` no tenía cambios sin confirmar: las imágenes salen del código de `fix/estabilizacion-pre-k3s`.
- **Clúster:** K3d v5.9.0, `k3d-insightful-test`, un nodo servidor.
  - K3s v1.35.5+k3s1 y containerd 2.2.3.
  - Arrancado con `--disable=traefik --disable=metrics-server`, sin `--disable-network-policy`.
  - 2 CPU y 3,8 GiB asignables, sobre Docker Desktop 29.9.3 (WSL2).
- **Cliente:** kubectl v1.36.1 (Kustomize v5.8.1).
- **Imágenes:** construidas en local con la etiqueta `dev` (y `dce5153bf8ae`) e importadas con `k3d image import`.
  `botcito-analysis-component:dev` es la misma imagen que `botcito-component:dev`, como en `compose.yaml`.

Los registros están en `resultados/`, numerados en el orden en que se ejecutaron. Cada uno empieza con la hora y los
comandos exactos. Las horas de `kubectl` y de los eventos están en UTC; las del observador, en hora local.

## 1. Resumen

| Nivel | Qué se probó | Resultado |
|---|---|---|
| Validación estática | `validar_k8s.py --controles-negativos` | **255/255** y **61/61** tras añadir la comprobación del defecto encontrado (sección 3) |
| API de Kubernetes | `apply --dry-run=server --validate=strict` de las 3 etapas | **Aceptadas**: 12, 22 y 30 objetos, sin errores ni avisos. El servidor conserva sondas, seguridad, recursos y políticas |
| Ejecución de Pods | Gateway (1 y 3 réplicas), Botcito juego y análisis (3 + 3) | **Pasa**: 9 Pods Ready, 0 reinicios, sin `CrashLoopBackOff` ni `ImagePullBackOff`, todos sin root |
| NetworkPolicy | Llamadas permitidas y prohibidas entre Pods reales | **Se aplican** (sección 2.3) |
| Recuperación de Pods | P1 sobre el gateway: 4 rondas borrando un Pod | **Pasa**: el reemplazo vuelve a Ready en 17,6-23,3 s; **0 fallos en 1.020 peticiones** a través del Service |
| Recuperación de Pods | P1 sobre Botcito de juego: 2 rondas borrando un Pod, con `/health` y jugadas reales | **Pasa con una observación**: Ready en 31-32 s; `/health` sin fallos en 109 peticiones; **1 de 109 jugadas devolvió 504** por timeout del motor en un Pod superviviente (sección 2.5) |
| Recuperación de un nodo | P4, P5 y P7 | **Pendiente**: imposible con un nodo |
| Game Logic, hubs, `/ready` con MongoDB | — | **No ejecutado**: requiere MongoDB y RabbitMQ |

## 2. Detalle

### 2.1 API de Kubernetes (`00` a `04`)

- **Comando:** `kubectl apply -k k8s/etapas/<n> --dry-run=server --validate=strict`.
- **Esperado:** el servidor acepta todos los objetos sin campos desconocidos.
- **Observado:** salida 0 en las tres etapas, con 12, 22 y 30 objetos.
- **Lo que devuelve el servidor (`04-campos-aceptados.txt`):**
  - Game Logic: readiness en `/ready`, y arranque y liveness en `/health`.
  - `runAsNonRoot` con uid 10001 (1001 en el gateway) y `drop: [ALL]` en los seis Deployments.
  - Botcito solicita 256Mi y el heap de Java es del 60 %.
  - `SERVER_SHUTDOWN=graceful`.
  - `WS_ALLOWED_ORIGINS` de los tres componentes desde `insightfulgames-origen-publico`.
  - Las NetworkPolicy, con sus orígenes.
- **Origen WebSocket:** `https://localhost:8443`, válido para la expresión con la que lo valida el gateway
  (`^https?://[a-z0-9.-]+(:\d+)?$`). Se confirmó en ejecución (sección 2.2).

### 2.2 Ejecución de Pods (`05` a `15`)

| Comprobación | Esperado | Observado | Evidencia |
|---|---|---|---|
| Construcción de las imágenes | Sin errores | Gateway 208 MB, Botcito 298 MB; 3 min en total | `05` |
| Importación en K3d | Imágenes en el containerd del nodo | Presentes (`crictl images`) | `07`, `14` |
| Secret `insightful-jwt` | Sin mostrar su valor | Valor aleatorio de 64 bytes (`openssl rand -base64 48`), nunca impreso ni guardado | `06` |
| Gateway, 1 réplica | Ready, `/health` 200 | Ready en 13 s; 200; 1 endpoint | `08`, `09` |
| Gateway, 3 réplicas | 3/3 Ready y 3 endpoints | 3/3 en 16 s; 3 endpoints; 20/20 respuestas 200 | `10` |
| Identidad | No root | `uid=1001` en el gateway, `uid=10001` en Botcito, en los 9 Pods | `09`, `10`, `12`, `15` |
| Origen WebSocket | El configurado se acepta, otro se rechaza | `https://localhost:8443` → cierre 4401 (falta sesión); `https://ajeno.invalid` → 4403 | `09` (`k8s/pruebas/ws_origen.py`) |
| Botcito juego y análisis | 3/3 cada uno | 3/3 en 45 s y en 43 s; 0 reinicios | `11`, `15` |
| Estados anómalos | Ninguno | Ninguno | `10`, `15` |
| Memoria real del nodo | — | 738 MiB sin la aplicación; 1,45 GiB con gateway y Botcito de juego; 2,19 GiB con los 9 Pods (≈240 MiB por réplica de Botcito, como mide la auditoría) | `11`, `15` |

**Eventos:** cada Pod registra un único `Startup probe failed: connection refused` antes de que uvicorn abra el puerto.
Es lo esperado: la `startupProbe` admite 30 intentos. Además, a las 00:16:26 UTC, mientras arrancaban los Pods de
Botcito, una readiness del gateway superó su límite de 2 s. Fue un solo fallo y no llegó a sacar el Pod del Service,
porque hacen falta dos.

### 2.3 NetworkPolicy (`12`, `13`, `15`, `16`)

| Origen → destino | Política | Observado |
|---|---|---|
| gateway → `botcito-component:8086` | Permitido | Llega (200) |
| Pod con etiqueta `reverse-proxy-web` → `api-gateway-component:8080` | Permitido | Llega |
| Botcito → gateway | Prohibido | Rechazada (`Connection refused`) |
| gateway → gateway (por el Service) | Prohibido | Rechazada |
| gateway → `botcito-analysis-component:8091` | Prohibido (solo `analysis-worker`) | Rechazada |
| Botcito → la IP de **otro** Pod de Botcito | Prohibido | Rechazada |
| Botcito → su propia IP o el Service cuando lo elige a sí mismo | — | Llega (1 de cada 9 por el Service). Una NetworkPolicy no puede bloquear el tráfico de un Pod hacia sí mismo |
| `kubectl port-forward` | — | Llega: entra por el kubelet y no pasa por la política |

El controlador integrado de K3s rechaza las conexiones de inmediato, sin esperar a que venzan.

### 2.4 Recuperación de Pods: P1 sobre el gateway (`16` a `21`)

**Montaje:**
- **Cliente:** el Pod `prueba-como-reverse-proxy-web`, el único autorizado a llamar al gateway, pide `/health` al
  **Service** cada 0,25 s. Así se mide lo que ve un cliente real, y no un `port-forward` atado a un Pod.
- **Observador:** registra réplicas listas, endpoints listos y Pods cada 2-3 s.
- **Acción:** un único `kubectl delete pod` por ronda.
- **Capacidad:** para dejar CPU al cliente y al reemplazo, Botcito de análisis bajó **temporalmente** a 2 réplicas
  durante las rondas y después volvió a 3 con `kubectl apply -k k8s/botcito` (`20`).

**Esperado:** el Pod sale de los endpoints, el ReplicaSet crea otro, el Service nunca se queda sin réplicas y se vuelve
a 3/3 con 3 endpoints.

| Ronda | Borrado | Reemplazo creado | Contenedor iniciado | Reemplazo Ready | Peticiones del cliente | Archivos |
|---|---|---|---|---|---|---|
| 1 | Normal | +0,7 s | +4,7 s | **+17,7 s** | 300 OK, 0 fallos | `17-*` |
| 2 | Normal | +0,4 s | +4,4 s | **+18,4 s** | 240 OK, 0 fallos | `18-*` |
| 3 | Forzado (`--grace-period=0 --force`) | +0,6 s | +6,6 s | **+17,6 s** | 240 OK, 0 fallos | `19-*` |
| 4 | Normal, con `k8s/pruebas/recuperacion_p1.sh` | +0,3 s | +4,3 s | **+23,3 s** | 240 OK, 0 fallos | `21-*` |

Los tiempos se cuentan desde la orden de borrado (hora local con milisegundos) hasta las marcas del API server
(resolución de 1 s; `*-api.txt`). El Deployment marca 3/3 entre 2 y 3 s después de que el reemplazo esté Ready,
porque su estado se actualiza con retraso (`*-estado.txt`).

**Observaciones:**
- **El Service nunca perdió disponibilidad:** el Pod borrado sale de los endpoints en menos de 4 s (primera muestra)
  y las otras dos réplicas atienden.
- **En el borrado normal**, el Pod viejo tarda unos 15-17 s en desaparecer: 5 s de `preStop` más el apagado de
  uvicorn. En el forzado desaparece del API al instante. En las dos variantes, el tiempo hasta 3/3 lo marca el
  arranque del reemplazo.
- **El arranque es lento:** de 11 a 19 s desde que se inicia el contenedor hasta Ready. Con la CPU del nodo reservada
  al 83-95 % y en uso hasta el 92 %, el arranque de Python compite con los otros 8 Pods. En nodos dedicados debería
  ser más corto; no está medido.

### 2.5 Recuperación de Pods: P1 sobre Botcito de juego (`22` a `25`)

**Montaje:**
- **Cliente:** corre dentro de un Pod del gateway, el único origen que la NetworkPolicy deja llegar a Botcito, y
  llama al **Service** `botcito-component:8086` cada 0,5 s aproximadamente:
  - `GET /health`, con límite de 2 s;
  - `POST /best-move` con una posición real (`1. e4`, nivel 1), con límite de 5 s. Es la misma llamada que hace el
    gateway en `orchestration/engine.py`.
- **Observador y acción:** como en 2.4, con `k8s/pruebas/recuperacion_p1.sh <contexto> botcito <pod> 75 <modo>`.
- **Capacidad:** Botcito de análisis bajó temporalmente a 2 réplicas y volvió a 3 al terminar (`22`, `25`).
- **Antes de empezar:** una jugada de prueba devolvió 200 (`c7c6`), con los 3 Pods en los endpoints (`22`).

| Ronda | Borrado | Reemplazo creado | Contenedor iniciado | Reemplazo Ready | `/health` | Jugadas | Archivos |
|---|---|---|---|---|---|---|---|
| 1 | Normal | +1 s | +5 s | **+32 s** | 53 OK, 0 fallos | 52 OK, **1 con 504** | `23-*` |
| 2 | Forzado | +3 s | +13 s | **+31 s** | 56 OK, 0 fallos | 56 OK, 0 fallos | `24-*` |

Los tiempos salen de las marcas del API server, con resolución de 1 s (`*-api.txt`).

**Observaciones:**
- **El Service siguió atendiendo** con 2 endpoints listos mientras el reemplazo arrancaba y volvió a 3/3 en los dos
  casos.
- **Las peticiones se repartieron por el Service, no por un Pod fijo.** Según los logs de cada Pod, en la ronda 1 las
  53 jugadas se reparten 24 / 19 / 10; esas 10 las atendió el reemplazo (`bfmgw`), la primera 8 s después de quedar
  Ready. En la ronda 2 los Pods vivos registran 53 de las 56; las 3 restantes se atribuyen al Pod borrado, cuyos logs
  ya no existen.
- **El 504 de la ronda 1** lo devolvió `p4nhd`, una réplica que no se había tocado, a las 00:48:05 UTC. Ese Pod
  registra `Timeout de Stockfish`: el motor superó `ENGINE_TIMEOUT_MS` (2 s) mientras el reemplazo arrancaba en el
  mismo nodo de 2 CPU. No es un fallo de enrutamiento: `/health` respondió bien en esa misma línea. La jugada
  siguiente, 3,6 s después, fue correcta.
- **El arranque de Botcito tarda más que el del gateway:** de 18 a 27 s desde el inicio del contenedor hasta Ready,
  porque tiene que levantar Stockfish con la CPU del nodo reservada al 95 %.
- **Recuento corregido:** la última línea de `23-p1-botcito-ronda1-estado.txt` dice "53 líneas con OK, 1 con FALLO",
  porque contaba dos veces la línea que tenía `/health` correcto y la jugada fallida. El recuento correcto está en
  `23-p1-botcito-ronda1-api.txt`. El script ya separa los dos contadores; la ronda 2 usa el formato nuevo.

## 3. Defecto encontrado y corrección

- **`k8s/comun/kustomization.yaml` no fijaba `namespace:`.** Aplicada sola (`kubectl apply -k k8s/comun`, paso
  documentado en K3S.md), creaba `insightfulgames-origen-publico` en el namespace del contexto (`default`) en lugar
  de en `insightfulgames` (`01-comun.txt`).
- **Por qué no se notaba:** las etapas sí fijan el namespace, y el validador no comprobaba las carpetas por separado.
- **Corrección:**
  - `namespace: insightfulgames` en `k8s/comun/kustomization.yaml`;
  - se borró el ConfigMap creado por error en `default`;
  - una comprobación nueva en `validar_k8s.py` y un control negativo que la ejercita (`01b-comun-correccion.txt`).
- **Dry-run:** los `02-*` se hicieron antes de la corrección; los `03-*`, después.

## 4. Limitaciones

- **Un solo nodo:**
  - `topologySpreadConstraints` no reparte nada; las 3 réplicas están en el mismo nodo.
  - No hay caída ni aislamiento de un nodo, ni drenado, ni efecto de las `tolerations` de los hubs.
- **Sin MongoDB ni RabbitMQ:**
  - Game Logic, Single Player y Multiplayer no se ejecutaron.
  - `/ready`, `SERVER_SHUTDOWN` y `runAsNonRoot` en esas imágenes solo están validados por el API server, no en
    ejecución.
- **Sin metrics-server:** la memoria es la del contenedor del nodo (`docker stats`), no por Pod.
- **P1 sobre el gateway y Botcito de juego, no sobre Botcito de análisis**, que comparte la imagen.
- **Los clientes son ligeros:** en el gateway solo `/health`; en Botcito, una jugada cada 0,5 s aproximadamente. No
  miden carga sostenida ni WebSockets abiertos durante el borrado.
- **Un 504 con CPU saturada:** con un solo nodo de 2 CPU, el arranque de un Botcito puede retrasar las jugadas de las
  otras réplicas (sección 2.5). En nodos separados el reemplazo no compite con ellas; está por medir.
- **La etiqueta `dev` sigue pendiente (M4).**

## 5. Estado en que quedó el clúster tras la primera configuración

Sustituido por el de la sección 8. Quedaron desplegados, según el repositorio de entonces:
- `api-gateway-component` (3);
- `botcito-component` (3);
- `botcito-analysis-component` (3);
- el ConfigMap del origen público y el Secret de prueba.

Los Pods `prueba-replicacion` del namespace `default`, que no son de esta prueba, no se tocaron.

## 6. Corrección de un registro

`09-gateway-1-comprobaciones.txt` tenía un carácter escrito con la codificación de la consola de Windows (cp1252), en
la línea del origen permitido ("sesión"). Se convirtió ese carácter a UTF-8 y se añadió una nota al final del archivo.
El resultado registrado no cambia.

## 7. Cómo repetirlo

Están en K3S.md, sección 12:
- los comandos de construcción e importación;
- `k8s/pruebas/ws_origen.py`, para el origen WebSocket;
- `k8s/pruebas/recuperacion_p1.sh`, para P1 del gateway o de Botcito de juego: exige el contexto explícito y
  borra un solo Pod.

## 8. Configuración integrada (22 servicios), en el mismo K3d

Pruebas del 2026-12-12 (20:29 a 20:50, UTC-5) con el commit `71e098c` de `feature/k8s-k3s`: integración de `df60ac8`
(`fix/estabilizacion-pre-k3s`) más `k8s/desarrollo/k3d`. Las imágenes son las mismas de las secciones anteriores:
`df60ac8` no cambia `backend/`.

| Comprobación | Esperado | Observado | Evidencia |
|---|---|---|---|
| `validar_k8s.py --controles-negativos` | Todo correcto | 688/688 y 55/55, con `kubectl kustomize`; 10 marcadores `<PENDIENTE_...>` sin completar | `35` |
| `kubectl kustomize` de las seis etapas | Acumulativas, la última igual a `k8s/` | 4, 34, 65, 81, 97 y 118 objetos; `5-borde` idéntica a `k8s/`; 22 cargas y 38 Pods; todo en `insightfulgames`; 0 Secrets | `26` |
| `apply --dry-run=server --validate=strict` | Aceptadas | Las seis etapas y `desarrollo/k3d`, sin errores ni avisos. Después, el clúster seguía igual: sin StatefulSets y con los 9 Pods anteriores | `27` |
| Despliegue de `desarrollo/k3d` sobre los 9 Pods anteriores | Rolling update a 3 + 3 + 3 | Completo, pero se bloqueó dos veces por CPU (abajo) | `28`, `28b` |
| Estado desplegado | Como los manifiestos | 9 Pods Ready, 0 reinicios, imágenes `:dev` sin `imagePullSecrets`, uid 1001 / 10001, origen y CORS desde `insightfulgames-acceso`, sin variables de Services (`enableServiceLinks: false`), `kubectl diff` sin diferencias | `29` |
| Denegación por defecto y políticas | Solo lo declarado | 8 de 8: Pod de prueba → gateway llega; gateway → Botcito llega; DNS llega; Pod de prueba → Botcito, Pod sin permiso → gateway, gateway → Botcito análisis, Botcito → gateway y gateway → `1.1.1.1` rechazadas | `30` |
| Origen WebSocket | 4401 y 4403 | 4401 con `https://localhost:8443`, 4403 con un origen ajeno | `31` |
| P1 gateway web, borrado normal | Nunca sin endpoints; 3/3 | Reemplazo creado a +3 s, Ready a +27 s; **240 de 240** `/health` correctos | `32-*` |
| P1 Botcito de juego, borrado normal | Igual, con jugadas reales | Reemplazo creado a +3 s, Ready a +31 s; **49 de 49** líneas con `/health` y jugada correctos; el reemplazo atendió 6 jugadas por el Service | `33-*` |

**Bloqueo del rolling update.** Con 1.900m de 2.000m de CPU reservados y `maxUnavailable: 0`, cada Deployment necesita
CPU libre para un Pod más. La primera vez, el `apply` devolvió Botcito de análisis a 3 réplicas con la plantilla anterior
antes de crear las nuevas, y los Pods nuevos de Botcito y de análisis quedaron `Pending` (en `28` el `rollout status`
de Botcito termina por tiempo). La segunda, se volvió a 3 réplicas de análisis antes de que terminara el rollout de
Botcito. Se resolvió bajando análisis temporalmente, esperando a que terminaran los rollouts y aplicando otra vez
(`28b`). Es un efecto del nodo de 2 CPU; el procedimiento está en K3S.md, sección 12.2.

**Qué no demuestra:** que la configuración completa funcione. Las bases, RabbitMQ, Game Logic, los hubs, los workers,
los gateways móviles, el frontend y el borde solo están validados por el API server.

**Estado en que queda el clúster:** `k8s/desarrollo/k3d` desplegado (gateway web, Botcito y Botcito de análisis, 3
réplicas cada uno), sin diferencias con los manifiestos (`34`). Queda además el ConfigMap
`insightfulgames-origen-publico` de la configuración anterior, que ya no usa ningún Pod; no se borró. Los Pods del
namespace `default` no se tocaron.

## 9. Laboratorio de varios nodos: preparado, no completado

Intento del 2026-12-12 (21:06 a 22:27, UTC-5) de ejecutar en el portátil dos pruebas que no caben en un nodo: Game
Logic con 3 réplicas sobre un mismo MongoDB, y la caída de un nodo. **Ninguna de las dos llegó a ejecutarse.**

| Paso | Resultado | Evidencia |
|---|---|---|
| Botcito y Botcito de análisis a 0 réplicas para liberar memoria | Hecho | `36` |
| Imagen `game-logic-component:dev` | Construida en 23 min (Gradle 18 min) | `37` |
| Dos nodos agente añadidos al K3d e imágenes importadas en los tres | Hecho; 3 nodos Ready | `38` |
| `k8s/desarrollo/k3d-varios-nodos` aplicado (Game Logic ×3 y MongoDB de desarrollo) | Objetos creados; los Pods no llegaron a Ready | `39` |
| Laboratorio detenido | Windows se quedó sin memoria (24 MB libres de 6 GB, CPU al 100 %); el API server dejó de responder | `40` |

**Causa.** El portátil tiene 6 GB de memoria física con unos 18 GB comprometidos por otras aplicaciones. La máquina
virtual de Docker (límite de 3,8 GB) con tres JVM de Game Logic arrancando a la vez no cabía. No se cerró ninguna
aplicación; se detuvieron los contenedores de K3d y la máquina virtual de Docker (`40`).

**Qué queda preparado** para un equipo con más memoria o para el clúster real:
- `k8s/desarrollo/k3d-varios-nodos`: Game Logic y el gateway web con sus manifiestos reales, y un MongoDB de un solo
  miembro fijado al nodo servidor;
- `k8s/pruebas/game_logic_replicas.py`: creación simultánea en las 3 réplicas, jugadas en réplicas distintas y la misma
  jugada enviada a la vez a las 3 (debe aplicarla una sola);
- `k8s/pruebas/caida_nodo_k3d.sh`: apaga un nodo agente de K3d con clientes activos contra los Services.

Ninguno de los dos scripts se ha ejecutado contra Game Logic: están comprobados solo en sintaxis.

**Estado en que queda el clúster:** detenido, con los objetos del laboratorio creados y Botcito a 0. Los comandos para
recuperarlo están al final de `40`.

**Docker Compose no cambia** (`41`): fuera de `k8s/` y `docs/` no hay diferencias con `df60ac8`, `docker compose config`
es válido con los 22 servicios y ningún contexto de construcción incluye `k8s/` ni `docs/`.
