# Evidencias de la fase 2: K3d local de un nodo

Pruebas del 2026-12-12 (19:00 a 19:30, hora de Colombia, UTC-5) sobre la rama `feature/k8s-k3s`. **Lo probado es la
recuperación de Pods dentro de un nodo. La supervivencia ante la caída de un computador sigue pendiente** del clúster
de tres nodos.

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
- **P1 solo sobre el gateway.** En Botcito se comprobó el despliegue, pero no se borró ningún Pod.
- **El cliente solo pide `/health`:** no mide peticiones largas ni WebSockets abiertos durante el borrado.
- **La etiqueta `dev` sigue pendiente (M4).**

## 5. Estado en que queda el clúster

Quedan desplegados, según el repositorio:
- `api-gateway-component` (3);
- `botcito-component` (3);
- `botcito-analysis-component` (3);
- el ConfigMap del origen público y el Secret de prueba.

Los Pods `prueba-replicacion` del namespace `default`, que no son de esta prueba, no se tocaron. Para retirarlo todo:
`kubectl --context k3d-insightful-test delete -k k8s/comun` (borra el namespace, el Secret incluido).

## 6. Cómo repetirlo

Están en K3S.md, sección 12:
- los comandos de construcción e importación;
- `k8s/pruebas/ws_origen.py`, para el origen WebSocket;
- `k8s/pruebas/recuperacion_p1.sh`, para P1: exige el contexto explícito y borra un solo Pod.
