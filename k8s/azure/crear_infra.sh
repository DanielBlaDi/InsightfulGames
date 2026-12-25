#!/usr/bin/env bash
# Plan B del Prototipo 4: crea en Azure las 3 VMs del clúster K3s (pc-a, pc-b, pc-c) sin Tailscale.
#   bash k8s/azure/crear_infra.sh <IP-publica-del-operador> <ruta-clave-publica-ssh>
# Red privada 10.10.1.0/24 entre nodos; el NSG solo admite SSH desde el operador y la entrada web/móvil en pc-a.
# Borrado completo: az group delete -n ig-p4-azure --yes
set -euo pipefail
OPERADOR=${1:?IP pública del operador}; CLAVE=${2:?clave pública SSH}
RG=ig-p4-azure; LOC=chilecentral; SIZE=Standard_B2as_v2
IMAGEN=Canonical:ubuntu-24_04-lts:server:latest
DNS=${IG_DNS_LABEL:-insightfulgames-p4}

az group create -n $RG -l $LOC -o none
az network vnet create -g $RG -n ig-vnet --address-prefixes 10.10.0.0/16 \
  --subnet-name nodos --subnet-prefixes 10.10.1.0/24 -o none
az network nsg create -g $RG -n ig-nsg -o none
az network nsg rule create -g $RG --nsg-name ig-nsg -n ssh-operador --priority 100 \
  --protocol Tcp --source-address-prefixes "$OPERADOR/32" --destination-port-ranges 22 -o none
az network nsg rule create -g $RG --nsg-name ig-nsg -n entrada-app --priority 110 \
  --protocol Tcp --source-address-prefixes Internet --destination-address-prefixes 10.10.1.4 \
  --destination-port-ranges 30080 30443 30444 -o none
az network vnet subnet update -g $RG --vnet-name ig-vnet -n nodos --network-security-group ig-nsg -o none

i=4
for pc in pc-a pc-b pc-c; do
  extra=(); [ $pc = pc-a ] && extra=(--dns-name "$DNS")
  az network public-ip create -g $RG -n ig-$pc-ip --sku Standard --allocation-method Static "${extra[@]}" -o none
  az network nic create -g $RG -n ig-$pc-nic --vnet-name ig-vnet --subnet nodos \
    --private-ip-address 10.10.1.$i --public-ip-address ig-$pc-ip -o none
  az vm create -g $RG -n ig-$pc --computer-name $pc --size $SIZE --image $IMAGEN --nics ig-$pc-nic \
    --admin-username nodo --ssh-key-values "$CLAVE" --os-disk-size-gb 64 --storage-sku Premium_LRS \
    --security-type TrustedLaunch --no-wait -o none
  i=$((i+1))
done
for pc in pc-a pc-b pc-c; do az vm wait -g $RG -n ig-$pc --created; done
az vm list -g $RG -d -o table
