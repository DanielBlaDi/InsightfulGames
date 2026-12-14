# Pruebas

Ejecute los comandos desde la raíz del repositorio. Para pruebas de clúster, compruebe primero el contexto con `kubectl config current-context`.

## Validación estática

```bash
python3 -B k8s/validar_k8s.py --controles-negativos
```

El comprobador usa las plantillas. Para validar el perfil de una instalación, ejecute además [el renderizador](deployment.md#3-credenciales-imágenes-y-renderizado-temporal) con `--comprobar`.

## Clúster y segmentación

Use los Pods de prueba para consultar el gateway desde un origen autorizado y otro sin permiso:

```bash
NS=insightfulgames
kubectl get nodes
kubectl -n "$NS" get pods -o wide
kubectl apply -k k8s/pruebas/conectividad
kubectl -n "$NS" wait --for=condition=Ready pod \
  -l insightfulgames.io/prueba=conectividad --timeout=120s
kubectl -n "$NS" exec prueba-como-reverse-proxy-web -- \
  nslookup api-gateway-component.insightfulgames.svc.cluster.local
kubectl -n "$NS" exec prueba-como-reverse-proxy-web -- \
  wget -qO- -T 5 http://api-gateway-component:8080/health
kubectl -n "$NS" exec prueba-sin-permiso -- \
  wget -qO- -T 5 http://api-gateway-component:8080/health
```

El cliente autorizado debe resolver el nombre y obtener salud del gateway. El segundo cliente debe fallar por conexión. Si termina aquí, retire los Pods con `kubectl -n "$NS" delete pod -l insightfulgames.io/prueba=conectividad`.

## Sustitución de una réplica

Este ensayo termina un Pod del gateway. Confirme tres endpoints listos y seleccione una réplica activa. Use un entorno autorizado para la interrupción.

```bash
IG_REPO=$PWD
IG_CONTEXT=$(kubectl config current-context)
IG_P1=$(mktemp -d)
kubectl -n insightfulgames get pods -l app.kubernetes.io/name=api-gateway-component -o wide
read -r -p 'Pod del gateway para la prueba: ' IG_VICTIMA
(
  cd "$IG_P1" || exit
  set -o pipefail
  bash "$IG_REPO/k8s/pruebas/recuperacion_p1.sh" "$IG_CONTEXT" gateway "$IG_VICTIMA" 90 normal |
    tee recovery.txt
)
kubectl -n insightfulgames rollout status deploy/api-gateway-component --timeout=3m
kubectl -n insightfulgames delete pod -l insightfulgames.io/prueba=conectividad
```

Compare el mínimo de endpoints listos, el tiempo de recuperación y las respuestas de `cliente.log`. La sonda mide salud interna. Para probar el acceso de usuarios, use el punto de entrada HTTPS.

## Rendimiento

Siga el [protocolo de balanceo con k6](../performance/load-balancer/README.md) para comparar una y tres réplicas a través del WAF. Use la misma carga en ambos brazos y registre el estado de la red. Los [resultados del Prototipo 4](p4-readiness.md) incluyen una ejecución de referencia.

## Descubrimiento

El [ensayo de Game Logic](service-discovery.md) mide el registro y la retirada de endpoints y verifica el acceso por ambos gateways. Ejecútelo en un clúster aislado.

## Circuit Breaker e interoperabilidad

Los protocolos de [Circuit Breaker](circuit-breaker.md) y [PGN](pgn.md) definen los criterios y comandos para validar ambos patrones con tráfico HTTPS en un laboratorio K3s.

## Referencia de rendimiento en Compose

El entorno de Compose conserva sus propios [escenarios](../performance/README.md) y [resultados](../performance/resultados/). Son mediciones del entorno local.
