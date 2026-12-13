#!/usr/bin/env bash
# Certificado público del clúster (decisión A1 b de PENDIENTES.md): pide a Tailscale un certificado de Let's Encrypt para el
# nombre MagicDNS de PC-A y lo guarda en el Secret waf-tls, que usan waf-web y waf-mobile. SE EJECUTA EN PC-A.
#
#   sudo bash k8s/herramientas/certificado_tailscale.sh --simular
#   sudo bash k8s/herramientas/certificado_tailscale.sh                     # crea o renueva waf-tls y reinicia los WAF
#   sudo bash k8s/herramientas/certificado_tailscale.sh --instalar-renovacion   # temporizador mensual de systemd
#
# Requisitos (k8s/ACCESO.md, sección 3): MagicDNS y "HTTPS Certificates" activados en la consola de Tailscale, y el
# namespace insightfulgames creado (etapa 0). El certificado dura 90 días; `tailscale cert` lo renueva cuando le queda
# poco, así que basta con ejecutar esto una vez al mes. La clave privada solo existe en un directorio temporal (700)
# que se borra al terminar, y en el Secret.
# Aviso: los certificados de Let's Encrypt son públicos (Certificate Transparency): el nombre del tailnet queda visible.
set -euo pipefail

NS=insightfulgames
SIMULAR=0; RENOVACION=0; NOMBRE=""
while [ $# -gt 0 ]; do
  case "$1" in
    --simular) SIMULAR=1 ;;
    --instalar-renovacion) RENOVACION=1 ;;
    --nombre) NOMBRE="${2:?falta el nombre}"; shift ;;
    *) sed -n '2,8p' "$0"; exit 2 ;;
  esac
  shift
done
SCRIPT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/$(basename "${BASH_SOURCE[0]}")"
morir() { echo "ERROR: $*" >&2; exit 1; }
run() { if [ $SIMULAR = 1 ]; then printf '  [simulación] %s\n' "$*"; else "$@"; fi; }

[ "$(id -u)" = 0 ] || [ $SIMULAR = 1 ] || morir "ejecútalo con sudo en PC-A"
command -v tailscale >/dev/null || morir "falta tailscale"
if command -v kubectl >/dev/null; then KUBECTL=(kubectl); else KUBECTL=(k3s kubectl); fi
[ -n "${KUBECONFIG:-}" ] || [ ! -f /etc/rancher/k3s/k3s.yaml ] || export KUBECONFIG=/etc/rancher/k3s/k3s.yaml

if [ $RENOVACION = 1 ]; then
  echo "== Renovación mensual con systemd (insightfulgames-certificado.timer)"
  servicio="[Unit]
Description=Renueva el certificado de Tailscale del clúster InsightfulGames (Secret waf-tls)
After=network-online.target tailscaled.service k3s.service

[Service]
Type=oneshot
ExecStart=/usr/bin/env bash $SCRIPT"
  temporizador="[Unit]
Description=Renovación mensual del certificado público de InsightfulGames

[Timer]
OnCalendar=monthly
RandomizedDelaySec=6h
Persistent=true

[Install]
WantedBy=timers.target"
  if [ $SIMULAR = 1 ]; then
    printf '  [simulación] /etc/systemd/system/insightfulgames-certificado.service:\n%s\n\n' "$servicio"
    printf '  [simulación] /etc/systemd/system/insightfulgames-certificado.timer:\n%s\n' "$temporizador"
  else
    printf '%s\n' "$servicio" > /etc/systemd/system/insightfulgames-certificado.service
    printf '%s\n' "$temporizador" > /etc/systemd/system/insightfulgames-certificado.timer
  fi
  run systemctl daemon-reload
  run systemctl enable --now insightfulgames-certificado.timer
  echo "  Próximas ejecuciones: systemctl list-timers insightfulgames-certificado.timer"
  echo "  El script se ejecutará desde $SCRIPT: no muevas ni borres el repositorio de PC-A."
  exit 0
fi

echo "== Nombre MagicDNS de PC-A"
if [ -z "$NOMBRE" ]; then
  NOMBRE=$(tailscale status --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))') \
    || morir "no se pudo leer el nombre (¿MagicDNS activado?). Pásalo con --nombre"
fi
[[ "$NOMBRE" =~ ^[a-z0-9-]+\.[a-z0-9-]+\.ts\.net$ ]] || morir "'$NOMBRE' no es un nombre MagicDNS completo"
echo "  $NOMBRE"
if [ $SIMULAR = 0 ]; then
  origenes=$("${KUBECTL[@]}" -n "$NS" get configmap insightfulgames-acceso \
    -o jsonpath='{.data.WS_ALLOWED_ORIGINS}{"\n"}{.data.CORS_ORIGINS}') \
    || morir "despliega la etapa 0 renderizada antes de emitir el certificado"
  esperado="https://$NOMBRE:30443"
  [ "$origenes" = "$esperado"$'\n'"$esperado" ] \
    || morir "WS_ALLOWED_ORIGINS y CORS_ORIGINS deben coincidir con $esperado en el ConfigMap desplegado"
else
  echo "  [simulación] verificar los orígenes en el ConfigMap desplegado."
fi

echo "== Certificado"
tmp=$(mktemp -d); chmod 700 "$tmp"
umask 077
limpiar() {   # nunca falla a medias: la clave privada no debe quedar en disco
  for f in "$tmp/tls.key" "$tmp/tls.crt"; do
    [ -f "$f" ] || continue
    shred -u "$f" 2>/dev/null || rm -f "$f" || true
  done
  rm -rf "$tmp" || true
}
trap limpiar EXIT
run tailscale cert --cert-file "$tmp/tls.crt" --key-file "$tmp/tls.key" "$NOMBRE"
if [ $SIMULAR = 0 ] && command -v openssl >/dev/null; then
  echo "  Vence: $(openssl x509 -enddate -noout -in "$tmp/tls.crt" | cut -d= -f2)"
fi

echo "== Secret $NS/waf-tls"
if [ $SIMULAR = 0 ]; then
  actual=$("${KUBECTL[@]}" -n "$NS" get secret waf-tls --ignore-not-found -o jsonpath='{.data.tls\.crt}')
  if [ -n "$actual" ] && [ "$(printf '%s' "$actual" | base64 -d | sha256sum)" = "$(sha256sum < "$tmp/tls.crt")" ]; then
    echo "  El Secret ya tiene este certificado: no se cambia nada ni se reinician los WAF."
    exit 0
  fi
fi
if [ $SIMULAR = 1 ]; then
  echo "  [simulación] kubectl -n $NS create secret tls waf-tls --cert=<tmp>/tls.crt --key=<tmp>/tls.key --dry-run=client -o yaml | kubectl -n $NS apply -f -"
else
  "${KUBECTL[@]}" -n "$NS" create secret tls waf-tls --cert="$tmp/tls.crt" --key="$tmp/tls.key" --dry-run=client -o yaml \
    | "${KUBECTL[@]}" -n "$NS" apply -f -
fi

echo "== WAF (Nginx lee el certificado al arrancar)"
for d in waf-web waf-mobile; do
  if [ $SIMULAR = 1 ]; then
    echo "  [simulación] reiniciar $d si existe."
    continue
  fi
  deployment=$("${KUBECTL[@]}" -n "$NS" get deploy "$d" --ignore-not-found -o name)
  if [ -n "$deployment" ]; then
    run "${KUBECTL[@]}" -n "$NS" rollout restart "deploy/$d"
  else
    echo "  $d aún no está desplegado (etapa 5): tomará el certificado al crearse."
  fi
done
echo
echo "Listo. Comprobación desde otro equipo del tailnet: curl -sI https://$NOMBRE:30443/ (sin -k)"
