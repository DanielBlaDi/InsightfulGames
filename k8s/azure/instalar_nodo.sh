#!/usr/bin/env bash
# Plan B (Azure): instala K3s en una VM del clúster. Se ejecuta EN la VM, con la plantilla copiada junto al script.
#   sudo bash instalar_nodo.sh pc-a
#   sudo bash instalar_nodo.sh pc-b /ruta/node-token      (igual para pc-c)
# Misma versión fijada que k8s/herramientas/instalar_nodo.sh. Sin UFW: el NSG de Azure filtra la entrada.
set -euo pipefail
K3S_VERSION="v1.35.5+k3s1"
PC=${1:?pc-a|pc-b|pc-c}; TOKEN=${2:-}
DIR=$(cd "$(dirname "$0")" && pwd)
[ "$(id -u)" = 0 ] || { echo "ejecútalo con sudo" >&2; exit 1; }
systemctl list-unit-files | grep -Eq '^k3s(-agent)?\.service' && { echo "K3s ya está instalado" >&2; exit 1; }
install -d -m 755 /etc/rancher/k3s
install -m 600 "$DIR/$PC.config.yaml" /etc/rancher/k3s/config.yaml
env=(INSTALL_K3S_VERSION="$K3S_VERSION")
if [ "$PC" != pc-a ]; then
  [ -s "$TOKEN" ] || { echo "falta el token" >&2; exit 1; }
  install -m 600 -o root -g root "$TOKEN" /etc/rancher/k3s/token
  env+=(K3S_TOKEN_FILE=/etc/rancher/k3s/token K3S_URL=https://10.10.1.4:6443)
fi
curl -sfL https://get.k3s.io -o /tmp/k3s-install.sh
rol=server; [ "$PC" = pc-a ] || rol=agent
env "${env[@]}" sh /tmp/k3s-install.sh "$rol"
