#!/usr/bin/env bash
# Prueba P4 en un K3d LOCAL de varios nodos: apaga un nodo agente (docker stop de su contenedor, equivalente a cortar la
# corriente de un computador) y mide qué ven los clientes de los Services mientras el clúster reacciona.
#
#   bash k8s/pruebas/caida_nodo_k3d.sh <contexto-k3d> <nodo-agente> <gameId> [segundos-apagado] [segundos-después]
#
# - Solo para K3d: exige un contexto k3d-* que sea el activo y un nodo con rol de agente de ese clúster. Nunca toca el
#   nodo servidor. En el clúster de tres nodos la acción la hace infraestructura (PRUEBAS-3-NODOS.md, prueba 5).
# - Clientes, siempre contra los Services y desde Pods que NO están en el nodo que se apaga:
#     gateway     /health de api-gateway-component cada ~0,5 s desde prueba-como-reverse-proxy-web;
#     game-logic  GET de la partida <gameId> en game-logic-component cada ~0,5 s desde un Pod del gateway.
# - Registra cada 5 s el estado de los nodos, los endpoints listos y en qué nodo está cada Pod.
# - Al final vuelve a arrancar el nodo (docker start) y espera a que esté Ready.
# Salida: estado por la salida estándar; respuestas de los clientes en ./cliente-gateway.log y ./cliente-game-logic.log.
set -u

CTX=${1:?contexto k3d}; NODO=${2:?nodo agente}; GAME=${3:?gameId}; APAGADO=${4:-420}; DESPUES=${5:-120}
NS=insightfulgames
C="kubectl --context $CTX -n $NS"
ts() { date +%H:%M:%S.%3N; }

case "$CTX" in k3d-*) ;; *) echo "Solo para contextos de K3d (k3d-*): $CTX" >&2; exit 2 ;; esac
[ "$(kubectl config current-context)" = "$CTX" ] || { echo "El contexto activo no es $CTX" >&2; exit 2; }
ROL=$(kubectl --context "$CTX" get node "$NODO" -o jsonpath='{.metadata.labels.node-role\.kubernetes\.io/control-plane}' 2>/dev/null) \
  || { echo "El nodo $NODO no existe en $CTX" >&2; exit 2; }
[ -z "$ROL" ] || { echo "$NODO es el nodo servidor: esta prueba solo apaga agentes" >&2; exit 2; }
docker inspect "$NODO" >/dev/null 2>&1 || { echo "No hay un contenedor de Docker llamado $NODO" >&2; exit 2; }

nodo_de() { $C get pod "$1" -o jsonpath='{.spec.nodeName}'; }
[ "$(nodo_de prueba-como-reverse-proxy-web)" != "$NODO" ] || { echo "El Pod cliente está en $NODO: elegir otro nodo" >&2; exit 2; }
GW=""
for p in $($C get pods -l app.kubernetes.io/name=api-gateway-component -o jsonpath='{.items[*].metadata.name}'); do
  [ "$(nodo_de "$p")" != "$NODO" ] && GW=$p && break
done
[ -n "$GW" ] || { echo "Todos los Pods del gateway están en $NODO" >&2; exit 2; }

echo "$(ts) Nodo a apagar: $NODO. Clientes: prueba-como-reverse-proxy-web ($(nodo_de prueba-como-reverse-proxy-web)) y $GW ($(nodo_de "$GW"))"
FIN=$(( $(date +%s) + APAGADO + DESPUES + 30 ))

$C exec prueba-como-reverse-proxy-web -- sh -c "while [ \$(date +%s) -lt $FIN ]; do
  if wget -qO- -T 2 http://api-gateway-component:8080/health >/dev/null 2>&1; then r=OK; else r=FALLO; fi
  echo \"\$(date -u +%H:%M:%S) \$r\"; sleep 0.5; done" > cliente-gateway.log 2>&1 &
CG=$!
$C exec "$GW" -- python -c "
import time, urllib.request
while time.time() < $FIN:
    t = time.strftime('%H:%M:%S', time.gmtime())
    try:
        urllib.request.urlopen('http://game-logic-component:8082/internal/logic/games/$GAME', timeout=2); r = 'OK'
    except Exception as e:
        r = 'FALLO ' + type(e).__name__
    print(t, r, flush=True); time.sleep(0.5)
" > cliente-game-logic.log 2>&1 &
CL=$!

observar() {
  local nodos ep_gw ep_gl pods
  nodos=$(kubectl --context "$CTX" get nodes --no-headers -o 'custom-columns=N:.metadata.name,S:.status.conditions[?(@.type=="Ready")].status' \
          | awk '{sub(/k3d-[^-]*-[^-]*-/,"",$1); printf "%s:%s ", $1, ($2=="True"?"Ready":"NotReady")}')
  ep_gw=$($C get endpointslices -l kubernetes.io/service-name=api-gateway-component \
          -o jsonpath='{range .items[*].endpoints[*]}{.conditions.ready}{" "}{end}' | tr ' ' '\n' | grep -c true)
  ep_gl=$($C get endpointslices -l kubernetes.io/service-name=game-logic-component \
          -o jsonpath='{range .items[*].endpoints[*]}{.conditions.ready}{" "}{end}' | tr ' ' '\n' | grep -c true)
  pods=$($C get pods -l 'app.kubernetes.io/name in (api-gateway-component,game-logic-component)' --no-headers \
         -o custom-columns=N:.metadata.name,R:.status.containerStatuses[0].ready,H:.spec.nodeName,D:.metadata.deletionTimestamp \
         | awk '{n=$1; sub(/.*-/,"",n); h=$3; sub(/k3d-[^-]*-[^-]*-/,"",h); printf "%s@%s:%s%s ", n, h, ($2=="true"?"R":"-"), ($4!="<none>"?"(term)":"")}')
  echo "$(ts) nodos=[$nodos] endpoints gateway=$ep_gw game-logic=$ep_gl pods=[$pods]"
}

sleep 5; observar
T0=$(date +%s)
echo "$(ts) ACCION docker stop $NODO"
docker stop "$NODO" >/dev/null
while [ "$(date +%s)" -lt $((T0 + APAGADO)) ]; do observar; sleep 5; done
echo "$(ts) ACCION docker start $NODO"
docker start "$NODO" >/dev/null
T1=$(date +%s)
while [ "$(date +%s)" -lt $((T1 + DESPUES)) ]; do observar; sleep 5; done
wait $CG $CL
echo "Cliente gateway:    $(grep -c ' OK' cliente-gateway.log) OK, $(grep -c FALLO cliente-gateway.log) FALLO"
echo "Cliente Game Logic: $(grep -c ' OK' cliente-game-logic.log) OK, $(grep -c FALLO cliente-game-logic.log) FALLO"
