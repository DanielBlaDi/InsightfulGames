# Protección de capacidad de Game Logic

Game Logic ejecuta operaciones de ajedrez y guarda los cambios en MongoDB. El objetivo es rechazar el exceso de trabajo rápidamente durante una ráfaga para conservar capacidad para las solicitudes admitidas. El limitador se aplica en el servicio para cubrir las operaciones que llegan por HTTP y WebSocket a través de los gateways, así como las llamadas internas que usan las mismas rutas.

| Operación | Admisiones por periodo y por proceso |
|---|---:|
| Crear una partida | 10 por 30 s |
| Jugar u ofrecer tablas | 10 por 10 s, compartidas entre las dos operaciones |

Se conserva el algoritmo de Resilience4j, con un limitador en memoria por cupo y espera de cero segundos. La integración usa la biblioteca `resilience4j-ratelimiter:2.4.0` directamente con Spring Boot 4.1.1. La llamada explícita permite recuperar una creación idempotente ya persistida aunque se haya agotado su cupo. Para las operaciones nuevas, el rechazo precede a las escrituras y a la publicación de eventos. Las operaciones admitidas siguen sujetas a las validaciones, control de versión y restricciones de persistencia existentes. Una solicitud admitida consume un permiso aunque la lógica de juego determine luego que es inválida.

En HTTP se devuelve `429 TOO_MANY_REQUESTS` en el contrato de errores de la aplicación. Una jugada rechazada por WebSocket recibe `move_rejected` y una oferta de tablas rechazada recibe `error`. Ambos mensajes conservan el código y la conexión puede continuar. El NGINX del borde mantiene su límite de seguridad por IP para registro e inicio de sesión y el WAF sigue inspeccionando el tráfico. [Reglas web](../../backend/reverse-proxy/nginx/web.conf.template) · [Reglas móviles](../../backend/reverse-proxy/nginx/mobile.conf.template)

Se consideró limitar en el gateway, donde se conoce la identidad del usuario, pero allí quedarían fuera las llamadas internas y el cupo dependería de las réplicas del gateway. También se consideró un contador distribuido, que permitiría un cupo global y cuotas por usuario a cambio de otra dependencia en cada solicitud y de definir qué ocurre si esa dependencia falla. Los cupos locales conservan la escala horizontal con coste bajo. Reiniciar un Pod reinicia sus cupos y cada Pod tiene sus propios periodos. El reparto del Service y la reutilización de conexiones pueden saturar un proceso mientras otro conserva cupo. El límite observado por un cliente puede variar entre solicitudes.

## Configuración

El [ConfigMap](../../k8s/game-logic/configmap.yaml) habilita el limitador en Kubernetes. Al ejecutar Game Logic fuera de Kubernetes, el valor predeterminado es `false`. Las variables siguientes se leen al arrancar. Tras editar el ConfigMap, reinicie el Deployment para aplicar los valores.

| Variable | Valor inicial en Kubernetes |
|---|---:|
| `GAME_LOGIC_THROTTLING_ENABLED` | `true` |
| `GAME_LOGIC_THROTTLING_CREATION_LIMIT` | `10` |
| `GAME_LOGIC_THROTTLING_CREATION_PERIOD_SECONDS` | `30` |
| `GAME_LOGIC_THROTTLING_MOVEMENT_LIMIT` | `10` |
| `GAME_LOGIC_THROTTLING_MOVEMENT_PERIOD_SECONDS` | `10` |

## Preparar el laboratorio

Use un clúster aislado con cuentas y datos de prueba y siga la [guía de K3s](../../docs/deployment.md). Mantenga tres Pods de Game Logic, tres gateways web y un gateway móvil en ambos brazos, con el WAF, TLS y las NetworkPolicies instalados. Ejecute k6 desde el mismo PC-A del laboratorio en todos los ensayos. Necesita Python 3.10 o posterior, k6, kubectl, ping y métricas de recursos accesibles mediante `kubectl top`. Pause los demás ensayos y registre la topología y la carga de fondo.

Construya las dos imágenes desde la raíz. Introduzca los repositorios del registro autorizado sin etiqueta. Ejecute las dos líneas de publicación cuando tenga autorización.

```bash
read -r -p 'Repositorio de imagen de Game Logic: ' IG_LOGIC_REPO
read -r -p 'Repositorio de imagen del gateway web: ' IG_WEB_REPO
read -r -p 'Etiqueta única de la revisión en pruebas: ' IG_TAG
podman build -t "$IG_LOGIC_REPO:$IG_TAG" backend/GameLogic
podman build -f backend/api-gateway/Dockerfile -t "$IG_WEB_REPO:$IG_TAG" backend

podman push "$IG_LOGIC_REPO:$IG_TAG"
podman push "$IG_WEB_REPO:$IG_TAG"
IG_LOGIC=$(skopeo inspect --format '{{.Digest}}' "docker://$IG_LOGIC_REPO:$IG_TAG")
IG_WEB=$(skopeo inspect --format '{{.Digest}}' "docker://$IG_WEB_REPO:$IG_TAG")
IG_LOGIC_IMAGE="$IG_LOGIC_REPO@$IG_LOGIC"
IG_WEB_IMAGE="$IG_WEB_REPO@$IG_WEB"
```

En el clúster aislado, aplique primero el perfil con los servicios del proyecto. Compruebe el contexto, elija el origen de ese perfil y aplique las dos imágenes por digest. La nueva imagen web incorpora el mapeo de errores WebSocket.

```bash
read -r -p 'Contexto exclusivo del laboratorio: ' IG_LAB
read -r -p 'Origen MagicDNS del laboratorio (https://…:30443): ' IG_ORIGIN
read -r -p 'IPv4 Tailscale del otro nodo: ' IG_PEER_IP
kubectl --context "$IG_LAB" get nodes -o wide
lab() { kubectl --context "$IG_LAB" -n insightfulgames "$@"; }
lab label namespace insightfulgames testing.insightfulgames/throttling=true --overwrite
lab apply --dry-run=server --validate=strict -f k8s/game-logic/configmap.yaml
lab apply -f k8s/game-logic/configmap.yaml
lab set image deployment/game-logic-component game-logic="$IG_LOGIC_IMAGE" esperar-mongo="$IG_LOGIC_IMAGE"
lab set image deployment/api-gateway-component api-gateway="$IG_WEB_IMAGE"
lab rollout status deployment/game-logic-component --timeout=270s
lab rollout status deployment/api-gateway-component --timeout=270s
lab get deployment game-logic-component api-gateway-component api-gateway-mobile
lab top pods -l app.kubernetes.io/name=game-logic-component --containers
ping -n -c 60 "$IG_PEER_IP"
```

Si cambia umbrales después de instalar la imagen, aplique el ConfigMap y ejecute `lab rollout restart deployment/game-logic-component` seguido de `lab rollout status deployment/game-logic-component --timeout=270s`.

## Ejecutar y comparar

El [ejecutor](run.py) alterna desactivado, activado, activado y desactivado por operación. Mantiene una tasa de llegada fija e igual en ambos brazos. Con los valores predeterminados propone 120 creaciones/min durante 90 s y 240 jugadas/min durante 60 s por ensayo. La creación entra por el WAF web con cookie. La jugada entra por el WAF móvil con Bearer, sobre una partida local privada sin reloj, en versión 0 y con la misma jugada legal `e2e4`. El ejecutor prepara todas las partidas de movimiento con el limitador apagado y asigna una partida única a cada intento. k6 reutiliza conexiones y no reintenta las acciones. [Tasa de llegada constante en k6](https://grafana.com/docs/k6/latest/using-k6/scenarios/executors/constant-arrival-rate/)

Use una sesión por cuenta sintética y repita la opción `--session`. La tasa de creación implica un mínimo de 30 cuentas para 120/min o tres para 12/min. El ejecutor reparte las solicitudes entre cuentas y conserva un margen frente a la cuota de seguridad. Cada jugada usa la cuenta propietaria de la partida preparada. Renueve las sesiones antes de iniciar un ensayo largo.

```bash
# Mostrar el plan sin credenciales ni conexión al clúster.
python3 -B performance/throttling/run.py

# Ejecutar solo en el laboratorio preparado.
umask 077
IG_SESSION=$(mktemp -d)
trap 'rm -f -- "$IG_SESSION"/session-*.json; rmdir -- "$IG_SESSION"' EXIT
IG_SESSIONS=()
for i in $(seq 1 30); do
  python3 -B performance/load-balancer/session.py --origin "$IG_ORIGIN" \
    --output "$IG_SESSION/session-$i.json" || break
  IG_SESSIONS+=(--session "$IG_SESSION/session-$i.json")
done

# Control de tráfico bajo, para verificar admisión con el interruptor activo.
python3 -B performance/throttling/run.py --execute --test-context "$IG_LAB" \
  --origin "$IG_ORIGIN" --peer-ip "$IG_PEER_IP" "${IG_SESSIONS[@]}" \
  --image "$IG_LOGIC_IMAGE" --creation-rate 12 --movement-rate 30

# Crear una sesión nueva si la anterior está próxima a vencer.
python3 -B performance/throttling/run.py --execute --test-context "$IG_LAB" \
  --origin "$IG_ORIGIN" --peer-ip "$IG_PEER_IP" "${IG_SESSIONS[@]}" \
  --image "$IG_LOGIC_IMAGE"
```

El ejecutor comprueba el origen, el digest y el número de réplicas. Entre ensayos espera a que finalice el rollout y transcurra al menos el periodo de cupo más largo. Al terminar o interrumpir con Ctrl-C, repone el ajuste previo del Deployment, incluida la ausencia de un ajuste explícito. Los resultados quedan en un directorio privado bajo `out/throttling/`, ignorado por Git. Incluyen muestra por solicitud, percentiles, estados HTTP, iteraciones descartadas, observaciones de red y CPU/RAM de los Pods. El tiempo de solicitud del escenario se mide desde antes de iniciar la llamada HTTPS hasta recibir su respuesta. La sesión y los UUID de preparación se mantienen fuera del repositorio.

Compare ambos pares de cada operación. Separe el rendimiento útil (`accepted` por segundo durante la ventana ofrecida), las respuestas de cupo (`limited`) y los errores inesperados. Informe p50, p95 y p99 por resultado, además del máximo exigido por los escenarios. Un `429` del borde que carece del código de Game Logic se registra como inesperado. Informe las observaciones de CPU y memoria por Pod, junto con la pérdida y RTT por brazo. Trate las muestras sin métricas como incompletas. Repita el ensayo si cambian los Pods durante un brazo, cambia la distribución por nodo, faltan iteraciones o hay diferencias de red que impidan comparar. Como regla operativa del laboratorio, revise cualquier pérdida de paquetes o RTT superior a 500 ms y publique los brazos afectados por separado.

### Criterios de aceptación

| Escenario | Criterio |
|---|---|
| Creación en ráfaga | Con cupo activo, se observan creaciones `201` y rechazos `429 TOO_MANY_REQUESTS`. Cada respuesta aceptada o rechazada por cupo tarda menos de 500 ms. Con cupo apagado y la misma tasa no se observan rechazos de Game Logic. |
| Jugadas en ráfaga | Se observan tanto jugadas `200` como rechazos de cupo con el límite activo, y cada respuesta tarda menos de 500 ms. El control apagado usa la misma tasa y no produce rechazos de cupo. Las pruebas automatizadas verifican que la oferta de tablas consume ese mismo cupo. |
| Tráfico bajo y recuperación | En el control de baja tasa, ambos modos admiten la carga válida sin rechazos de cupo. La prueba con reloj controlado comprueba que cada cupo vuelve a admitir al renovarse. |
| Integridad y contrato | Se conservan versión y eventos para las operaciones rechazadas y se recupera el resultado de una creación idempotente ya guardada. Las pruebas comprueban HTTP y los mensajes WebSocket en una conexión abierta. |

Los dos escenarios de rendimiento requieren cero iteraciones descartadas y cero errores ajenos al cupo. El ensayo compara el efecto bajo las condiciones observadas. El protocolo HTTP no mide la latencia de WSS, el volumen máximo de toda la plataforma ni el comportamiento durante un fallo de nodo.

Si se pierde el proceso antes de la restauración, consulte `original_override` en `plan.json`. Use el siguiente bloque si el ajuste previo estaba ausente.

```bash
lab set env deployment/game-logic-component --containers=game-logic GAME_LOGIC_THROTTLING_ENABLED-
lab rollout status deployment/game-logic-component --timeout=270s
lab get deployment game-logic-component api-gateway-component api-gateway-mobile
```

Si `original_override` era `true` o `false`, use `GAME_LOGIC_THROTTLING_ENABLED=<valor previo>` en el primer comando. Retire la etiqueta del namespace con `lab label namespace insightfulgames testing.insightfulgames/throttling-`. Las partidas generadas pertenecen a la base del laboratorio y se conservan allí hasta su limpieza habitual.

## Evidencia disponible

Los commits originales `8c9f434` y `4795d26` de `origin/Throttling` siguen disponibles en Git. Las capturas se conservan en el documento original `Arquisoft_2D/Prototipo 4/p4_2d.docx`, recursos `word/media/image34.png` y `word/media/image21.png`. Registran resultados funcionales de MockMvc con una sola instancia. Los milisegundos se calcularon desde el inicio del ensayo e incluyen pausas explícitas en el de jugadas. Esos datos no permiten evaluar el umbral de 500 ms por solicitud ni extrapolar el comportamiento detrás del WAF y de tres réplicas.

Las pruebas de esta integración cubren agotamiento, renovación por reloj controlado, llamadas concurrentes, cuotas independientes entre procesos, cuota compartida, ausencia de escrituras y eventos tras rechazo, repetición idempotente y propagación HTTP y WebSocket. La evaluación de rendimiento en Kubernetes queda pendiente de ejecutar.
