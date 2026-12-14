# Despliegue en K3s

Para actualizar las imágenes y validar en conjunto los patrones de la integración, use el [procedimiento de despliegue y reversión](integration-release.md).

La guía usa dos equipos Linux en la misma tailnet. PC-A aloja el plano de control y la entrada HTTPS. PC-B se incorpora como agente. K3s se instala con la versión fijada en el [instalador del repositorio](../k8s/herramientas/instalar_nodo.sh). Para añadir un agente o cambiar el perfil, consulte [la guía de tres nodos](../k8s/DESPLIEGUE-3-PCS.md).

## 1. Dependencias y comprobaciones de los equipos

Ejecute los bloques desde la raíz del repositorio. Instale Tailscale en ambos equipos y `kubectl` en el equipo operador. Instale también Python con PyYAML, OpenSSL y Skopeo en el equipo desde el que prepara los manifiestos. El generador de certificados internos usa `cryptography`. [Tailscale para Linux](https://tailscale.com/docs/install/linux) · [Instalar kubectl](https://kubernetes.io/docs/tasks/tools/install-kubectl-linux/)

Paquetes de referencia para Fedora:

```bash
sudo dnf install git curl ca-certificates openssl python3-pyyaml python3-cryptography iputils firewalld skopeo
sudo systemctl enable --now firewalld
```

En Ubuntu:

```bash
sudo apt-get update
sudo apt-get install git curl ca-certificates openssl python3-yaml python3-cryptography iputils-ping ufw skopeo
```

En ambos equipos, inicie Tailscale, compruebe el enlace y revise capacidad local:

```bash
sudo systemctl enable --now tailscaled
sudo tailscale up
tailscale ip -4
read -r -p 'IPv4 de Tailscale del otro equipo: ' IG_PEER_IP
tailscale ping "$IG_PEER_IP"
ping -4 -n -c 20 "$IG_PEER_IP"
bash k8s/herramientas/comprobar_nodo.sh
df -h /var/lib
```

Reserve espacio para los PVC y las imágenes. El perfil de dos nodos solicita 62 GiB de volumen entre los dos equipos. Si ya hay una instalación K3s, confirme qué clúster y datos le pertenecen antes de reinstalar. El desinstalador elimina datos de volúmenes locales. [Almacenamiento](../k8s/DATOS.md#3-almacenamiento) · [Desinstalación de K3s](https://docs.k3s.io/installation/uninstall)

## 2. Cortafuegos y configuración de los nodos

### Preparar las plantillas con las direcciones reales

En PC-A, configure el cortafuegos antes de ejecutar el instalador. En Fedora use [la configuración de firewalld](../k8s/ACCESO.md#cortafuegos). Si PC-A usa UFW, omita `--sin-ufw` para que el instalador gestione las reglas. En PC-B el instalador usa UFW por defecto.

```bash
IG_B_IP=$IG_PEER_IP
sudo bash k8s/herramientas/instalar_nodo.sh pc-a --sin-ufw
sudo k3s kubectl wait --for=condition=Ready node/pc-a --timeout=5m
```

Transfiera el archivo `/var/lib/rancher/k3s/server/node-token` por un canal privado. Si ambos equipos admiten Taildrop:

```bash
# PC-A
sudo tailscale file cp /var/lib/rancher/k3s/server/node-token "$IG_B_IP:"
```

```bash
# PC-B
IG_JOIN_DIR=$(mktemp -d)
sudo tailscale file get "$IG_JOIN_DIR"
sudo chmod 600 "$IG_JOIN_DIR/node-token"
sudo bash k8s/herramientas/instalar_nodo.sh pc-b --ip-pc-a "$IG_PEER_IP" \
  --token-file "$IG_JOIN_DIR/node-token"
systemctl is-active k3s-agent
sudo rm -f -- "$IG_JOIN_DIR/node-token"
rmdir -- "$IG_JOIN_DIR"
```

Con otro canal, entregue el archivo con permisos `0600` y use su ruta en `--token-file`. El instalador copia el token a una ubicación protegida del agente.

### Acceso de administración y almacenamiento

En PC-A, prepare una copia privada del kubeconfig:

```bash
umask 077
IG_SESSION=$(mktemp -d)
sudo install -m 600 -o "$(id -u)" /etc/rancher/k3s/k3s.yaml "$IG_SESSION/kubeconfig"
export KUBECONFIG="$IG_SESSION/kubeconfig"
export NS=insightfulgames
kubectl wait --for=condition=Ready node/pc-a node/pc-b --timeout=5m
kubectl get nodes -o wide
kubectl get storageclass
```

Los dos nodos deben aparecer como `Ready`. La clase predeterminada es `local-path`. Si abre otra terminal, vuelva a exportar el kubeconfig antes de usar `kubectl`.

## 3. Credenciales, imágenes y renderizado temporal

Prepare `.env` y `.env.k3s` con [la guía de variables](../k8s/VARIABLES.md#3-crear-los-secrets). Si ya hay datos, use las credenciales vigentes. Active MagicDNS y HTTPS Certificates en la consola de Tailscale. Los nombres certificados aparecen en los registros de transparencia. [Certificados de Tailscale](https://tailscale.com/docs/how-to/set-up-https-certificates)

En PC-A:

```bash
IG_A_DNS=$(tailscale status --json | python3 -c \
  'import json,sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))')
export IG_A_DNS IG_ORIGIN="https://$IG_A_DNS:30443"
export IG_RENDER_DIR=out/k8s-dos-nodos

python3 -B k8s/herramientas/crear_secrets.py --env .env --env .env.k3s
python3 -B k8s/herramientas/preparar_perfil.py --nombre-pc-a "$IG_A_DNS" \
  --nodos 2 --perfil reducido --salida "$IG_RENDER_DIR"
python3 -B k8s/herramientas/verificar_imagenes.py "$IG_RENDER_DIR/5-borde.yaml"
```

El renderizador configura el origen y reduce ambos conjuntos MongoDB a dos miembros. Use los YAML generados en todas las etapas. Si el registro es privado, prepare el Secret de descarga después de crear el namespace. [Imágenes](../k8s/IMAGENES.md#5-descargar-desde-el-clúster)

## 4. Aplicación de las seis etapas

### Etapa 0. Espacio de nombres y credenciales

```bash
set -o pipefail
kubectl create namespace "$NS" --dry-run=client -o yaml | kubectl apply -f -
kubectl apply --dry-run=server --validate=strict -f "$IG_RENDER_DIR/0-base.yaml"
kubectl apply -f "$IG_RENDER_DIR/0-base.yaml"
python3 -B k8s/herramientas/crear_secrets.py --env .env --env .env.k3s \
  --aplicar --contexto "$(kubectl config current-context)"

ig_etapa() (
  set -e
  archivo="$IG_RENDER_DIR/$1.yaml"
  kubectl apply --dry-run=server --validate=strict -f "$archivo"
  kubectl apply -f "$archivo"
  for recurso in $(kubectl -n "$NS" get deployment,statefulset -o name); do
    kubectl -n "$NS" rollout status "$recurso" --timeout=15m
  done
  kubectl -n "$NS" get pods,pvc -o wide
)
```

El generador conserva los Secrets existentes y señala duplicados. Al reanudar, confirme que correspondan a los datos persistidos.

### Etapas 1 a 4

Ejecute cada línea cuando la etapa anterior esté lista.

```bash
ig_etapa 1-datos
ig_etapa 2-dominio
ig_etapa 3-hubs-workers
ig_etapa 4-gateways-frontend
```

Al finalizar `1-datos`, compruebe que los PVC estén `Bound` y [verifique la replicación](../k8s/DATOS.md#verificación-de-mongodb) antes de seguir. Tras `4-gateways-frontend`, deben figurar tres endpoints listos del gateway.

```bash
kubectl -n "$NS" get endpointslices -l kubernetes.io/service-name=api-gateway-component \
  -o 'custom-columns=PODS:.endpoints[*].targetRef.name,READY:.endpoints[*].conditions.ready'
```

### Etapa 5. Infraestructura de entrada segura

```bash
(umask 077; python3 -B backend/reverse-proxy/secure-channel/generar_certs_internos.py)
kubectl -n "$NS" create configmap ca-interna --from-file=ca.crt=certs/internal/ca/ca.crt
for entrada in web mobile; do
  kubectl -n "$NS" create secret tls "reverse-proxy-$entrada-tls" \
    --cert="certs/internal/reverse-proxy-$entrada/tls.crt" \
    --key="certs/internal/reverse-proxy-$entrada/tls.key"
done
sudo bash k8s/herramientas/certificado_tailscale.sh --nombre "$IG_A_DNS"
ig_etapa 5-borde
curl -fsS --max-time 15 "$IG_ORIGIN/api/health"
```

Los comandos que crean los objetos TLS se usan en la primera instalación. Si ya existen, revise su estado o siga [el procedimiento de renovación](../k8s/ACCESO.md#renovación). El perfil de dos nodos despliega 33 Pods. La entrada web es `$IG_ORIGIN` y la entrada Android usa el mismo nombre en el puerto `30444`.

## Diagnóstico y retiro

Si una etapa falla, revise primero `kubectl -n "$NS" get events --sort-by=.lastTimestamp` y después el Pod afectado. Un PVC pendiente suele indicar falta de espacio o de nodos elegibles. Para métricas use `kubectl top nodes`. Si el navegador carga sin estilos y falla el CDN, revise DNS y la conectividad del cliente.

Para parar los servicios sin perder datos, retire el tráfico y escale los Deployments a cero con `kubectl -n "$NS" scale deploy --all --replicas=0`. Conserve los PVC y los Secrets. Borrar un manifiesto acumulativo puede borrar el namespace completo. Al terminar la sesión, retire la copia privada del kubeconfig.
