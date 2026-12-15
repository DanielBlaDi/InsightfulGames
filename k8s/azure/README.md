# Plan B: clúster K3s en Azure

Despliegue de contingencia del Prototipo 4 en tres VMs de Azure, por si falla el clúster de tres PCs unidos por Tailscale. Usa los mismos manifiestos y la misma guía ([despliegue](../../docs/deployment.md)); solo cambian la red entre nodos, la entrada y el certificado.

| Pieza | Tres PCs (plan A) | Azure (plan B) |
|---|---|---|
| Nodos | PCs de compañeros | `ig-pc-a`, `ig-pc-b`, `ig-pc-c` (Standard_B2as_v2: 2 vCPU, 8 GiB, Ubuntu 24.04, Chile Central) |
| Red entre nodos | Tailscale (`tailscale0`) | Subred privada `10.10.1.0/24` de la VNet `ig-vnet` (`eth0`) |
| Entrada | NodePort en la IP de Tailscale de PC-A | NodePort en `10.10.1.4`, alcanzado por la IP pública de pc-a; el NSG `ig-nsg` solo admite 30080, 30443 y 30444, y SSH desde el operador |
| Origen web | `https://<pc-a>.<tailnet>.ts.net:30443` | `https://insightfulgames-p4.chilecentral.cloudapp.azure.com:30443` |
| Certificado | `tailscale cert` | Certificado para el nombre de Azure en el Secret `waf-tls` |
| Perfil | reducido o normal | reducido, con los requests de CPU a la mitad (cuota de 6 vCPU por región) |

## Archivos

- [crear_infra.sh](crear_infra.sh): grupo de recursos, VNet, NSG, IPs públicas y las tres VMs.
- [nodos/](nodos/): `/etc/rancher/k3s/config.yaml` de cada nodo.
- [instalar_nodo.sh](instalar_nodo.sh): instala K3s (misma versión fijada que el plan A) en una VM.
- [preparar_azure.py](preparar_azure.py): renderiza las seis etapas con `preparar_perfil.preparar_etapa`, reduce los requests de CPU, abre la NetworkPolicy de entrada de los WAF a Internet y fija por digest las cinco imágenes de la revisión.

## Pasos

```bash
bash k8s/azure/crear_infra.sh <IP-pública-del-operador> "$(cat ~/.ssh/ig_azure_ed25519.pub)"
# En cada VM, con k8s/azure copiado en ~/azure:
sudo bash ~/azure/instalar_nodo.sh pc-a
sudo bash ~/azure/instalar_nodo.sh pc-b /ruta/node-token   # igual para pc-c
# En pc-a, desde la raíz del repositorio:
python3 -B k8s/azure/preparar_azure.py --nombre insightfulgames-p4.chilecentral.cloudapp.azure.com \
  --imagenes out/azure/images.tsv --salida out/azure
```

Después siga las etapas 0 a 5 de la [guía](../../docs/deployment.md#4-aplicación-de-las-seis-etapas) con `IG_RENDER_DIR=out/azure`, y cree `waf-tls` con el certificado del nombre de Azure antes de la etapa 5.

Para borrar todo y dejar de gastar crédito: `az group delete -n ig-p4-azure --yes`.
