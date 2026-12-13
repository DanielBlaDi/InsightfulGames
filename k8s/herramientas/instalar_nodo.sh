#!/usr/bin/env bash
# Instala K3s en este equipo como PC-A (control plane y entrada) o como PC-B / PC-C (workers), unidos por Tailscale.
#
#   sudo bash k8s/herramientas/instalar_nodo.sh pc-a --simular          # muestra lo que haría, sin cambiar nada
#   sudo bash k8s/herramientas/instalar_nodo.sh pc-a
#   sudo bash k8s/herramientas/instalar_nodo.sh pc-b --token-file /ruta/node-token [--ip-pc-a 100.x.y.z]
#
# Antes: Tailscale conectado (tailscale up --hostname pc-a|pc-b|pc-c) y comprobar_nodo.sh sin fallos.
# Pasos (k8s/ACCESO.md, secciones 1 y 2; k8s/DESPLIEGUE-3-PCS.md, fase 5):
#   1. Rellena /etc/rancher/k3s/config.yaml desde k8s/nodos/<pc>.config.yaml con la IP de Tailscale de este equipo
#      (y la de PC-A en los workers). Si la plantilla ya está completada, comprueba que la IP coincide.
#   2. Workers: copia el token a /etc/rancher/k3s/token (root, 600). Nunca lo imprime.
#   3. Cortafuegos ufw (ACCESO.md, sección 2). Se niega si la sesión SSH actual no llega por Tailscale, porque la cortaría.
#      --sin-ufw lo omite (p. ej. si el equipo ya tiene otro cortafuegos).
#   4. PC-A: tailscale set --snat-subnet-routes=false (incompatibilidad I4 de PENDIENTES.md).
#   5. K3s INSTALL_K3S_VERSION fijada (la misma que se probó en K3d) con el instalador oficial, descargado primero a un archivo.
# Pide confirmación antes de cambiar nada (salvo con --si).
set -euo pipefail

K3S_VERSION="v1.35.5+k3s1"
RAIZ="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"          # k8s/

uso() { sed -n '2,8p' "$0"; exit 2; }
[ $# -ge 1 ] || uso
PC="$1"; shift
case "$PC" in pc-a|pc-b|pc-c) ;; *) uso ;; esac
SIMULAR=0; SI=0; SIN_UFW=0; TOKEN_FILE=""; IP_A=""
while [ $# -gt 0 ]; do
  case "$1" in
    --simular) SIMULAR=1 ;;
    --si) SI=1 ;;
    --sin-ufw) SIN_UFW=1 ;;
    --token-file) TOKEN_FILE="${2:?falta la ruta}"; shift ;;
    --ip-pc-a) IP_A="${2:?falta la IP}"; shift ;;
    *) uso ;;
  esac
  shift
done

paso() { printf '\n== %s\n' "$*"; }
run() {   # toda orden que cambia el equipo pasa por aquí
  if [ $SIMULAR = 1 ]; then printf '  [simulación] %s\n' "$*"; else "$@"; fi
}
morir() { echo "ERROR: $*" >&2; exit 1; }
es_tailscale() { [[ "$1" =~ ^100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.[0-9]{1,3}\.[0-9]{1,3}$ ]]; }
confirmar() {
  [ $SIMULAR = 1 ] || [ $SI = 1 ] && return 0
  read -r -p "$1 [s/N] " r; [ "$r" = "s" ] || [ "$r" = "S" ] || morir "cancelado"
}

paso "Comprobaciones previas"
[ "$(id -u)" = 0 ] || [ $SIMULAR = 1 ] || morir "ejecútalo con sudo"
[ "$(ps -p 1 -o comm=)" = "systemd" ] || morir "systemd no es el PID 1 (ver comprobar_nodo.sh)"
command -v tailscale >/dev/null || morir "falta tailscale"
command -v curl >/dev/null || morir "falta curl"
IP_LOCAL=$(tailscale ip -4 | head -n1)
es_tailscale "$IP_LOCAL" || morir "tailscale no tiene una IP 100.64.0.0/10 (¿tailscale up?)"
echo "  Este equipo: $PC, IP de Tailscale $IP_LOCAL"
if command -v systemctl >/dev/null && systemctl list-unit-files 2>/dev/null | grep -Eq '^k3s(-agent)?\.service'; then
  morir "K3s ya está instalado aquí. Para reinstalar: /usr/local/bin/k3s-uninstall.sh (o k3s-agent-uninstall.sh)"
fi

paso "1. Configuración de K3s"
plantilla="$RAIZ/nodos/$PC.config.yaml"
[ -f "$plantilla" ] || morir "no existe $plantilla"
propia="<PENDIENTE_IP_TAILSCALE_$(tr 'a-z-' 'A-Z_' <<<"$PC")>"      # pc-b -> <PENDIENTE_IP_TAILSCALE_PC_B>
conf=$(<"$plantilla")
conf=${conf//"$propia"/$IP_LOCAL}
if [ "$PC" != "pc-a" ]; then
  if grep -q '<PENDIENTE_IP_TAILSCALE_PC_A>' <<<"$conf"; then
    [ -n "$IP_A" ] || morir "la plantilla no tiene la IP de PC-A: pásala con --ip-pc-a (tailscale ip -4 en PC-A)"
    es_tailscale "$IP_A" || morir "--ip-pc-a $IP_A no es de Tailscale"
    conf=${conf//<PENDIENTE_IP_TAILSCALE_PC_A>/$IP_A}
  fi
fi
grep -q '<PENDIENTE_' <<<"$conf" && morir "quedan marcadores en la configuración:
$(grep '<PENDIENTE_' <<<"$conf")"
ip_conf=$(awk '/^node-ip:/ {print $2}' <<<"$conf")
[ "$ip_conf" = "$IP_LOCAL" ] || morir "la plantilla dice node-ip $ip_conf, pero este equipo tiene $IP_LOCAL (¿otro PC o IP cambiada?)"
if [ "$PC" != "pc-a" ]; then
  servidor=$(awk '/^server:/ {print $2}' <<<"$conf")
  echo "  Comprobando que la API de PC-A responde en $servidor ..."
  codigo=$(curl -sk -o /dev/null -w '%{http_code}' --max-time 10 "$servidor/version" || true)
  if [ "$codigo" = "401" ] || [ "$codigo" = "200" ]; then
    echo "  PC-A responde ($codigo)."
  elif [ $SIMULAR = 1 ]; then
    echo "  [simulación] PC-A no responde (código '$codigo'); en la instalación real esto detendría el script."
  else
    morir "PC-A no responde en $servidor (código '$codigo'): ¿K3s instalado en PC-A y Tailscale conectado?"
  fi
fi
echo "--- /etc/rancher/k3s/config.yaml quedará así:"
printf '%s\n' "$conf" | grep -v '^#'
echo "---"
confirmar "¿Escribir la configuración e instalar K3s $K3S_VERSION como $PC?"
run install -d -m 755 /etc/rancher/k3s
if [ -f /etc/rancher/k3s/config.yaml ]; then
  run cp -p /etc/rancher/k3s/config.yaml "/etc/rancher/k3s/config.yaml.antes-$(date +%Y%m%d%H%M%S)"
fi
if [ $SIMULAR = 1 ]; then
  echo "  [simulación] escribir /etc/rancher/k3s/config.yaml (600)"
else
  umask 077; printf '%s\n' "$conf" > /etc/rancher/k3s/config.yaml; chmod 600 /etc/rancher/k3s/config.yaml
fi

ENV_TOKEN=()
if [ "$PC" != "pc-a" ]; then
  paso "2. Token del clúster"
  [ -n "$TOKEN_FILE" ] || morir "falta --token-file: copia /var/lib/rancher/k3s/server/node-token de PC-A por un canal privado"
  [ -s "$TOKEN_FILE" ] || morir "$TOKEN_FILE no existe o está vacío"
  permisos=$(stat -c %a "$TOKEN_FILE")
  [ "$permisos" = "600" ] || [ "$permisos" = "400" ] || morir "$TOKEN_FILE tiene permisos $permisos: chmod 600 $TOKEN_FILE"
  run install -m 600 -o root -g root "$TOKEN_FILE" /etc/rancher/k3s/token
  echo "  Token copiado a /etc/rancher/k3s/token (no se muestra). Puedes borrar $TOKEN_FILE."
  ENV_TOKEN=(K3S_TOKEN_FILE=/etc/rancher/k3s/token K3S_URL="$servidor")
fi

paso "3. Cortafuegos (ufw)"
if [ $SIN_UFW = 1 ]; then
  echo "  Omitido (--sin-ufw). Recuerda que los NodePort ya solo escuchan en Tailscale (nodeport-addresses)."
else
  command -v ufw >/dev/null || morir "falta ufw (sudo apt install ufw) o usa --sin-ufw"
  cliente=${SSH_CONNECTION:-}; cliente=${cliente%% *}          # vacío si no es una sesión SSH
  if [ -n "$cliente" ] && ! es_tailscale "$cliente"; then
    morir "estás conectado por SSH desde $cliente, que no es Tailscale: ufw te cortaría. Conéctate por la IP de Tailscale o usa --sin-ufw"
  fi
  run ufw default deny incoming
  run ufw allow in on tailscale0 to any port 22 proto tcp
  run ufw allow in on tailscale0 to any port 8472 proto udp
  run ufw allow in on tailscale0 to any port 10250 proto tcp
  [ "$PC" = "pc-a" ] && run ufw allow in on tailscale0 to any port 6443 proto tcp
  run ufw allow from 10.42.0.0/16
  run ufw allow from 10.43.0.0/16
  run ufw --force enable
fi

if [ "$PC" = "pc-a" ]; then
  paso "4. Tailscale: conservar la IP real del cliente (I4)"
  run tailscale set --snat-subnet-routes=false \
    || echo "  AVISO: tailscale no aceptó la opción; anótalo (PENDIENTES.md, I4) y comprueba la IP en los logs del WAF"
fi

paso "5. K3s $K3S_VERSION"
instalador=$(mktemp)
trap 'rm -f "$instalador"' EXIT
run curl -sfL https://get.k3s.io -o "$instalador" || morir "no se pudo descargar el instalador de K3s"
rol=server; [ "$PC" = "pc-a" ] || rol=agent
run env INSTALL_K3S_VERSION="$K3S_VERSION" "${ENV_TOKEN[@]}" sh "$instalador" "$rol"

paso "Resultado"
if [ $SIMULAR = 1 ]; then
  echo "  Simulación terminada: no se cambió nada."
  exit 0
fi
if [ "$PC" = "pc-a" ]; then
  for _ in $(seq 30); do k3s kubectl get node pc-a >/dev/null 2>&1 && break; sleep 2; done
  k3s kubectl get nodes -o wide || true
  echo
  echo "  Token para PC-B y PC-C: /var/lib/rancher/k3s/server/node-token (no se muestra; cópialo por un canal privado)."
  echo "  Kubeconfig de administrador: /etc/rancher/k3s/k3s.yaml (600). Para usarlo desde otro equipo: K3S.md, sección 4.2."
else
  systemctl is-active --quiet k3s-agent && echo "  k3s-agent activo. Comprueba en PC-A: sudo k3s kubectl get nodes" \
    || { echo "  k3s-agent no está activo: journalctl -u k3s-agent -n 50"; exit 1; }
fi
