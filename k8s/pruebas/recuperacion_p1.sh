#!/usr/bin/env bash
# Prueba P1 (K3S.md, sección 8): borra UN Pod del gateway web y mide la recuperación.
#
#   bash k8s/pruebas/recuperacion_p1.sh <contexto> <pod> [segundos] [normal|forzado]
#
# - Exige el contexto de forma explícita y se niega si no es el activo: nunca actúa sobre otro clúster.
# - La única acción que cambia algo es el borrado de <pod>, una vez. Todo lo demás es lectura.
# - Cliente: /health a través del Service cada ~0,25 s desde el Pod "prueba-como-reverse-proxy-web"
#   (k8s/pruebas/conectividad), el único al que la NetworkPolicy deja llamar al gateway. Debe existir antes.
# - Escribe por la salida estándar el estado (réplicas listas, endpoints listos, Pods) y deja las respuestas del
#   cliente en ./cliente.log. Las marcas exactas de creación y Ready se leen después del API server.
# - "forzado" usa --grace-period=0 --force: simula un proceso que muere sin apagado ordenado.
set -u
CTX=${1:?contexto}; POD=${2:?pod}; DUR=${3:-60}; MODO=${4:-normal}
[ "$(kubectl config current-context)" = "$CTX" ] || { echo "El contexto activo no es $CTX; no se hace nada." >&2; exit 2; }
C="kubectl --context $CTX -n insightfulgames"
[ "$($C get pod "$POD" -o jsonpath='{.metadata.labels.app\.kubernetes\.io/name}' 2>/dev/null)" = "api-gateway-component" ] \
  || { echo "$POD no es un Pod del gateway web; no se hace nada." >&2; exit 2; }
$C get pod prueba-como-reverse-proxy-web >/dev/null || { echo "Falta el Pod cliente (k8s/pruebas/conectividad)." >&2; exit 2; }
EXTRA=""; [ "$MODO" = "forzado" ] && EXTRA="--grace-period=0 --force"
ts() { date +%H:%M:%S.%3N; }

( $C exec prueba-como-reverse-proxy-web -- sh -c "i=0; while [ \$i -lt $((DUR*4)) ]; do if wget -qO- -T 2 http://api-gateway-component:8080/health >/dev/null 2>&1; then echo OK; else echo FALLO; fi; i=\$((i+1)); usleep 250000; done" \
  | while read -r r; do echo "$(ts) cliente $r"; done ) > cliente.log 2>&1 &
CLIENTE=$!

observar() {
  local r ep pods
  r=$($C get deploy api-gateway-component -o jsonpath='{.status.readyReplicas}/{.status.replicas}')
  ep=$($C get endpointslices -l kubernetes.io/service-name=api-gateway-component \
        -o jsonpath='{range .items[*].endpoints[*]}{.conditions.ready}{" "}{end}' | tr ' ' '\n' | grep -c true)
  pods=$($C get pods -l app.kubernetes.io/name=api-gateway-component --no-headers \
        -o custom-columns=N:.metadata.name,R:.status.containerStatuses[0].ready,D:.metadata.deletionTimestamp \
        | awk '{s=$1; sub(/.*-/,"",s); printf "%s:%s%s ", s, ($2=="true"?"R":"-"), ($3!="<none>"?"(term)":"")}')
  echo "$(ts) ready=$r endpoints_listos=$ep pods=[$pods]"
}

sleep 2; observar; observar
T0=$(date +%s)
echo "$(ts) ACCION kubectl delete pod $POD --wait=false $EXTRA"
$C delete pod "$POD" --wait=false $EXTRA
while [ "$(date +%s)" -lt $((T0 + DUR - 4)) ]; do observar; sleep 0.3; done
wait $CLIENTE
echo "Cliente: $(grep -c ' OK$' cliente.log) OK, $(grep -c ' FALLO$' cliente.log) FALLO"
