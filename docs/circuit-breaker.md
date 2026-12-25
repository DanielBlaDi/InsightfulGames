# Circuit Breaker en los gateways

El escenario de fiabilidad 4 induce un bloqueo de Profile/Stats. Tras varios intentos fallidos, los gateways deben devolver `503 SERVICES_UNAVAILABLE` sin contactar de nuevo al destino. Game Logic debe seguir disponible y Profile/Stats debe recuperarse automáticamente. El protocolo original compara el mismo fallo con el circuito activo e inactivo. [Escenario original en Git](https://github.com/DanielBlaDi/InsightfulGames/blob/31072db/backend/api-gateway/escenarios/medir_circuit_breaker.py)

Se adaptó el circuito del conector HTTP compartido. Cada proceso mantiene un circuito por servicio lógico. Kubernetes conserva el destino por DNS y puede asignar una conexión nueva a otro Pod. El circuito protege al gateway frente a fallos del destino, mientras que la sonda de disponibilidad y los EndpointSlices retiran réplicas concretas. Un fallo aislado puede contribuir al umbral de un gateway aunque existan otros endpoints listos. Los tres gateways web pueden abrir y recuperar sus circuitos en momentos distintos. Un reinicio pierde los contadores. Un registro distribuido sincronizaría ese estado al coste de otra dependencia y de propagar el bloqueo a procesos que sí logran alcanzar el servicio.

| Ajuste | Valor inicial en K3s |
|---|---:|
| `CB_FAILURE_THRESHOLD` | 5 fallos consecutivos, 0 para el control desactivado |
| `CB_OPEN_SECONDS` | 10 s antes de admitir una prueba |
| `HTTP_CONNECT_TIMEOUT` | 3 s para establecer la conexión, 0 para usar el límite de la llamada |
| `HTTP_TIMEOUT` | 15 s de plazo total en las llamadas ordinarias |

Cuentan los fallos de transporte, el vencimiento del plazo y los HTTP 500, 502, 503 y 504. Las respuestas de capacidad de Botcito y el 429 de Throttling indican que el servicio responde. Los conflictos de versión y otros 4xx conservan su contrato. La cancelación y el agotamiento explícito del pool local no incrementan el contador. En estado semiabierto se admite una sola llamada. Su éxito cierra el circuito y su fallo vuelve a abrirlo. Una respuesta de una generación anterior no puede decidir la recuperación. El gateway realiza un solo intento por operación para conservar las garantías de escritura. Las acciones HTTP de una sesión WebSocket atraviesan el conector. La apertura del túnel WSS conserva su timeout y su control de acceso propios. [Timeouts HTTPX](https://www.python-httpx.org/advanced/timeouts/)

## Validación en K3s

Use un clúster aislado con la revisión de ambos gateways, tres réplicas web, una móvil y las entradas HTTPS del perfil. Para cada brazo, configure `CB_FAILURE_THRESHOLD` a 5 o 0 en ambos Deployments con `kubectl set env`, espere los rollouts y compruebe que las cuatro réplicas están listas. Use el mismo origen, cuenta, duración y método de fallo. Los valores del ConfigMap se recuperan eliminando el override con `kubectl set env ... CB_FAILURE_THRESHOLD-`.

```bash
lab() { kubectl --context "$IG_LAB" -n insightfulgames "$@"; }
policy=profile-stats-component-ingress
umask 077
IG_CB=$(mktemp -d)
lab get networkpolicy "$policy" -o json > "$IG_CB/policy.json"
restore_policy() {
  lab patch networkpolicy "$policy" --type=merge \
    -p "$(jq -c '{spec:{ingress:.spec.ingress}}' "$IG_CB/policy.json")"
}
trap 'restore_policy; rm -f -- "$IG_CB/session.json" "$IG_CB/policy.json"; rmdir -- "$IG_CB"' EXIT
python3 -B performance/load-balancer/session.py --origin "$IG_ORIGIN" --output "$IG_CB/session.json"
arm=activo  # En el segundo brazo use desactivado y umbral 0.
capture() {
  python3 -B k8s/pruebas/circuit_breaker.py --origin "$IG_ORIGIN" \
    --session "$IG_CB/session.json" --phase "$1" --count "$2" \
    --output "out/circuit-breaker/$arm-$1.json"
}
capture baseline 5
lab patch networkpolicy "$policy" --type=merge -p '{"spec":{"ingress":[]}}'
sleep 8
capture fault 24
date -u '+%FT%TZ'
restore_policy
capture recovery 40
lab logs -l app.kubernetes.io/name=api-gateway-component --prefix --since=15m --max-log-requests=5 \
  | sed -n '/circuito profile:/p'
lab logs deployment/api-gateway-mobile --since=15m | sed -n '/circuito profile:/p'
```

El fallo retira temporalmente un permiso de entrada a Profile/Stats. NetworkPolicy combina los permisos concedidos por todas las políticas aplicables, así que una política vacía adicional no produciría este bloqueo. Si el CNI permite que una conexión existente siga abierta o el tráfico nunca se bloquea, descarte ese ensayo. El brazo desactivado debe mostrar intentos de red en todas las consultas de Profile/Stats. El brazo activo debe mostrar transiciones por réplica y respuestas rápidas una vez abierto el circuito de ese Pod. Use **< 500 ms** como criterio operativo para esas respuestas con red estable y documente los tiempos de red por separado. Game Logic debe continuar entregando HTTP 200. Tras devolver el permiso, compare el tiempo hasta el primer 200 por entrada y confirme el cierre en los logs. El plazo de 10 s se mide desde la apertura de cada circuito, no desde la restauración.

La [evidencia original](evidencias/resultados-circuit-breaker.json) procede de Compose. Los brazos registran estímulos distintos y no permiten afirmar aprovechamiento del circuito en tres réplicas K3s. Las pruebas actuales cubren estados, resultados tardíos, cancelación, aislamiento, códigos HTTP y plazos. Queda pendiente el ensayo del clúster.
