# Procedimiento de pruebas en el clúster K3s de tres nodos

> **Estado: preparado, sin ejecutar.** Ninguna de estas pruebas se ha hecho en el clúster de tres nodos. Lo que sí
> está probado, en un K3d local de un nodo, es P1 sobre el gateway y sobre Botcito de juego
> ([evidencias](../docs/evidencias/fase2-k3d/README.md)). Los resultados "esperados" de este documento salen de los
> manifiestos y del código, no de mediciones.

Complementa las secciones 7 a 9 de [K3S.md](K3S.md): aquí está el orden de ejecución, los comandos y el criterio de
aprobación de cada prueba. Se escribió para la configuración completa de `k8s/` (22 servicios, etapas `0-base` a
`5-borde`), con MongoDB como Replica Set de tres miembros dentro del clúster. Las reglas comunes de la sección 8 de K3S.md siguen valiendo:
- una acción cada vez;
- registro con `Watch-IgEstado` durante toda la prueba;
- aborto si algo no se recupera en 10 minutos.

## 0. Preparación común

### Requisitos previos

| Requisito | Quién | Cómo se comprueba |
|---|---|---|
| 3 nodos `Ready`, con la topología conocida (servidor y agentes) | Infraestructura | `Get-IgNodos` |
| NetworkPolicy activa (K3s sin `--disable-network-policy`) | Infraestructura | `Test-IgConectividad` (K3S.md, sección 7) |
| Imágenes publicadas en Docker Hub (k8s/IMAGENES.md) | Equipo | Ningún Pod en `ErrImagePull` |
| Sin marcadores `<PENDIENTE_...>` (IP de Tailscale, cuenta de Docker Hub, commit) | Equipo e infraestructura | `python k8s/validar_k8s.py --desplegable` |
| Secrets creados con `herramientas/crear_secrets.py` (k8s/VARIABLES.md) | Equipo | Ningún Pod en `CreateContainerConfigError` |
| Etapa `1-datos` con los Replica Set formados y las réplicas de MySQL y PostgreSQL al día | Equipo | Criterios de la etapa 1 en K3S.md, sección 5.3 |
| Etapas `0-base` a `5-borde` desplegadas y `Ready` | Equipo | `Wait-IgRollout -Etapa <etapa>` |
| Acceso a las máquinas para P4, P5 y P7 | Infraestructura | Persona designada y presente durante la prueba |
| Ventana acordada: las pruebas de nodo cortan el servicio a otros compañeros | Equipo e infraestructura | Aviso previo |

### Sesión de trabajo (PowerShell, desde la raíz del repositorio)

```powershell
. .\k8s\herramientas\k3s.ps1
Set-IgContexto -Contexto insightful-k3s        # se niega a seguir si el contexto no coincide
Test-IgConexion
Get-IgDistribucion                              # Pod -> nodo de cada componente
Get-IgEndpoints                                 # direcciones listas detrás de cada Service
```

En una segunda ventana, durante cada prueba:
```powershell
. .\k8s\herramientas\k3s.ps1; Set-IgContexto -Contexto insightful-k3s
Watch-IgEstado -Intervalo 2                     # imprime la ruta del CSV
```

### Evidencias

Carpeta propuesta: `docs/evidencias/fase3-k3s/resultados/`, con un archivo por paso numerado como en la fase 2. Cada
archivo empieza con la fecha, el contexto y el comando exacto. Para cada prueba se guarda:
- el CSV de `Watch-IgEstado`;
- `Get-IgDistribucion` y `Get-IgEndpoints` antes, durante y después;
- `Get-IgEventos` y, si hubo reinicios, `Get-IgLogs -Componente <c> -Anterior`;
- la hora exacta de la acción (`Get-Date -Format o`);
- la salida del cliente de tráfico.

No se guardan Secrets, tokens ni kubeconfig. Si una salida los incluye, se recorta antes de guardarla.

### Clientes de tráfico

El tráfico tiene que pasar por los **Services**, desde un Pod que la NetworkPolicy autorice. Un `port-forward` se ata a
un único Pod y entra por el kubelet, sin pasar por la política, así que no sirve para medir la recuperación.

- **Gateway:** desde el Pod de prueba `prueba-como-reverse-proxy-web` (`kubectl apply -k k8s/pruebas/conectividad`).
  En la configuración completa, la política `reverse-proxy-web-egress` le permite salir hacia el gateway.
- **Botcito:** desde un Pod del gateway, el único origen permitido.
- **Las dos cosas a la vez:** `k8s/pruebas/recuperacion_p1.sh` (Git Bash). Exige el contexto, monta el cliente,
  borra un solo Pod y registra réplicas y endpoints:
  ```bash
  bash k8s/pruebas/recuperacion_p1.sh insightful-k3s gateway <pod> 90 normal
  bash k8s/pruebas/recuperacion_p1.sh insightful-k3s botcito <pod> 90 normal
  ```
- **Game Logic:** el script no lo cubre. Se usa el bucle de la prueba 2, desde un Pod del gateway.
- **Partidas:** desde el frontend publicado por infraestructura, con usuarios de prueba.

---

## 1. Gateway: 3 réplicas en nodos distintos

- **Objetivo:** comprobar que las 3 réplicas quedan una por nodo y que el Service las tiene a todas.
- **Comandos:**
  ```powershell
  Get-IgDistribucion          # columna de nodo de api-gateway-component
  Get-IgEndpoints             # api-gateway-component: 3 listas
  ```
- **Esperado:**
  - una réplica por nodo: `topologySpreadConstraints` con `maxSkew: 1` por `kubernetes.io/hostname`;
  - es una preferencia (`ScheduleAnyway`): si al desplegar un nodo no estaba disponible, dos réplicas pueden
    compartir nodo.
- **Si no están repartidas:** se anota y, solo si el equipo lo decide, se hace
  `kubectl --context insightful-k3s -n insightfulgames rollout restart deploy/api-gateway-component` ⚠.
- **Evidencia:** `Get-IgDistribucion` y `Get-IgEndpoints`.
- **Aprueba si:** hay 3/3 Ready en 3 nodos distintos, con 3 endpoints listos.
- **Falla si:** alguna réplica no está Ready, o siguen dos en el mismo nodo después del `rollout restart`.

## 2. Game Logic: 3 réplicas con el mismo MongoDB lógico

- **Objetivo:** las 3 réplicas están Ready, repartidas, y leen y escriben la misma base de datos. Una partida creada a
  través de una réplica se ve igual desde las otras.
- **Comandos:**
  ```powershell
  Get-IgDistribucion; Get-IgSondas                     # /ready y /health de game-logic-component
  # MONGO_URL de las tres réplicas sale del mismo Secret, con la URL del Replica Set (se compara sin imprimir el valor):
  kubectl --context insightful-k3s -n insightfulgames get deploy game-logic-component `
    -o jsonpath='{.spec.template.spec.containers[0].env[?(@.name=="MONGO_URL")].valueFrom.secretKeyRef}'
  ```
  1. Desde el frontend, crear una partida y hacer 2 o 3 jugadas.
  2. Leer su estado varias veces por el Service, desde un Pod del gateway:
     ```bash
     kubectl --context insightful-k3s -n insightfulgames exec deploy/api-gateway-component -- python -c "
     import urllib.request, json
     for i in range(9):
         s = json.load(urllib.request.urlopen('http://game-logic-component:8082/internal/logic/games/<gameId>'))
         print(i, s.get('version'), s.get('status'), len(s.get('moves') or []))"
     ```
     La ruta interna no exige cabeceras de autenticación entre servicios.
  3. Concurrencia entre réplicas con `k8s/pruebas/game_logic_replicas.py` (K3S.md, sección 12.4), con las IP de los
     tres Pods: la misma creación y la misma jugada enviadas a la vez a las 3 réplicas deben aplicarse una sola vez.
- **Esperado:**
  - las 9 lecturas devuelven la misma `version`, el mismo `status` y el mismo número de jugadas;
  - la variable referencia el mismo Secret en las 3 réplicas, porque salen de la misma plantilla.
- **Evidencia:** salida de las lecturas, `Get-IgSondas` y la referencia al Secret.
- **Aprueba si:** las 3 réplicas están Ready y todas las lecturas coinciden.
- **Falla si:** hay lecturas distintas, o alguna réplica no llega a Ready con MongoDB disponible.

## 3. Reparto del tráfico por los Services

- **Objetivo:** ver que cada Service reparte las peticiones entre sus réplicas.
- **Comandos:**
  1. Generar tráfico ligero, una petición cada 0,5 s durante 2 minutos, sin borrar nada:
     ```bash
     # Gateway, desde el Pod de prueba autorizado
     kubectl --context insightful-k3s -n insightfulgames exec prueba-como-reverse-proxy-web -- sh -c \
       'for i in $(seq 240); do wget -qO- -T 2 http://api-gateway-component:8080/health >/dev/null && echo OK || echo FALLO; sleep 0.5; done' | sort | uniq -c
     # Botcito, desde un Pod del gateway
     kubectl --context insightful-k3s -n insightfulgames exec deploy/api-gateway-component -- python -c "
     import time, urllib.request
     ok = 0
     for i in range(240):
         try: urllib.request.urlopen('http://botcito-component:8086/health', timeout=2); ok += 1
         except Exception: pass
         time.sleep(0.5)
     print('OK', ok, 'de 240')"
     ```
  2. Contar las peticiones que registra cada Pod:
     ```powershell
     Get-IgLogs -Componente api-gateway-component -Desde 3m -Lineas 2000 | Select-String 'GET /health' |
       Group-Object { ($_ -split ' ')[0] } | Select-Object Name, Count
     Get-IgLogs -Componente botcito-component -Desde 3m -Lineas 2000 | Select-String 'GET /health' |
       Group-Object { ($_ -split ' ')[0] } | Select-Object Name, Count
     ```
     Las sondas del kubelet también piden `/health` y aparecen en esos logs. Para contar solo el tráfico de prueba, se
     añade al filtro la IP del Pod cliente (`kubectl get pod <cliente> -o wide`); las sondas llegan desde la IP del
     nodo.
- **Esperado:**
  - **Gateway y Botcito:** cada cliente abre una conexión por petición, así que las 3 réplicas reciben tráfico.
  - **Game Logic:** puede repartirse de forma desigual. El gateway reutiliza conexiones (un `httpx.AsyncClient`
    compartido) y el Service reparte por conexión, no por petición, así que un Pod del gateway puede enviar todo a
    una sola réplica mientras dure la conexión. Es lo que hay que medir. Si Game Logic no registra cada petición, la
    distribución no se da por medida.
- **Evidencia:** los recuentos por Pod.
- **Aprueba si:** en el gateway y en Botcito, las 3 réplicas atienden peticiones. En Game Logic se anota el reparto
  observado; no es criterio de fallo, pero un reparto muy desigual se registra como riesgo.

## 4. Recuperación de un Pod durante solicitudes activas (P1)

- **Objetivo:** borrar un Pod de cada componente replicado mientras hay tráfico, sin que el Service deje de atender.
- **Comandos:** un Pod cada vez, eligiendo un nodo distinto en cada ronda.
  ```bash
  bash k8s/pruebas/recuperacion_p1.sh insightful-k3s gateway <pod-gateway> 90 normal
  bash k8s/pruebas/recuperacion_p1.sh insightful-k3s botcito <pod-botcito> 90 normal
  ```
  - **Game Logic, a mano:** bucle de la prueba 2 en una ventana y, en otra,
    `kubectl --context insightful-k3s -n insightfulgames delete pod <pod-game-logic>` ⚠.
  - **Peticiones largas:** durante el borrado de Game Logic, hacer una jugada desde el frontend para comprobar el
    apagado ordenado (`SERVER_SHUTDOWN=graceful`).
- **Esperado:**
  - el Pod sale de los endpoints;
  - el reemplazo se crea en segundos y vuelve a 3/3;
  - en K3d local el reemplazo tardó 18-23 s en el gateway y 31-32 s en Botcito, con la CPU del nodo casi llena;
    en nodos dedicados debería ser menos.
- **Evidencia:** las salidas del script (`*-estado`, `cliente.log`) y, para Game Logic, el CSV y la salida del bucle.
- **Aprueba si:** el Service nunca se queda sin endpoints listos, se vuelve a 3/3 y ningún fallo del cliente se
  debe a que no hubiera réplica disponible.
- **Falla si:** hay un intervalo sin endpoints, el reemplazo no llega a Ready, o una jugada confirmada se pierde.
- **A vigilar:** en K3d hubo un 504 de Botcito por timeout del motor (2 s) en una réplica superviviente, con la CPU del
  nodo saturada. Si se repite con nodos separados, se registra como hallazgo de capacidad.

## 5. Pérdida de un nodo (P4)

- **Objetivo:** con un nodo caído, los componentes replicados siguen atendiendo con las réplicas de los otros dos.
- **Requisitos:**
  - pruebas 1 a 4 aprobadas;
  - infraestructura presente;
  - elegir un nodo **agente**, para no perder el plano de control si hay un solo servidor (PC-A es el servidor);
  - anotar qué copia de cada base tiene el nodo. Si tiene la **principal de MySQL o de PostgreSQL**, Auth o Profile
    no podrán escribir hasta una promoción manual (k8s/DATOS.md, sección 5). Conviene elegir primero un nodo sin
    principales y repetir después, si se acuerda, con el de una principal;
  - si es posible, el nodo con un hub, para combinarla con la prueba 6.
- **Comandos:**
  1. `Get-IgDistribucion` y `Get-IgEndpoints`: anotar qué Pods tiene el nodo.
  2. Arrancar los bucles de la prueba 3, alargados a 10 minutos, y `Watch-IgEstado`. El cliente del gateway no
     debe estar en el nodo que se va a apagar; si lo está, se recrea el Pod de prueba antes de empezar.
  3. Infraestructura apaga la máquina virtual, o ejecuta `sudo /usr/local/bin/k3s-killall.sh` en el nodo ⚠.
     Se anota la hora.
  4. Cada 30 s: `Get-IgNodos`, `Get-IgEndpoints`, `Get-IgDistribucion`. Una vez, en un nodo de RabbitMQ que siga vivo
     (aquí `rabbitmq-0`): `kubectl --context insightful-k3s -n insightfulgames exec rabbitmq-0 -- rabbitmqctl -q list_queues name type messages leader`.
  5. Pasados 6 minutos, infraestructura vuelve a encender el nodo.
- **Esperado** (K3S.md, sección 8, P4):
  - el nodo pasa a `NotReady` según el `node-monitor-grace-period` del clúster;
  - sus Pods salen de los endpoints;
  - gateway, Game Logic y Botcito atienden con 2 réplicas;
  - las réplicas perdidas se recrean a los 300 s, la tolerancia por defecto;
  - los hubs se recrean en otro nodo a los 30 s;
  - si el nodo tenía el primario de MongoDB, los otros dos miembros eligen uno nuevo y Game Logic sigue escribiendo
    tras la elección;
  - el nodo de RabbitMQ de ese PC sale del Service `rabbitmq`; los servicios se reconectan a los otros dos, todas las
    colas son `quorum` y las que tenían allí su líder eligen otro (k8s/DATOS.md, sección 6);
  - los miembros de las bases y de RabbitMQ del nodo caído no se recrean en otro nodo: su volumen está en ese disco;
  - al volver el nodo, su RabbitMQ se reincorpora y se pone al día solo;
  - al volver el nodo, Kubernetes no reequilibra solo.
- **Evidencia:** CSV, horas de cada transición, salidas del cliente y eventos.
- **Aprueba si:** ningún componente replicado ni RabbitMQ se queda sin endpoints listos; los clientes de gateway y Botcito no
  acumulan fallos, salvo en los segundos hasta que el nodo sale de los endpoints, que se cuantifican; los hubs vuelven.
- **Falla si:** algún Service replicado se queda sin endpoints, o algún componente no vuelve a Ready tras encender el
  nodo.
- **Variante, solo si se acuerda:** P5, partición con los procesos vivos. Mide si un hub queda duplicado
  (K3S.md, sección 9); no se aprueba ni se suspende.

## 6. Recuperación de Single Player y Multiplayer con una réplica (P2 y P3)

- **Objetivo:** con 1 réplica y estrategia `Recreate`, el hub vuelve tras perder su Pod y las partidas continúan.
- **Comandos:**
  1. Iniciar una partida `vs_bot` (Single Player) y otra entre dos navegadores (Multiplayer).
  2. Anotar `gameId`, `version`, el número de jugadas y el reloj, con `GET /games/<id>` o `GET /matches/<id>` del
     gateway.
  3. `kubectl --context insightful-k3s -n insightfulgames delete pod <pod-single-player>` ⚠. Se anota la hora.
  4. Cuando vuelva a Ready, la misma prueba con `<pod-multiplayer>` ⚠.
- **Esperado:**
  - corte del WebSocket y un tiempo sin hub, el arranque de la JVM;
  - el Pod nuevo arranca, nunca dos a la vez (`Recreate`);
  - en Multiplayer, el log del Pod nuevo muestra `reconnect deadlines recovered`.
- **Evidencia:** CSV (segundos sin hub), logs del Pod nuevo y estado de la partida antes y después.
- **Aprueba si:** el hub vuelve a Ready sin intervención y las partidas siguen (prueba 7).
- **Falla si:** el hub no vuelve, se crean dos a la vez, o alguna partida termina por un abandono incorrecto.

## 7. Reconexión del jugador y conservación de las jugadas confirmadas

Se ejecuta dentro de las pruebas 4 (Game Logic), 5 y 6.

- **Objetivo:** tras el corte, el jugador reconecta y ve exactamente el estado que Game Logic había confirmado.
- **Comandos:**
  1. Antes de la acción: `GET /games/<id>` (o `/matches/<id>`) y guardar `version`, `fen` y la lista de jugadas.
  2. Hacer una jugada y esperar la confirmación en el tablero. Esa jugada es la "confirmada".
  3. Provocar el corte (borrado del hub, de una réplica de Game Logic o caída del nodo).
  4. Al reconectar, repetir la consulta y comparar.
  5. En Multiplayer: un jugador vuelve y el otro no, para comprobar el plazo de reconexión
     (`RECONNECT_WINDOW_SECONDS`).
- **Esperado:**
  - `version` y `fen` iguales a los anteriores al corte, con la jugada confirmada incluida;
  - ninguna jugada duplicada ni perdida;
  - el bot reanuda si era su turno;
  - el jugador que no vuelve pierde por abandono al vencer el plazo, y el que vuelve no.
- **Evidencia:** las dos consultas, la lista de jugadas y capturas del tablero.
- **Aprueba si:** el estado tras reconectar coincide con el confirmado y la partida puede seguir.
- **Falla si:** falta una jugada confirmada, aparece una no confirmada o duplicada, o se marca un abandono incorrecto.
  Si el reloj expiró durante el corte y timeout-worker cerró la partida, no es un fallo de Kubernetes, pero se anota
  con los segundos sin servicio.

## 8. Game Logic sin respuesta de MongoDB (P3b)

- **Objetivo:** si MongoDB deja de responder, Game Logic sale del Service sin reiniciarse y vuelve sola al recuperarse
  MongoDB.
- **Requisito:** se acuerda con el equipo. Se corta solo el acceso de Game Logic a MongoDB, sin detener el Replica Set
  ni tocar el StatefulSet ni sus volúmenes.
- **Comandos:**
  1. `Watch-IgEstado` y el bucle de la prueba 2.
  2. Quitar la salida de Game Logic hacia MongoDB ⚠. Se anota la hora. Con la denegación por defecto de `comun/`,
     sin esa regla Game Logic no llega a MongoDB, y el resto de servicios no se ve afectado:
     ```powershell
     kubectl --context insightful-k3s -n insightfulgames delete networkpolicy game-logic-component-egress   # ⚠
     ```
     Esa política también da la salida hacia RabbitMQ; durante la prueba los eventos esperan en el outbox.
     El cortafuegos puede mantener las conexiones ya abiertas del driver (seguimiento de conexiones). Si `/ready` no
     falla en 1-2 minutos, se anota y se para la prueba; la alternativa, detener el Replica Set, se decide antes con el
     equipo porque afecta a todos.
  3. Cada 15 s: `Get-IgSondas`, `Get-IgEndpoints`.
  4. Tras 2-3 minutos, restablecerla: `kubectl --context insightful-k3s apply -k k8s/game-logic` ⚠.
- **Esperado:**
  - `/ready` falla en las 3 réplicas: `Ready=False` y fuera de los endpoints, con **0 reinicios**, porque la liveness
    usa `/health`;
  - con `serverSelectionTimeoutMS=5000`, las operaciones fallan en unos 5 s en lugar de quedarse colgadas;
  - el gateway responde con error controlado;
  - al volver MongoDB, las réplicas vuelven a Ready sin intervención.
- **Evidencia:** CSV, `Get-IgSondas`, reinicios antes y después (`Get-IgDistribucion`), respuestas del gateway y
  eventos.
- **Aprueba si:** no hay reinicios de Game Logic y las 3 réplicas vuelven a Ready solas.
- **Falla si:** algún contenedor se reinicia, alguna réplica no vuelve, o el gateway se queda colgado más allá de su
  timeout.

---

## Resumen de criterios

| # | Prueba | Aprueba si | Necesita a infraestructura |
|---|---|---|---|
| 1 | Gateway en 3 nodos | 3/3 Ready en nodos distintos, 3 endpoints | No |
| 2 | Game Logic con el mismo MongoDB | Lecturas idénticas desde las 3 réplicas | MongoDB disponible |
| 3 | Reparto por los Services | Las 3 réplicas atienden (gateway, Botcito); reparto de Game Logic anotado | No |
| 4 | Pod borrado con tráfico | Nunca sin endpoints; vuelta a 3/3 | No |
| 5 | Pérdida de un nodo | Ningún Service replicado sin endpoints; hubs recreados | Sí |
| 6 | Hubs con 1 réplica | El hub vuelve solo; nunca dos a la vez | No |
| 7 | Reconexión y jugadas | Estado tras reconectar igual al confirmado | No (sí si se combina con 5) |
| 8 | MongoDB sin respuesta | 0 reinicios; vuelta a Ready sin intervención | No: se corta la red de Game Logic, no la base |

Los resultados se documentan en `docs/evidencias/fase3-k3s/README.md` con el mismo formato que la fase 2: lo esperado,
lo observado y el archivo de evidencia. Una prueba no ejecutada se deja como **pendiente**.
