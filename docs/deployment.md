# Guía de despliegue de InsightfulGames en K3s

La arquitectura principal del Prototipo 4 se despliega en Kubernetes mediante K3s. Esta guía reproduce el perfil temporal de **dos nodos** y describe su ampliación a tres. Los resultados y límites de las pruebas están en [la evaluación del Prototipo 4](p4-readiness.md). Las decisiones y sus alternativas se desarrollan en [la arquitectura](architecture.md).

## Entorno de referencia

| Equipo | Entorno empleado | Recursos | Papel | IPv4 de Tailscale observada |
|---|---|---|---|---|
| PC-A | Fedora 45 en equipo físico | 16 CPU lógicas, aproximadamente 15,3 GiB de RAM | Plano de control, ejecución de cargas y entrada WAF | `100.125.148.5` |
| PC-B | Ubuntu 24.04 en máquina virtual | 4 vCPU, aproximadamente 12 GiB de RAM | Agente y nodo de trabajo | `100.116.17.44` |
| PC-C | No disponible durante las pruebas | — | Agente previsto en la topología ampliada | — |

La versión utilizada fue **K3s `v1.35.5+k3s1`**. El despliegue partió de `prototype4-integration`, rama basada en `daniel/k8s-3-pcs`. La entrada web experimental fue `https://fedora.tailbdd8f4.ts.net:30443`, accesible dentro de la tailnet. Para otra instalación se obtienen las direcciones y el nombre DNS de sus propios equipos. Las [capturas de nodos y cargas](../evidence/cluster/) identifican el entorno observado.

Los bloques usan Bash y parten de la raíz de una copia autorizada de la integración en cada nodo. Use una copia de la integración que incluya el renderizador de perfiles y la corrección de MySQL. Conserve la referencia exacta del código y de las imágenes empleadas. Ejecute cada bloque en el equipo indicado y conserve las variables de sesión. Deténgase ante cualquier error de instalación, conectividad, permisos o disponibilidad antes de continuar.

## 1. Dependencias y comprobaciones de los equipos

En **Fedora (PC-A)**:

```bash
sudo dnf install git curl ca-certificates openssl python3 python3-pyyaml \
  python3-cryptography iputils bind-utils firewalld skopeo
sudo systemctl enable --now firewalld
```

En **Ubuntu (PC-B)**:

```bash
sudo apt-get update
sudo apt-get install git curl ca-certificates openssl python3 python3-yaml \
  iputils-ping iputils-tracepath dnsutils ufw
```

En el equipo operador debe estar disponible `kubectl`. K3s incluye `sudo k3s kubectl` en PC-A. Para disponer de un cliente independiente de la misma rama menor en el entorno `amd64`, con verificación de suma de comprobación:

```bash
(
  set -euo pipefail
  cd "$(mktemp -d)"
  trap 'rm -f kubectl kubectl.sha256; rmdir "$PWD"' EXIT
  KUBECTL_VERSION=v1.35.5
  base="https://dl.k8s.io/release/$KUBECTL_VERSION/bin/linux/amd64"
  curl -fsSLO "$base/kubectl"
  curl -fsSLO "$base/kubectl.sha256"
  printf '%s  kubectl\n' "$(cat kubectl.sha256)" | sha256sum --check
  sudo install -m 0755 kubectl /usr/local/bin/kubectl
)
kubectl version --client
```

Instale **k6 solo en el generador de carga**. En Fedora se puede usar `sudo dnf install https://dl.k6.io/rpm/repo.rpm` seguido de `sudo dnf install k6`. En Ubuntu se puede habilitar el repositorio firmado de Grafana:

```bash
sudo apt-get install gnupg
curl -fsSL https://dl.k6.io/key.gpg |
  sudo gpg --dearmor -o /usr/share/keyrings/k6-archive-keyring.gpg
printf '%s\n' 'deb [signed-by=/usr/share/keyrings/k6-archive-keyring.gpg] https://dl.k6.io/deb stable main' |
  sudo tee /etc/apt/sources.list.d/k6.list >/dev/null
sudo apt-get update
sudo apt-get install k6
k6 version
```

[Kubectl para Linux](https://kubernetes.io/docs/tasks/tools/install-kubectl-linux/) · [Instalación de k6](https://grafana.com/docs/k6/latest/set-up/install-k6/)

### Tailnet, conectividad y MTU

En cada Linux, si Tailscale no está instalado, descargue el instalador oficial al directorio temporal y revise su procedencia antes de ejecutarlo. Habilite el servicio y autentique cada dispositivo en la misma tailnet. [Instalación oficial de Tailscale](https://tailscale.com/docs/install/linux) Mantenga los nombres MagicDNS reales de cada dispositivo. El nombre de K3s `pc-a` es independiente del nombre DNS que aparece en el certificado.

```bash
if ! command -v tailscale >/dev/null 2>&1; then
  (
    set -euo pipefail
    instalador_ts=$(mktemp)
    trap 'rm -f -- "$instalador_ts"' EXIT
    curl --proto '=https' -fsSL https://tailscale.com/install.sh -o "$instalador_ts"
    sudo sh "$instalador_ts"
  )
fi
sudo systemctl enable --now tailscaled
sudo tailscale up
tailscale ip -4
tailscale status --json | python3 -c \
  'import json,sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))'
ip -br link show tailscale0
```

En **ambos** equipos, introduzca la IPv4 de Tailscale del otro equipo. Compruebe en ambas direcciones si el enlace es directo o retransmitido, pérdida, RTT y tamaño de paquete sin fragmentación. La prueba de MTU comprueba el enlace Tailscale por separado. Después del arranque compruebe también el tráfico encapsulado entre Pods.

```bash
read -r -p 'IPv4 de Tailscale del otro equipo: ' IG_PEER_IP
tailscale ping "$IG_PEER_IP"
ping -4 -n -I tailscale0 -c 60 -W 8 "$IG_PEER_IP"
mtu=$(cat /sys/class/net/tailscale0/mtu)
ping -4 -n -I tailscale0 -M do -s "$((mtu - 28))" -c 5 -W 8 "$IG_PEER_IP"
bash k8s/herramientas/comprobar_nodo.sh
nproc
free -h
lsblk -o NAME,SIZE,FSTYPE,MOUNTPOINTS
df -hT /var/lib
findmnt -T /var/lib -o TARGET,SOURCE,FSTYPE,OPTIONS
```

Compruebe que el volumen del **sistema invitado** de PC-B realmente dispone del espacio ampliado. Debe ser un sistema de archivos local, escribible, con permisos Unix y compatible con containerd y las bases de datos. Se utiliza la ruta predeterminada de datos de K3s en `/var/lib/rancher/k3s`. El perfil temporal solicita **5,86 CPU, 9.856 MiB de RAM y 62 GiB de PVC** en el conjunto. Reserve **30 GiB por nodo** para los volúmenes de las cuatro bases, **2 GiB** adicionales donde se programe RabbitMQ y margen para imágenes, sistema y registros. Las solicitudes de PVC de `local-path` sirven para dimensionar. La medición del espacio disponible en el sistema de archivos sigue siendo necesaria.

Una pérdida o latencia sostenida debe registrarse y diagnosticarse antes de interpretar métricas. En el ambiente de referencia se observaron pérdidas del 10 % y picos superiores a 6 s. Estos datos son observaciones del enlace durante las pruebas y no parámetros de instalación. [Limitaciones de la evaluación](p4-readiness.md#limitaciones-experimentales)

### Estado previo de K3s

```bash
systemctl list-unit-files 'k3s*.service' --no-pager
sudo ls -ld /etc/rancher/k3s /var/lib/rancher/k3s /var/lib/rancher/k3s/storage 2>/dev/null || true
```

PC-B tenía un agente obsoleto y almacenamiento de otro clúster. Se retiró ese estado antes de incorporar PC-B al nuevo servidor. El registro histórico disponible no identifica todos los comandos ejecutados para retirarlo. Para reproducir una migración de este tipo, identifique primero el clúster propietario, retire las cargas según su plan de migración, compruebe los PVC/PV vinculados al agente y verifique los respaldos que deban conservarse. Si se confirmó que el agente y sus volúmenes locales se pueden eliminar, el desinstalador oficial es `sudo /usr/local/bin/k3s-agent-uninstall.sh`. El desinstalador elimina datos de volúmenes locales. El script del servidor tiene un alcance adicional sobre el almacén del plano de control. La mera presencia de un directorio de K3s no autoriza su borrado. [Desinstalación de K3s](https://docs.k3s.io/installation/uninstall)

## 2. Cortafuegos y configuración de los nodos

### PC-A con firewalld

El despliegue utilizó una zona **`ig-k3s`** en `tailscale0` y ejecutó el instalador de PC-A con `--sin-ufw`. Los puertos se derivan de la sección UFW de [`instalar_nodo.sh`](../k8s/herramientas/instalar_nodo.sh) y del [Service de los WAF](../k8s/waf/services.yaml). El repositorio no conserva un volcado de firewalld del experimento. El siguiente bloque recrea la política documentada con reglas por origen. Revise las zonas previas desde la consola local y anote qué fuentes se añaden, para poder revertir solo esos cambios. Mantenga las ACL de la tailnet como control adicional sobre dispositivos autorizados.

| Tráfico de entrada en PC-A | Origen | Finalidad |
|---|---|---|
| UDP `8472` | IPv4 de cada agente por `tailscale0` | VXLAN de Flannel entre nodos |
| TCP `6443` | Agentes y operadores remotos autorizados por `tailscale0` | API y supervisor de K3s |
| TCP `10250` | Nodos del clúster | Comunicación con kubelet y métricas |
| TCP `30080`, `30443`, `30444` | Clientes autorizados de la tailnet | Redirección web, web HTTPS/WSS y móvil HTTPS |
| CIDR `10.42.0.0/16` y `10.43.0.0/16` | Redes Pod y Service predeterminadas | Tráfico interno de Kubernetes |

```bash
IG_A_IP=$(tailscale ip -4 | sed -n '1p')
IG_B_IP=$IG_PEER_IP
IG_ZONE_ANTES=$(sudo firewall-cmd --get-zone-of-interface=tailscale0 || true)
sudo firewall-cmd --get-active-zones
sudo firewall-cmd --permanent --zone=trusted --list-sources

sudo firewall-cmd --permanent --new-zone=ig-k3s
sudo firewall-cmd --permanent --zone=ig-k3s --change-interface=tailscale0
for entry in udp:8472 tcp:6443 tcp:10250; do
  protocol=${entry%:*}
  port=${entry#*:}
  sudo firewall-cmd --permanent --zone=ig-k3s \
    --add-rich-rule="rule family=ipv4 source address=$IG_B_IP/32 port port=$port protocol=$protocol accept"
done
for port in 30080 30443 30444; do
  sudo firewall-cmd --permanent --zone=ig-k3s \
    --add-rich-rule="rule family=ipv4 source address=100.64.0.0/10 port port=$port protocol=tcp accept"
done
for cidr in 10.42.0.0/16 10.43.0.0/16; do
  sudo firewall-cmd --permanent --zone=trusted --add-source="$cidr"
done
sudo firewall-cmd --reload
sudo firewall-cmd --get-zone-of-interface=tailscale0
sudo firewall-cmd --zone=ig-k3s --list-all
sudo firewall-cmd --zone=trusted --list-sources
```

El bloque supone que `ig-k3s` se crea por primera vez. Si ya existe, inspeccione su contenido antes de modificarla. Si administra PC-A por SSH, preserve antes la regla correspondiente con el alcance adecuado o use la consola local. Añada una regla `/32` análoga solo para cada nuevo agente u operador autorizado y para el puerto que necesite. En PC-B, el instalador usa UFW por defecto y habilita `8472/udp` y `10250/tcp` por `tailscale0`, SSH por esa interfaz y las redes internas. Ejecútelo desde la consola o una sesión SSH por Tailscale. Revise `sudo ufw status numbered` para constatar la política aplicada. Nunca exponga VXLAN a Internet. [Requisitos de red de K3s](https://docs.k3s.io/installation/requirements) · [Referencia de firewalld](https://firewalld.org/documentation/man-pages/firewall-cmd.html)

### Preparar las plantillas con las direcciones reales

El [instalador versionado](../k8s/herramientas/instalar_nodo.sh) sustituye los marcadores de [las plantillas](../k8s/nodos/) en memoria. Detecta la dirección local en `tailscale0`. En un agente, `--ip-pc-a` indica la dirección Tailscale del servidor. El instalador fija la versión de K3s y valida la IP antes de escribir la configuración.

| Opción en PC-A | Justificación |
|---|---|
| `node-name: pc-a` | Identidad estable para la asignación de roles y las evidencias, independiente de MagicDNS. PC-A ejecuta también cargas porque se necesitan los dos nodos para distribuir las bases. |
| `node-ip` y `advertise-address` de Tailscale | Anuncian al agente una dirección alcanzable dentro de la red privada, aunque la VM y el equipo físico estén en redes distintas. |
| `tls-san` con la IPv4 de Tailscale | El certificado de la API cubre la dirección por la que se incorpora el agente y a la que se conecta un operador remoto autorizado. El certificado público de la aplicación se administra por separado. |
| `flannel-iface: tailscale0` | Fija la interfaz usada por VXLAN para el tráfico entre Pods. |
| Traefik y ServiceLB deshabilitados | El borde del proyecto ya está definido mediante WAF, proxies y NodePorts. Se evita duplicar la entrada con controladores y publicadores de puertos adicionales. |
| `nodeport-addresses=100.64.0.0/10` | Restringe la publicación de NodePorts a las direcciones de la tailnet. Las ACL, el cortafuegos y las NetworkPolicies complementan esa restricción. |
| `write-kubeconfig-mode: "0600"` | Limita la lectura local de un archivo con privilegios administrativos. |
| `insightfulgames.io/entrada=true` y `insightfulgames.io/respaldos=true` | Fijan los WAF al nodo con el nombre y el certificado de entrada y reservan el destino del volumen local de respaldos. Los respaldos se habilitan por separado. |

El instalador fija la versión de K3s e intenta desactivar el SNAT de rutas de subred en PC-A. Compruebe la IP de origen que observa el WAF antes de atribuir resultados a su limitación por IP. [Configuración de red de K3s](https://docs.k3s.io/networking/basic-network-options)

### Instalar PC-A y unir PC-B

En PC-A:

```bash
sudo bash k8s/herramientas/instalar_nodo.sh pc-a --sin-ufw
sudo k3s kubectl wait --for=condition=Ready node/pc-a --timeout=5m
```

Transfiera el archivo de incorporación por un canal privado. En esta instalación se usó un archivo con permisos restringidos. La secuencia siguiente usa Taildrop si la política de la tailnet lo permite para ambos equipos. Si antes había otras transferencias pendientes, gestione esos archivos por separado. No vuelque el token en terminales, chats, argumentos de comandos o archivos versionados. [Transferencia por Taildrop](https://tailscale.com/docs/features/taildrop?tab=linux)

```bash
# PC-A
sudo tailscale file cp /var/lib/rancher/k3s/server/node-token "$IG_B_IP:"

# PC-B, desde su consola o SSH por Tailscale
IG_A_IP=$IG_PEER_IP
IG_JOIN_DIR=$(mktemp -d)
chmod 700 "$IG_JOIN_DIR"
sudo tailscale file get "$IG_JOIN_DIR"
sudo chmod 600 "$IG_JOIN_DIR/node-token"
sudo bash k8s/herramientas/instalar_nodo.sh pc-b --ip-pc-a "$IG_A_IP" \
  --token-file "$IG_JOIN_DIR/node-token"
systemctl is-active k3s-agent
sudo rm -f -- "$IG_JOIN_DIR/node-token"
rmdir -- "$IG_JOIN_DIR"
```

Si Taildrop no está disponible, entregue el mismo archivo por un canal autenticado, como SSH con verificación de host. Ejecute el instalador con la ruta al archivo recibido de modo `0600` o `0400` y elimine esa copia tras confirmar la unión. El instalador conserva su propia copia restringida para reinicios del agente. El token de formato seguro de K3s permite al agente validar la CA del servidor al establecer la unión. [Tokens de K3s](https://docs.k3s.io/cli/token)

### Acceso de administración y almacenamiento

En PC-A, desde la shell del operador:

```bash
umask 077
IG_SESSION=$(mktemp -d)
sudo install -m 600 -o "$(id -u)" \
  /etc/rancher/k3s/k3s.yaml "$IG_SESSION/kubeconfig"
export KUBECONFIG="$IG_SESSION/kubeconfig"
export NS=insightfulgames

kubectl config current-context
kubectl wait --for=condition=Ready node/pc-a node/pc-b --timeout=5m
kubectl get nodes -o wide
kubectl get storageclass
kubectl -n kube-system get deployment coredns local-path-provisioner metrics-server
kubectl top nodes
```

Se esperan dos nodos `Ready`, `local-path` como clase predeterminada y el aprovisionador disponible. `kubectl top` puede tardar en disponer de muestras cuando `metrics-server` acaba de arrancar. En una terminal nueva vuelva a exportar `KUBECONFIG` con la ruta privada original si todavía existe o cree otra copia como en el bloque. Sin un contexto utilizable, un comando `kubectl` puede intentar conectarse a `localhost:8080`. La copia del servidor con API en loopback se usa en PC-A. Para otro equipo, gestione un kubeconfig con el servidor y la CA correctos y permisos limitados. [Acceso al clúster K3s](https://docs.k3s.io/cluster-access)

## 3. Credenciales, imágenes y renderizado temporal

Obtenga el `.env` original por un canal privado. Mantenga `.env` y `.env.k3s` con permisos `0600` en la raíz del repositorio. Genere **solo si falta** `.env.k3s`. La contraseña de replicación MySQL ocupa 32 caracteres hexadecimales y la de PostgreSQL, 48. [Contrato de variables](../k8s/VARIABLES.md#3-crear-los-secrets) En una instalación con datos existentes, conserve los valores vigentes o coordine su rotación. Una sustitución del archivo local por sí sola puede desincronizar el Secret y los usuarios de las bases de datos.

```bash
(
  set -euo pipefail
  umask 077
  if [ ! -e .env.k3s ]; then
    set -o noclobber
    mysql_repl=$(openssl rand -hex 16)
    postgres_repl=$(openssl rand -hex 24)
    {
      printf '%s\n' 'MYSQL_REPLICATION_USER=ig_mysql_repl' 'POSTGRES_REPLICATION_USER=ig_pg_repl'
      printf 'MYSQL_REPLICATION_PASSWORD=%s\n' "$mysql_repl"
      printf 'POSTGRES_REPLICATION_PASSWORD=%s\n' "$postgres_repl"
    } > .env.k3s
  fi
  chmod 600 .env .env.k3s
  for privado in .env .env.k3s certs/internal/ca/ca.key out/k8s-dos-nodos/5-borde.yaml; do
    git check-ignore -q -- "$privado"
  done
)
test -z "$(git ls-files -- .env .env.k3s certs)"
python3 -B k8s/herramientas/crear_secrets.py --env .env --env .env.k3s
python3 -B k8s/validar_k8s.py --controles-negativos
```

Las imágenes propias del experimento están referenciadas con la etiqueta `b61c15f64927`. Se verificaron **21 referencias para `linux/amd64`** sin autenticación previa, incluidas las imágenes externas y BusyBox de diagnóstico. Las etiquetas propias pueden cambiar en el registro. Para una nueva ejecución registre también los `imageID` efectivos. Revise la [guía de imágenes](../k8s/IMAGENES.md) si una referencia dejó de estar publicada o requiere autenticación.

En PC-A, obtenga el nombre MagicDNS y renderice el perfil con los scripts versionados. La validación estática acepta marcadores en las plantillas. El renderizador comprueba que las etapas resultantes carezcan de marcadores y objetos Secret. La opción `--listar` muestra el inventario local de imágenes. La orden sin esa opción valida la disponibilidad en el registro.

```bash
IG_A_DNS=$(tailscale status --json | python3 -c \
  'import json,sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))')
export IG_A_DNS
export IG_ORIGIN="https://$IG_A_DNS:30443"
export IG_RENDER_DIR="${IG_RENDER_DIR:-out/k8s-dos-nodos}"
python3 -B k8s/herramientas/preparar_perfil.py --nombre-pc-a "$IG_A_DNS" \
  --nodos 2 --perfil reducido --salida "$IG_RENDER_DIR"
python3 -B k8s/herramientas/verificar_imagenes.py "$IG_RENDER_DIR/5-borde.yaml"
```

Para reaplicar al clúster reparado conservando la revisión del primario MySQL, añada `--particion-mysql 1` al comando de renderizado. Para una instalación nueva use el comando mostrado. `--comprobar` valida el perfil localmente sin escribir archivos. El perfil normal y el reducido de tres nodos se describen en [la guía de ampliación](../k8s/DESPLIEGUE-3-PCS.md).

El perfil reducido versionado ya limita MySQL y PostgreSQL a dos instancias. El renderizador para dos nodos ajusta los StatefulSets y el arranque de **los dos** conjuntos MongoDB a dos miembros. Mantiene la antiafinidad obligatoria, las tres réplicas del gateway y los **33 Pods de aplicación**. Use los YAML generados en las seis etapas acumulativas.

Para el borde, genere la CA y los dos certificados internos. El generador reutiliza los archivos existentes. En Kubernetes basta que el operador pueda leer las claves locales al crear los Secrets.

```bash
(umask 077; python3 -B backend/reverse-proxy/secure-channel/generar_certs_internos.py)
chmod 600 certs/internal/ca/ca.key certs/internal/reverse-proxy-{web,mobile}/tls.key
for entrada in web mobile; do
  openssl verify -CAfile certs/internal/ca/ca.crt -purpose sslserver \
    -verify_hostname "reverse-proxy-$entrada" "certs/internal/reverse-proxy-$entrada/tls.crt"
done
```

## 4. Aplicación de las seis etapas

La aplicación gradual localiza fallos de configuración y arranque en la capa que los origina y evita iniciar simultáneamente motores, bases y consumidores. Una ejecución de `--dry-run=server` valida el objeto ante la API y los controles de admisión. La disponibilidad de imágenes, la sincronización y la salud funcional se comprueban después de aplicar cada etapa.

### Etapa 0. Espacio de nombres y credenciales

Cree primero el Namespace para que la API pueda simular los recursos que lo referencian. En la instalación nueva del experimento las imágenes se descargaron sin credenciales adicionales. Para un registro privado, cree el Secret `dockerhub` siguiendo [la guía de imágenes](../k8s/IMAGENES.md#5-descargar-desde-el-clúster).

```bash
set -o pipefail
kubectl create namespace "$NS" --dry-run=client -o yaml | kubectl apply -f -
kubectl apply --dry-run=server --validate=strict -f "$IG_RENDER_DIR/0-base.yaml"
kubectl apply -f "$IG_RENDER_DIR/0-base.yaml"
python3 -B k8s/herramientas/crear_secrets.py --env .env --env .env.k3s \
  --aplicar --contexto "$(kubectl config current-context)"
kubectl -n "$NS" get configmap insightfulgames-acceso
kubectl -n "$NS" get networkpolicy

ig_etapa() (
  set -e
  etapa=$1
  archivo="$IG_RENDER_DIR/$etapa.yaml"
  kubectl apply --dry-run=server --validate=strict -f "$archivo"
  kubectl apply -f "$archivo"
  for recurso in $(kubectl -n "$NS" get deployment,statefulset -o name); do
    kubectl -n "$NS" rollout status "$recurso" --timeout=15m
  done
  kubectl -n "$NS" get pods,pvc -o wide
  kubectl top nodes
  kubectl -n "$NS" top pods --containers
)
```

El generador de Secrets usa `kubectl create` y preserva los Secrets que ya existen. En una reanudación, verifique cuáles están creados y compruebe que corresponden a los datos persistidos antes de continuar. Use consultas de nombres y tipos, sin volcar `data` ni `stringData`. Las claves y los certificados privados quedan fuera de Git. El kubeconfig administrativo se genera fuera del repositorio y debe entregarse solo por un canal privado.

### Etapa 1. Infraestructura de datos

```bash
ig_etapa 1-datos
kubectl -n "$NS" get statefulsets,pvc
kubectl -n "$NS" exec mysql-1 -c mysql -- sh -c \
  'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot -e "SHOW REPLICA STATUS\G" |
   awk "/Replica_(IO|SQL)_Running:|Last_(IO|SQL)_Errno:|Seconds_Behind_Source:/ {print}"'
for i in 0 1; do
  kubectl -n "$NS" exec "mysql-$i" -c mysql -- sh -c '
    MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot -N -e "
      SELECT @@GLOBAL.gtid_executed, @@GLOBAL.read_only, @@GLOBAL.super_read_only;
      SELECT VARIABLE_NAME, VARIABLE_VALUE FROM performance_schema.persisted_variables
      WHERE VARIABLE_NAME = \"super_read_only\";
    "
  '
done
kubectl -n "$NS" exec postgres-profile-1 -c postgres -- sh -c \
  'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "SELECT status FROM pg_stat_wal_receiver"'
```

Se esperan **nueve Pods**. Los conjuntos MongoDB, MySQL y PostgreSQL deben mostrar `2/2` y RabbitMQ `1/1`. Los PVC deben estar `Bound`. Confirme ambos hilos de MySQL en `Yes`, ausencia de errores, GTID aplicado y modo de solo lectura en la réplica. En PostgreSQL espere `streaming`. Para MongoDB use la [verificación de miembros y sincronización](../k8s/DATOS.md#verificación-de-mongodb). Compare los conjuntos GTID en un intervalo sin escrituras o compruebe que el secundario alcanzó una posición observada del primario. En la réplica se esperan `read_only=1`, `super_read_only=1` y el valor persistido de `super_read_only`. Un Pod con estado `Ready` por sí solo no es evidencia de sincronización.

En el despliegue histórico, una contraseña MySQL de 64 caracteres provocó el error `3056` aunque `mysql-1` figuraba `Ready`. La [evaluación](p4-readiness.md#incidente-de-replicación-mysql) conserva ese antecedente y su reparación. Una instalación nueva con el validador corregido debe crear la cuenta con una clave válida desde el principio.

### Etapas 2 a 4. Aplicación y orquestación

Ejecute cada línea después de verificar el resultado de la anterior.

```bash
ig_etapa 2-dominio
ig_etapa 3-hubs-workers
ig_etapa 4-gateways-frontend
```

| Etapa | Cargas incorporadas | Total esperado |
|---|---|---:|
| `2-dominio` | Auth, Profile/Stats, Game Logic, Tutor y ambos roles de Botcito | 20 Pods |
| `3-hubs-workers` | Single Player, Multiplayer, Timeout Worker y Analysis Worker | 24 Pods |
| `4-gateways-frontend` | Ambos gateways y frontend | 29 Pods, tres endpoints `Ready` de gateway web |

Antes del borde, compruebe la correspondencia entre réplicas y endpoints. Con dos nodos las tres copias pueden distribuirse `2+1`.

```bash
kubectl -n "$NS" get pods -l app.kubernetes.io/name=api-gateway-component -o wide
kubectl -n "$NS" get endpointslices \
  -l kubernetes.io/service-name=api-gateway-component \
  -o 'custom-columns=PODS:.endpoints[*].targetRef.name,READY:.endpoints[*].conditions.ready'
```

### Etapa 5. Infraestructura de entrada segura

En la consola de administración de Tailscale active **MagicDNS** y **HTTPS Certificates**. La emisión publica el nombre DNS completo en registros de transparencia de certificados. La accesibilidad de la aplicación sigue limitada por la red y las ACL. Confirme que el nombre MagicDNS de PC-A y el origen de navegador coinciden con `WS_ALLOWED_ORIGINS` y `CORS_ORIGINS` del ConfigMap aplicado. [Certificados HTTPS de Tailscale](https://tailscale.com/docs/how-to/set-up-https-certificates)

```bash
test "$(kubectl -n "$NS" get configmap insightfulgames-acceso -o jsonpath='{.data.WS_ALLOWED_ORIGINS}')" = "$IG_ORIGIN"
test "$(kubectl -n "$NS" get configmap insightfulgames-acceso -o jsonpath='{.data.CORS_ORIGINS}')" = "$IG_ORIGIN"
kubectl -n "$NS" create configmap ca-interna --from-file=ca.crt=certs/internal/ca/ca.crt
for entrada in web mobile; do
  kubectl -n "$NS" create secret tls "reverse-proxy-$entrada-tls" \
    --cert="certs/internal/reverse-proxy-$entrada/tls.crt" \
    --key="certs/internal/reverse-proxy-$entrada/tls.key"
done
```

En la instalación inicial, el script consultaba el origen del archivo fuente. Tras corregir el nombre, otra ejecución tampoco creó `waf-tls`. La causa de ese segundo fallo histórico sigue sin confirmarse. El script de la integración ahora verifica los dos orígenes en el ConfigMap desplegado y admite la ausencia del Secret en la primera emisión. Puede usarlo en PC-A con `sudo bash k8s/herramientas/certificado_tailscale.sh --nombre "$IG_A_DNS"`. El siguiente procedimiento manual fue el que funcionó en el experimento:

```bash
(
  set -euo pipefail
  umask 077
  tls_dir=$(mktemp -d)
  trap 'sudo rm -f -- "$tls_dir/tls.key" "$tls_dir/tls.crt"; rmdir -- "$tls_dir"' EXIT
  sudo tailscale cert --cert-file "$tls_dir/tls.crt" --key-file "$tls_dir/tls.key" "$IG_A_DNS"
  sudo chmod 600 "$tls_dir/tls.key"
  sudo openssl x509 -in "$tls_dir/tls.crt" -noout -checkhost "$IG_A_DNS"
  sudo k3s kubectl -n "$NS" create secret tls waf-tls \
    --cert="$tls_dir/tls.crt" --key="$tls_dir/tls.key"
)
kubectl -n "$NS" get secret waf-tls -o name
ig_etapa 5-borde
curl -fsS --max-time 15 "$IG_ORIGIN/api/health"
```

Use `create secret` para la primera emisión. Para una renovación programada, consulte [ACCESO.md](../k8s/ACCESO.md#renovación). La clave privada de la CA interna permanece en el equipo operador. Los WAF montan únicamente su certificado.

Se esperan **33 Pods**. Pruebe desde otro cliente de la tailnet:

```bash
curl -fsS --max-time 15 "$IG_ORIGIN/api/health"
curl -sS -o /dev/null -w '%{http_code} %{redirect_url}\n' "http://$IG_A_DNS:30080/"
```

El primer comando debe devolver salud del gateway y el segundo debe redirigir a HTTPS en `30443`. Abra `$IG_ORIGIN`, autentíquese y compruebe una partida local mediante WSS. Para Android, use `https://$IG_A_DNS:30444/` como URL base del gateway móvil; el dispositivo debe acceder a la tailnet y resolver el nombre. Véanse las [opciones de compilación de Android](../mobile/README.md). Estas comprobaciones operativas se distinguen de la regresión de seguridad y de la medición del balanceador.

## 5. Diagnóstico y mantenimiento

| Síntoma | Comprobación |
|---|---|
| `kubectl` intenta conectar con `localhost:8080` | Revise `printf '%s\n' "$KUBECONFIG"` y `kubectl config current-context`. Vuelva a configurar el archivo privado de la sesión. |
| PC-B intermitentemente `NotReady` | En los dos extremos revise `tailscale status`, `tailscale ping` y `ping`, la MTU de `tailscale0`, el reloj y los puertos del enlace. En PC-B revise `sudo journalctl -u k3s-agent -n 80`. Correlacione los eventos del nodo con errores de sondeo antes de atribuir causa. |
| Base `Pending` o PVC sin vincular | Consulte `kubectl -n "$NS" describe pod <pod>` y la clase predeterminada. Con dos nodos deben usarse los YAML temporales. La antiafinidad reserva un hostname distinto para cada copia. |
| `ErrImagePull` o `ImagePullBackOff` | Examine el evento y la etiqueta/digest de la imagen. Compruebe red, registro y autenticación de descarga. |
| `CreateContainerConfigError` | Verifique los nombres de Secrets y ConfigMaps referidos por el Pod. Consulte metadatos y eventos sin volcar valores. |
| MySQL no sincroniza | Consulte los registros de `replica-init` localmente, los estados de ambos hilos y el límite de contraseña. Un reinicio repetido no corrige una credencial incompatible. No reinicialice el volumen. |
| TLS falla antes de HTTP | Use el nombre MagicDNS exacto y pruebe `curl -v` sin autenticación ni cookies. Compruebe SAN, vigencia y `waf-tls`. Para un 502 de WAF, revise la CA interna y el SAN del proxy de esa entrada. |
| WSS cierra con `4403` | Compare el origen real con el ConfigMap y compruebe que todas las cargas que lo leen hayan adoptado el valor. Un origen incluye esquema, nombre y puerto, sin barra final. |

Comandos de seguimiento:

```bash
kubectl -n "$NS" get events --sort-by=.lastTimestamp
kubectl -n "$NS" logs statefulset/mysql -c replica-init --tail=50
kubectl -n "$NS" logs deploy/waf-web --tail=50
kubectl -n "$NS" get deployment,statefulset,pod,pvc
kubectl get nodes
```

No publique registros de autenticación sin revisar su contenido. Consulte [pruebas y mediciones](testing-performance.md) para la sonda de conectividad, la recuperación del gateway y el procedimiento de balanceo. Ejecute pruebas destructivas o de carga solo dentro de su ventana autorizada.

### Caso observado de CSS y resolución DNS

En PC-A, Firefox mostró la aplicación sin estilos mientras PC-B la cargaba correctamente. El resolvedor local de PC-A no resolvió `cdn.tailwindcss.com`, las consultas DNS externas directas agotaron el tiempo de espera y una consulta DNS sobre HTTPS sí resolvió el dominio. El frontend carga Tailwind desde ese CDN en [`frontend/pages/+Head.tsx`](../frontend/pages/+Head.tsx#L18). No se registró una causa adicional del fallo DNS.

Para diagnosticar un caso equivalente, compare la resolución del sistema y una consulta directa. En Firefox revise las solicitudes del panel Red. Si DoH resuelve el CDN pero no el nombre privado, añada **solo** `$IG_A_DNS` a las excepciones de «DNS sobre HTTPS» para que MagicDNS resuelva el nombre dentro de la tailnet. Compruebe por separado ambos dominios al volver a cargar la página. Para contrastar con un resolvedor externo por HTTPS durante el diagnóstico, use la última consulta del bloque. Puede omitirla cuando el DNS normal funcione. Esta intervención corresponde al entorno observado; no es un requisito de instalación. Empaquetar Tailwind durante la construcción del frontend reduciría la dependencia externa del CDN. [Configuración de DoH y excepciones en Firefox](https://support.mozilla.org/es/kb/dns-sobre-https) · [Consulta DNS sobre HTTPS](https://developers.cloudflare.com/1.1.1.1/encryption/dns-over-https/make-api-requests/dns-json/)

```bash
getent ahostsv4 cdn.tailwindcss.com
dig +time=3 +tries=1 @1.1.1.1 cdn.tailwindcss.com A
getent ahostsv4 "$IG_A_DNS"
curl -fsS --max-time 10 -H 'accept: application/dns-json' \
  'https://cloudflare-dns.com/dns-query?name=cdn.tailwindcss.com&type=A'
```

## 6. Ampliar a PC-C y retirar la instalación

Para añadir PC-C, repita las comprobaciones, habilite los flujos entre los tres nodos, adapte una copia de su plantilla, transfiérale el token e instale el agente. Desde PC-A espere a que `node/pc-c` esté `Ready`. En una ampliación **con datos ya inicializados**, generar tres Pods por MongoDB crea el tercer miembro físico; agréguelo además al conjunto existente mediante `rs.add()` desde su primario autenticado y compruebe `SECONDARY` y sincronización. Preserve PVC, keyfiles y usuarios. Los perfiles normal y reducido de tres nodos ya declaran tres Pods por conjunto MongoDB. MySQL y PostgreSQL pueden mantener dos instancias si se elige el perfil reducido. Compruebe la nueva colocación efectiva del gateway antes de medir tolerancia a fallos. [Topología de tres nodos](../k8s/DESPLIEGUE-3-PCS.md) · [Incorporación de miembros a MongoDB](https://www.mongodb.com/docs/v7.0/tutorial/expand-replica-set/)

Para un cierre ordinario, compruebe el contexto, retire tráfico y, tras la ventana de pruebas, escale a cero las cargas de aplicación del Namespace dedicado. Conserve los StatefulSets, PVC, Secrets y el Namespace. Deje la parada de las bases para una ventana posterior con respaldo verificado. Evite `kubectl delete -f` con una etapa acumulativa: todas contienen el Namespace y su eliminación afectaría también a los PVC.

```bash
kubectl config current-context
kubectl -n "$NS" get deployment,statefulset,pvc
kubectl -n "$NS" scale deployment --all --replicas=0
kubectl -n "$NS" get pods,pvc
```

Para retirar también la red, use la **consola local** después de desactivar el despliegue y comprobar que el cortafuegos no sirve a otros servicios. Elimine la zona dedicada únicamente si fue creada para este clúster. Restaure la asociación anterior de `tailscale0`, si existía; quite de `trusted` solamente los CIDR que se añadieron para esta instalación. Si `IG_ZONE_ANTES` se perdió al abrir otra terminal, consulte el inventario previo antes de ejecutar la retirada. Para UFW en PC-B, obtenga los identificadores con `sudo ufw status numbered` y ejecute `sudo ufw delete <número>` solo para las reglas añadidas en esta instalación, desde el número mayor al menor. Si se modificó la política predeterminada de entrada, restáurela según el inventario previo. Preserve las reglas de otros servicios.

```bash
sudo firewall-cmd --permanent --zone=ig-k3s --remove-interface=tailscale0
case "${IG_ZONE_ANTES:-}" in
  ''|'no zone'|ig-k3s) ;;
  *) sudo firewall-cmd --permanent --zone="$IG_ZONE_ANTES" --change-interface=tailscale0 ;;
esac
sudo firewall-cmd --permanent --delete-zone=ig-k3s
# Solo para las fuentes que se añadieron en esta instalación:
# sudo firewall-cmd --permanent --zone=trusted --remove-source=10.42.0.0/16
# sudo firewall-cmd --permanent --zone=trusted --remove-source=10.43.0.0/16
sudo firewall-cmd --reload
sudo firewall-cmd --get-active-zones

# Cuando termine de usar esta sesión de administración:
unset KUBECONFIG
rm -f -- "$IG_SESSION/kubeconfig"
rmdir -- "$IG_SESSION"
```

La desinstalación de K3s es una retirada definitiva separada. Compruebe respaldos recuperables, retire primero los agentes y conserve los datos del servidor hasta confirmar la restauración o dar autorización para su eliminación. [Desinstalación de K3s](https://docs.k3s.io/installation/uninstall)
