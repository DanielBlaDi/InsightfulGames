#!/usr/bin/env bash
# Comprueba si este equipo (Linux: VM, WSL2 o nativo) sirve como nodo del clúster K3s. SOLO LEE: no cambia nada.
#
#   bash k8s/herramientas/comprobar_nodo.sh            # en el Linux donde correrá K3s, con Tailscale ya conectado
#
# Termina con uno de estos veredictos (k8s/DESPLIEGUE-3-PCS.md, fase 3):
#   SIRVE                         4 CPU y ~8 GiB: configuración completa (k8s/etapas/)
#   SIRVE CON EL PERFIL REDUCIDO  4 CPU y ~6 GiB: perfiles/reducido/etapas/
#   SOLO COMO PC-B O PC-C         2 CPU y ~4 GiB: perfil reducido; aguanta perder este nodo, pero no a otro
#   NO SIRVE
# Los umbrales salen de k8s/herramientas/capacidad.py (K3S.md, sección 10). Cuenta la memoria que ve Linux: en una VM o
# WSL, la asignada, no la del equipo.
# Código de salida: 0 si sirve de alguna forma, 1 si no sirve o falta algo obligatorio.
set -uo pipefail

[ "${1:-}" = "--simular" ] && shift   # admitido por uniformidad con los demás scripts: este nunca cambia nada

fallos=0
ok()    { printf '  OK     %s\n' "$*"; }
aviso() { printf '  AVISO  %s\n' "$*"; }
falla() { printf '  FALLA  %s\n' "$*"; fallos=$((fallos + 1)); }

echo "== Sistema"
if [ "$(uname -s)" != "Linux" ]; then
  falla "no es Linux ($(uname -s)): K3s necesita Linux (VM Ubuntu, WSL2 o Linux nativo)"
  echo; echo "VEREDICTO: NO SIRVE"; exit 1
fi
. /etc/os-release 2>/dev/null && ok "distribución: ${PRETTY_NAME:-desconocida}"
arq=$(uname -m)
[ "$arq" = "x86_64" ] && ok "arquitectura x86_64 (las imágenes son amd64)" \
  || falla "arquitectura $arq: las imágenes se construyen para amd64"
es_wsl=0
grep -qi microsoft /proc/version 2>/dev/null && es_wsl=1
[ $es_wsl = 1 ] && aviso "es WSL2: revisa los ajustes de la sección WSL al final" || ok "no es WSL"

if [ "$(ps -p 1 -o comm= 2>/dev/null)" = "systemd" ]; then
  ok "systemd es el PID 1 (K3s se instala como servicio)"
else
  falla "systemd no es el PID 1 ($(ps -p 1 -o comm= 2>/dev/null)). En WSL: [boot] systemd=true en /etc/wsl.conf y wsl --shutdown"
fi

echo "== CPU y memoria"
cpus=$(nproc)
mem_mib=$(awk '/^MemTotal:/ {printf "%d", $2 / 1024}' /proc/meminfo)
echo "  $cpus CPU y $mem_mib MiB de memoria visibles"
# Un equipo de 8 GiB muestra unos 7.700 MiB; de 6 GiB, unos 5.800; de 4 GiB, unos 3.800.
if   [ "$cpus" -ge 4 ] && [ "$mem_mib" -ge 7500 ]; then perfil="SIRVE"
elif [ "$cpus" -ge 4 ] && [ "$mem_mib" -ge 5600 ]; then perfil="SIRVE CON EL PERFIL REDUCIDO"
elif [ "$cpus" -ge 2 ] && [ "$mem_mib" -ge 3600 ]; then perfil="SOLO COMO PC-B O PC-C (perfil reducido)"
else perfil="NO SIRVE"; falla "menos de 2 CPU o de ~4 GiB: no caben ni las bases"; fi
echo "  -> $perfil"

echo "== Kernel"
modulo() {
  [ -d "/sys/module/$1" ] || modinfo "$1" >/dev/null 2>&1 \
    || grep -qw "$1.ko" "/lib/modules/$(uname -r)/modules.builtin" 2>/dev/null
}
for m in vxlan br_netfilter overlay; do
  if modulo "$m"; then ok "módulo $m disponible"
  else
    case $m in
      vxlan) falla "falta el módulo vxlan: la red entre Pods de flannel no funcionaría" ;;
      *)     falla "falta el módulo $m" ;;
    esac
  fi
done

echo "== Tailscale"
ip_ts=""
if ! command -v tailscale >/dev/null 2>&1; then
  falla "tailscale no está instalado en este Linux (curl -fsSL https://tailscale.com/install.sh | sh)"
else
  ip_ts=$(tailscale ip -4 2>/dev/null | head -n1)
  case "$ip_ts" in
    100.*) ok "IP de Tailscale: $ip_ts" ;;
    *)     falla "tailscale no tiene IP: ejecuta sudo tailscale up --hostname pc-a|pc-b|pc-c" ;;
  esac
  if ip link show tailscale0 >/dev/null 2>&1; then ok "interfaz tailscale0 (la usa flannel-iface)"
  else falla "no existe la interfaz tailscale0 (¿Tailscale en modo userspace?): flannel la necesita"; fi
  nombre=$(tailscale status --json 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))' 2>/dev/null)
  if [ -n "$nombre" ]; then
    ok "nombre MagicDNS: $nombre"
  else
    aviso "no se pudo leer el nombre MagicDNS (¿MagicDNS desactivado en la consola de Tailscale?)"
  fi
fi

echo "== Hora, disco y herramientas"
if [ "$(timedatectl show -p NTPSynchronized --value 2>/dev/null)" = "yes" ]; then ok "hora sincronizada (TLS y etcd la necesitan)"
else aviso "la hora no figura como sincronizada (timedatectl): los certificados pueden fallar"; fi
libre_gib=$(df -BG --output=avail /var 2>/dev/null | tail -n1 | tr -dc '0-9')
if [ -n "$libre_gib" ] && [ "$libre_gib" -ge 20 ]; then ok "${libre_gib} GiB libres en /var (imágenes y volúmenes)"
else aviso "solo ${libre_gib:-?} GiB libres en /var: se recomiendan 20 GiB o más"; fi
for h in curl ufw python3; do
  command -v "$h" >/dev/null 2>&1 && ok "$h instalado" || aviso "$h no está instalado (sudo apt install $h)"
done

echo "== Puertos (deben estar libres si K3s aún no está instalado)"
command -v ss >/dev/null 2>&1 || aviso "falta ss (paquete iproute2): no se pueden comprobar los puertos"
en_uso=$(ss -ltnuH 2>/dev/null | awk '{print $1" "$5}')
command -v ss >/dev/null 2>&1 && for p in tcp:6443 tcp:10250 udp:8472 tcp:30080 tcp:30443 tcp:30444; do
  proto=${p%%:*}; puerto=${p##*:}
  if printf '%s\n' "$en_uso" | grep -Eq "^$proto .*:$puerto$"; then
    aviso "$proto/$puerto en uso (¿K3s ya instalado u otro programa?)"
  else
    ok "$proto/$puerto libre"
  fi
done

if [ $es_wsl = 1 ]; then
  echo "== WSL2 (ajustes que no se pueden comprobar desde dentro)"
  echo "  En Windows, %UserProfile%\\.wslconfig debe tener:"
  echo "    [wsl2]"
  echo "    memory=8GB            # o 6GB con el perfil reducido; deja memoria a Windows"
  echo "    processors=4"
  echo "    vmIdleTimeout=-1      # que Windows no apague WSL por inactividad"
  echo "  y Windows no debe suspenderse mientras el equipo sea nodo. El cortafuegos de Windows también interviene."
fi

echo
if [ "$perfil" = "NO SIRVE" ] || [ $fallos -gt 0 ]; then
  echo "VEREDICTO: NO SIRVE TODAVÍA ($fallos problema(s) arriba). Capacidad: $perfil"
  exit 1
fi
echo "VEREDICTO: $perfil"
[ -n "$ip_ts" ] && echo "Anota la IP de Tailscale de este equipo para completar_marcadores.py: $ip_ts"
exit 0
