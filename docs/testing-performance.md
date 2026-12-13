# Pruebas y rendimiento del Prototipo 4

Ejecute las comprobaciones integradas en una ventana autorizada y con el contexto K3s de la [guía](deployment.md). Conserve resultados nuevos en un directorio separado del registro original. Las pruebas que crean o eliminan Pods requieren la autorización del operador.

## Validación estática

Con las dependencias de la guía y desde la raíz del repositorio:

```bash
python3 -B k8s/validar_k8s.py --controles-negativos
```

Revisa composición de etapas, Secrets, imágenes, rutas, TLS, políticas, roles de bases de datos y controles negativos. La admisión y el estado en ejecución se comprueban por separado.

## Clúster y segmentación

Ejecute el bloque desde la raíz. Sitúa los clientes de prueba en PC-B. El Pod autorizado puede consultar el Service del gateway y la IP de un Pod en PC-A. El cliente sin permiso debe fallar para este Service. Las sondas usan una imagen fijada y las etiquetas requeridas por las políticas. El selector del Service del proxy exige una etiqueta adicional, por lo que el Pod de prueba queda fuera del tráfico de aplicación.

```bash
NS=insightfulgames
IG_TEST_NODE=pc-b
IG_TARGET_NODE=pc-a
kubectl get nodes -o wide
kubectl -n "$NS" get pods -o wide

set -o pipefail
kubectl kustomize k8s/pruebas/conectividad |
  python3 -c '
import sys, yaml
objects = list(yaml.safe_load_all(sys.stdin))
for obj in objects:
    if obj and obj["kind"] == "Pod":
        obj["spec"].setdefault("nodeSelector", {})["kubernetes.io/hostname"] = sys.argv[1]
yaml.safe_dump_all(objects, sys.stdout, sort_keys=False)
' "$IG_TEST_NODE" | kubectl apply -f -

kubectl -n "$NS" wait --for=condition=Ready pod \
  -l insightfulgames.io/prueba=conectividad --timeout=120s
kubectl -n "$NS" get pod -l insightfulgames.io/prueba=conectividad -o wide
kubectl -n "$NS" exec prueba-como-reverse-proxy-web -- \
  nslookup api-gateway-component.insightfulgames.svc.cluster.local

IG_GW_IP=$(kubectl -n "$NS" get pods -l app.kubernetes.io/name=api-gateway-component \
  --field-selector "spec.nodeName=$IG_TARGET_NODE,status.phase=Running" \
  -o jsonpath='{.items[0].status.podIP}')
test -n "$IG_GW_IP"
kubectl -n "$NS" exec prueba-como-reverse-proxy-web -- \
  wget -qO- -T 5 "http://$IG_GW_IP:8080/health"
kubectl -n "$NS" exec prueba-como-reverse-proxy-web -- \
  wget -qO- -T 5 http://api-gateway-component:8080/health
if kubectl -n "$NS" exec prueba-sin-permiso -- \
  wget -qO- -T 5 http://api-gateway-component:8080/health; then
  printf '%s\n' 'Fallo de aislamiento: el cliente sin permiso alcanzó el gateway.' >&2
else
  printf '%s\n' 'Confirmar que el rechazo corresponde a la conexión y no a un fallo de kubectl exec.'
fi
```

Las pruebas de entrada web y móvil se ejecutan desde un cliente autorizado con la cadena de confianza del sistema. Use el hostname de la guía. Compruebe código HTTP, redirección, TLS y creación de partidas antes de iniciar un experimento de disponibilidad. [Comprobaciones del borde](deployment.md#etapa-5-infraestructura-de-entrada-segura) · [Casos históricos de clúster](../evidence/cluster/)

## Sustitución de una réplica

El ensayo elimina un Pod concreto por terminación normal. Compruebe tres endpoints preparados, tome una copia del estado inicial y seleccione el nombre actual de la copia que reside en PC-B. Mantenga el Pod de prueba autorizado creado antes. Evite ejecutar simultáneamente el ensayo Load Balancer, ya que ambos dependen de una población de réplicas controlada.

```bash
IG_REPO=$PWD
IG_P1=$(mktemp -d)
IG_CONTEXT=$(kubectl config current-context)
kubectl -n "$NS" get pods -l app.kubernetes.io/name=api-gateway-component -o wide |
  tee "$IG_P1/before.txt"
kubectl -n "$NS" get endpointslices -l kubernetes.io/service-name=api-gateway-component
read -r -p 'Pod Ready del gateway en PC-B que se eliminará: ' IG_VICTIMA
(
  cd "$IG_P1" || exit
  set -o pipefail
  bash "$IG_REPO/k8s/pruebas/recuperacion_p1.sh" "$IG_CONTEXT" gateway "$IG_VICTIMA" 90 normal |
    tee "$IG_P1/recovery.txt"
)
kubectl -n "$NS" rollout status deploy/api-gateway-component --timeout=3m
kubectl -n "$NS" get endpointslices -l kubernetes.io/service-name=api-gateway-component
kubectl -n "$NS" delete pod -l insightfulgames.io/prueba=conectividad
```

El script conserva `cliente.log` en el directorio temporal y registra el mínimo de endpoints y la primera vuelta a tres. Mantenga los tiempos y fallos observados. El muestreo del Service interno cubre `/health`, con alcance distinto de un flujo autenticado por HTTPS o una partida completa. [Resultados de recuperación](p4-readiness.md#recuperación-del-gateway-web)

## Balanceo de carga

El [protocolo de k6](../performance/load-balancer/README.md) documenta los comandos exactos, perfiles HTTP y WSS, capturas de red y recursos, comparaciones y restauración. Hace pasar el tráfico por el HTTPS real y compara brazos de una y tres copias con tasas ofrecidas y mezcla HTTP idénticas. Los recuentos por Pod excluyen sondas. La reutilización de conexiones y la afinidad de WebSocket se analizan de forma separada. La ejecución de referencia completó los 12 ensayos HTTP y restauró tres réplicas. La evaluación registra el estado de la red y el alcance de la atribución. El análisis del rendimiento se reserva para el informe académico. [Ejecución registrada](p4-readiness.md#ejecución-del-balanceo-http)

## Pruebas de componentes

Ejecute cada comando desde la raíz, con las dependencias de desarrollo de su componente instaladas.

| Componente | Comando |
|---|---|
| Gateway web | `(cd backend/api-gateway && python3 -m pytest -q)` |
| Gateway móvil | `(cd backend/api-gateway-mobile && python3 -m pytest -q)` |
| Tutor | `(cd backend/tutor-component && python3 -m pytest -q)` |
| Frontend | `(cd frontend && npm test && npm run build && npm run lint)` |
| Multiplayer | `(cd backend/multiplayer-component && go test ./...)` |
| Game Logic | `(cd backend/GameLogic && ./gradlew test)` |
| Timeout Worker | `(cd backend/timeout-worker && ./gradlew test)` |
| Auth | `(cd backend/auth-component && mvn test)` |
| Profile/Stats | `(cd backend/profile-stats-component && mvn test)` |

## Referencia de rendimiento en Compose

Los resúmenes históricos de `performance/resultados/` se registraron en un único portátil con Docker Desktop. La ejecución compartida con el generador y la paginación de Windows limitan la comparación con K3s. Las cargas usaron HTTPS con clientes web y móvil. El escenario de login figura en el ejecutor y carece de un resumen versionado.

| Prueba | Usuarios virtuales máximos | Solicitudes | Fallos HTTP | Comprobaciones superadas | p95 HTTP |
|---|---:|---:|---:|---:|---:|
| Humo | 2 | 99 | 0 % | 100 % | 719 ms |
| Carga | 40 | 9.810 | 0,316 % | 99,61 % | 417 ms |
| Estrés | 300 | 61.749 | 1,466 % | 98,49 % | 3.435 ms |
| Pico | 200 | 12.687 | 0 % | 100 % | 127 ms |

La prueba de Botcito con 12 usuarios virtuales registró 709 solicitudes HTTP, 0 % de fallos y 356 comprobaciones correctas. El p95 del evento `ws_jugada_aplicada` fue aproximadamente 67,7 ms y el p99, 579,4 ms. El escenario de estrés quedó fuera de los umbrales registrados de menos de 1 % de fallos y más de 99 % de comprobaciones correctas. [Ejecución histórica](../performance/README.md) · [Resúmenes](../performance/resultados/) · [Entorno Compose](archive/compose-prototipo-3.md)
