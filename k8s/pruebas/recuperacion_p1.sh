#!/usr/bin/env bash
# Prueba P1 (K3S.md, sección 8): borra UN Pod de un componente replicado y mide la recuperación.
#
#   bash k8s/pruebas/recuperacion_p1.sh <contexto> <gateway|botcito> <pod> [segundos] [normal|forzado]
#
# - Exige el contexto de forma explícita y se niega si no es el activo: nunca actúa sobre otro clúster.
# - La única acción que cambia algo es el borrado de <pod>, una vez. Todo lo demás es lectura.
# - El cliente llama al Service (nunca a un Pod concreto) desde un Pod que la NetworkPolicy autoriza:
#     gateway  /health cada ~0,25 s desde "prueba-como-reverse-proxy-web" (k8s/pruebas/conectividad).
#     botcito  /health y una jugada real (POST /best-move, nivel 1, la llamada del gateway) cada ~0,5 s desde
#              un Pod del gateway, el único cliente permitido de botcito-component.
# - Escribe por la salida estándar el estado (réplicas listas, endpoints listos, Pods) y deja las respuestas del
#   cliente en ./cliente.log. Las marcas exactas de creación y Ready se leen después del API server.
# - "forzado" usa --grace-period=0 --force: simula un proceso que muere sin apagado ordenado.
set -u
CTX=${1:?contexto}; COMP=${2:?gateway|botcito}; POD=${3:?pod}; DUR=${4:-60}; MODO=${5:-normal}
[ "$(kubectl config current-context)" = "$CTX" ] || { echo "El contexto activo no es $CTX; no se hace nada." >&2; exit 2; }
C="kubectl --context $CTX -n insightfulgames"
case "$COMP" in
  gateway) APP=api-gateway-component ;;
  botcito) APP=botcito-component ;;
  *) echo "Componente desconocido: $COMP (gateway|botcito)" >&2; exit 2 ;;
esac
[ "$($C get pod "$POD" -o jsonpath='{.metadata.labels.app\.kubernetes\.io/name}' 2>/dev/null)" = "$APP" ] \
  || { echo "$POD no es un Pod de $APP; no se hace nada." >&2; exit 2; }
EXTRA=""; [ "$MODO" = "forzado" ] && EXTRA="--grace-period=0 --force"
ts() { date +%H:%M:%S.%3N; }

if [ "$COMP" = gateway ]; then
  $C get pod prueba-como-reverse-proxy-web >/dev/null || { echo "Falta el Pod cliente (k8s/pruebas/conectividad)." >&2; exit 2; }
  ( $C exec prueba-como-reverse-proxy-web -- sh -c "i=0; while [ \$i -lt $((DUR*4)) ]; do if wget -qO- -T 2 http://api-gateway-component:8080/health >/dev/null 2>&1; then echo OK; else echo FALLO; fi; i=\$((i+1)); usleep 250000; done" \
    | while read -r r; do echo "$(ts) cliente $r"; done ) > cliente.log 2>&1 &
else
  CLIENTE_POD=$($C get pod -l app.kubernetes.io/name=api-gateway-component --field-selector=status.phase=Running \
                -o jsonpath='{.items[0].metadata.name}')
  [ -n "$CLIENTE_POD" ] || { echo "No hay un Pod del gateway para hacer de cliente." >&2; exit 2; }
  echo "Cliente: $CLIENTE_POD (gateway) -> Service botcito-component:8086"
  # Posición inicial tras 1.e4: el motor debe devolver una jugada legal de las negras.
  ( $C exec "$CLIENTE_POD" -- python -u -c "
import json, time, urllib.request
FEN = 'rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1'
def call(req, t):
    try:
        with urllib.request.urlopen(req, timeout=t) as r:
            return 'OK', json.loads(r.read())
    except Exception as e:
        return 'FALLO', type(e).__name__
fin = time.time() + $DUR
while time.time() < fin:
    h, _ = call('http://botcito-component:8086/health', 2)
    body = json.dumps({'fen': FEN, 'level': 1}).encode()
    req = urllib.request.Request('http://botcito-component:8086/best-move', body, {'Content-Type': 'application/json'})
    m, d = call(req, 5)
    print(time.strftime('%H:%M:%S') + '.%03d' % (time.time() % 1 * 1000), 'health', h, 'jugada', m, d.get('uci') if isinstance(d, dict) else d)
    time.sleep(0.5)
" | while read -r r; do echo "$(ts) $r"; done ) > cliente.log 2>&1 &   # hora local; la del Pod es UTC
fi
CLIENTE=$!

observar() {
  local r ep pods
  r=$($C get deploy "$APP" -o jsonpath='{.status.readyReplicas}/{.status.replicas}')
  ep=$($C get endpointslices -l kubernetes.io/service-name="$APP" \
        -o jsonpath='{range .items[*].endpoints[*]}{.conditions.ready}{" "}{end}' | tr ' ' '\n' | grep -c true)
  pods=$($C get pods -l app.kubernetes.io/name="$APP" --no-headers \
        -o custom-columns=N:.metadata.name,R:.status.containerStatuses[0].ready,D:.metadata.deletionTimestamp \
        | awk '{s=$1; sub(/.*-/,"",s); printf "%s:%s%s ", s, ($2=="true"?"R":"-"), ($3!="<none>"?"(term)":"")}')
  echo "$(ts) ready=$r endpoints_listos=$ep pods=[$pods]"
}

sleep 3; observar; observar
T0=$(date +%s)
echo "$(ts) ACCION kubectl delete pod $POD --wait=false $EXTRA"
$C delete pod "$POD" --wait=false $EXTRA
while [ "$(date +%s)" -lt $((T0 + DUR - 5)) ]; do observar; sleep 0.3; done
wait $CLIENTE
# Una línea puede tener /health correcto y la jugada fallida: se cuentan por separado.
if [ "$COMP" = botcito ]; then
  echo "Cliente: $(wc -l < cliente.log) líneas; /health con fallo: $(grep -c 'health FALLO' cliente.log); /best-move con fallo: $(grep -c 'jugada FALLO' cliente.log)"
else
  echo "Cliente: $(grep -c ' OK' cliente.log) líneas con OK, $(grep -c 'FALLO' cliente.log) líneas con FALLO"
fi
