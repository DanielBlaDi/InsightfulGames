# Despliegue en los 3 PCs del grupo (K3s + Tailscale), paso a paso

Guía para pasar de cero a la aplicación funcionando en el clúster: tres PCs del grupo unidos por Tailscale, con K3s.
Ordena lo que explican [ACCESO.md](ACCESO.md), [IMAGENES.md](IMAGENES.md), [VARIABLES.md](VARIABLES.md) y [K3S.md](K3S.md), y usa
los scripts de `k8s/herramientas/` para los pasos repetitivos.

> **Estado: preparado, sin ejecutar en los PCs.** Los scripts solo se han probado en modo `--simular`, en Git Bash con los
> comandos de Linux simulados; todavía no en un Linux real. La aplicación completa aún no ha corrido en Kubernetes: lo probado
> está en [docs/evidencias/RESUMEN-REPLICACION.md](../docs/evidencias/RESUMEN-REPLICACION.md). Versión para imprimir, más
> detallada: [GUIA-DESPLIEGUE-3-PCS.pdf](GUIA-DESPLIEGUE-3-PCS.pdf).

## Quién hace qué

| Papel | Quién | Qué hace |
|---|---|---|
| **PC-A** | El compañero con el equipo **más potente y que más tiempo pueda estar encendido** | Plano de control, entrada (WAF), respaldos. Si cae, no se puede entrar ([PENDIENTES.md](PENDIENTES.md), I5) |
| **PC-B, PC-C** | Los otros dos | Workers. Si un equipo es débil, que sea uno de estos |
| **Operador** | Normalmente el dueño de PC-A | `kubectl`, Secrets y despliegue de las etapas. Tiene el `.env` del proyecto |
| **Quien publica** | Cualquiera con Docker y el `.env` | Construye y publica las imágenes en Docker Hub |

Todos los comandos se ejecutan **dentro del Linux donde corre K3s** (VM, WSL2 o Linux nativo), salvo los marcados como Windows.
⚠ = cambia un equipo, el clúster o un servicio externo.

## Fase 0. Antes de empezar (una vez)

1. **Tailscale.** Una cuenta para el grupo (o la de uno, invitando a los demás). En la consola de administración:
   - **DNS → MagicDNS: activado**, y **HTTPS Certificates: activado** (certificado público, [ACCESO.md](ACCESO.md#3-certificados)).
   - **Machines → los tres nodos → Disable key expiry** cuando estén unidos (fase 2). Si no, a los 180 días el nodo sale del tailnet
     y del clúster.
   - ACL: la predeterminada deja que todos los equipos del tailnet se vean, suficiente para empezar. Para restringir quién llega a
     los puertos 30080, 30443 y 30444 de PC-A: [ACCESO.md](ACCESO.md#2-cerrar-los-nodeport-a-todo-lo-que-no-sea-tailscale).
2. **Docker Hub.** Una organización o un usuario donde publicar las 15 imágenes, y decidir si los repositorios son públicos o privados
   ([PENDIENTES.md](PENDIENTES.md), A5).
3. **Elegir PC-A.** Si hay dudas, primero la fase 3 en los tres equipos y luego se decide.

## Fase 1. Linux en cada PC

K3s necesita Linux. Elegir una opción por PC (pueden ser distintas):

| Opción | Cuándo | Cómo |
|---|---|---|
| **A. VM Ubuntu Server 24.04 (recomendada)** | Windows con Hyper-V (Pro) o VirtualBox | 4 vCPU, **8 GiB** (o 6 GiB con el perfil reducido) y 40 GB de disco. La red NAT de la VM sirve: Tailscale atraviesa NAT |
| **B. WSL2** | Si no se puede tener una VM | Ubuntu 24.04 desde la Microsoft Store. Ajustes abajo |
| **C. Linux nativo** | Si el PC ya tiene Linux | Nada especial |

**WSL2**, antes de seguir:
- Dentro de Ubuntu, `/etc/wsl.conf`:
  ```ini
  [boot]
  systemd=true
  ```
- En Windows, `%UserProfile%\.wslconfig` (Windows):
  ```ini
  [wsl2]
  memory=8GB
  processors=4
  vmIdleTimeout=-1
  ```
- Después `wsl --shutdown` (Windows) y volver a abrir Ubuntu. Mientras el equipo sea nodo, Windows no debe suspenderse.
- Riesgo conocido: Docker Desktop y WSL comparten la máquina virtual. Si Docker Desktop se cuelga, el nodo cae con él.

En el Linux elegido:
```bash
sudo apt update && sudo apt install -y curl ufw git python3 python3-yaml python3-cryptography
git clone https://github.com/DanielBlaDi/InsightfulGames.git && cd InsightfulGames
git switch daniel/k8s-3-pcs
```

## Fase 2. Tailscale en ese Linux

```bash
curl -fsSL https://tailscale.com/install.sh | sh          # ⚠
sudo tailscale up --hostname pc-a                          # ⚠ pc-b / pc-c en los otros
tailscale ip -4                                            # anotar: IP de Tailscale de este nodo
```
- El nodo es **el Linux**, no Windows: si Windows también tiene Tailscale, son dos equipos distintos del tailnet.
- **Los tres nodos deben quedar a nombre del mismo usuario de Tailscale** (el dueño de la cuenta abre el enlace que imprime
  `tailscale up` y aprueba el equipo). Taildrop, con el que se pasa el token en la fase 5, solo envía entre equipos del mismo usuario.
- Con `--hostname pc-a`, el nombre MagicDNS de PC-A queda `pc-a.<tailnet>.ts.net`. Se ve con
  `tailscale status --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["Self"]["DNSName"])'`.
- Desactivar la caducidad de la clave de los tres nodos (fase 0).

## Fase 3. ¿Sirve el equipo?

```bash
bash k8s/herramientas/comprobar_nodo.sh                    # solo lee
```

| Veredicto | Significa |
|---|---|
| `SIRVE` | 4 CPU y ~8 GiB: configuración completa |
| `SIRVE CON EL PERFIL REDUCIDO` | 4 CPU y ~6 GiB |
| `SOLO COMO PC-B O PC-C` | 2 CPU y ~4 GiB: perfil reducido, y aguanta perder este nodo pero no a otro |
| `NO SIRVE TODAVÍA` | Corregir lo que diga (systemd, vxlan, Tailscale...) y repetir |

**Si algún PC no da `SIRVE`, todo el clúster usa el perfil reducido** (`k8s/perfiles/reducido/`): mismas etapas y mismos servicios,
con MySQL y PostgreSQL en 1 principal + 1 réplica y menos memoria pedida ([K3S.md](K3S.md), sección 10). Se mantienen las 3 réplicas
del gateway web, Game Logic y Botcito.

## Fase 4. Completar la configuración del repositorio

Lo hace una persona, con las tres IP y el nombre de PC-A, y lo sube a la rama para que los demás lo tengan:
```bash
python3 k8s/herramientas/completar_marcadores.py --simular \
  --ip-pc-a 100.x.x.x --ip-pc-b 100.y.y.y --ip-pc-c 100.z.z.z --nombre-pc-a pc-a.<tailnet>.ts.net
python3 k8s/herramientas/completar_marcadores.py \
  --ip-pc-a 100.x.x.x --ip-pc-b 100.y.y.y --ip-pc-c 100.z.z.z --nombre-pc-a pc-a.<tailnet>.ts.net
git add k8s && git commit -m "k8s: IP de Tailscale y nombre de PC-A" && git push      # ⚠
```
Todavía dirá `NO DESPLEGABLE` por Docker Hub y el commit de las imágenes: se completan en la fase 6. Los demás hacen `git pull`.

## Fase 5. K3s en los nodos

**PC-A primero:**
```bash
sudo bash k8s/herramientas/instalar_nodo.sh pc-a --simular
sudo bash k8s/herramientas/instalar_nodo.sh pc-a           # ⚠ configuración, ufw, Tailscale e instalación de K3s
sudo k3s kubectl get nodes -o wide                         # pc-a Ready, INTERNAL-IP 100.x
```
El script se niega a activar `ufw` si estás conectado por SSH desde fuera de Tailscale (te cortaría); `--sin-ufw` lo omite.

Después, una vez en PC-A, para que el operador use `kubectl` sin `sudo` (el contexto se llama `default`). El `kubectl` de K3s
solo lee `~/.kube/config` si `KUBECONFIG` lo indica:
```bash
mkdir -p ~/.kube && sudo install -m 600 -o "$USER" /etc/rancher/k3s/k3s.yaml ~/.kube/config
echo 'export KUBECONFIG=$HOME/.kube/config' >> ~/.bashrc && export KUBECONFIG=$HOME/.kube/config
kubectl get nodes
```

**El token**, de PC-A a PC-B y PC-C por un canal privado (nunca por el repositorio ni por un chat), por ejemplo con Taildrop:
```bash
# en PC-A (el archivo es de root: lo envía sudo, sin copias intermedias)
sudo tailscale file cp /var/lib/rancher/k3s/server/node-token pc-b:
sudo tailscale file cp /var/lib/rancher/k3s/server/node-token pc-c:
# en PC-B / PC-C
sudo tailscale file get ~/ && sudo chmod 600 ~/node-token      # queda de root: solo lo lee sudo
```

**Después PC-B y PC-C:**
```bash
sudo bash k8s/herramientas/instalar_nodo.sh pc-b --token-file ~/node-token --simular
sudo bash k8s/herramientas/instalar_nodo.sh pc-b --token-file ~/node-token       # ⚠
sudo rm -f ~/node-token
```

**Comprobar en PC-A:**
```bash
kubectl get nodes -o wide                                            # 3 nodos Ready, cada uno con su IP 100.x
kubectl get nodes -o json > /tmp/nodos.json
python3 k8s/herramientas/capacidad.py --nodos-json /tmp/nodos.json   # añadir --carpeta perfiles/reducido/etapas/5-borde si toca
```

**`kubectl` desde Windows** (opcional, para el operador): [K3S.md](K3S.md), sección 4. El API está en `https://<IP de PC-A>:6443`, que
ya figura en `tls-san`.

## Fase 6. Imágenes

En un equipo con Docker y el `.env`, con la rama al día y sin cambios sin commit:
```bash
bash k8s/herramientas/publicar_imagenes.sh --espacio <espacio>                                 # simulación
bash k8s/herramientas/publicar_imagenes.sh --espacio <espacio> --usuario <cuenta> --publicar   # ⚠ publica en Docker Hub
```
Al terminar imprime la etiqueta (`<commit>`, 12 caracteres). Entonces:
```bash
python3 k8s/herramientas/completar_marcadores.py --dockerhub <espacio> --commit <commit>      # debe terminar en DESPLEGABLE
git add k8s && git commit -m "k8s: imágenes <commit>" && git push                           # ⚠
```
Las imágenes no incluyen `k8s/`, así que estos commits no cambian lo construido. Si los repositorios son privados, crear el Secret
`dockerhub` con un token de solo lectura ([IMAGENES.md](IMAGENES.md), sección 5).

## Fase 7. Namespace y Secrets (operador)

En PC-A. El `.env` del proyecto llega a PC-A por un canal privado, nunca por Git (en WSL basta con copiarlo desde `/mnt/c/...`):
```bash
kubectl apply -k k8s/etapas/0-base                    # ⚠ (o perfiles/reducido/etapas/0-base): namespace y red por defecto
python3 k8s/herramientas/crear_secrets.py --env .env --env .env.k3s                          # comprueba, no cambia nada
python3 k8s/herramientas/crear_secrets.py --env .env --env .env.k3s --aplicar --contexto default # ⚠
```
- `.env.k3s` lleva las cuatro credenciales de replicación ([VARIABLES.md](VARIABLES.md#3-crear-los-secrets)). Nunca en Git.
- Los keyfile de MongoDB y la cookie de Erlang de RabbitMQ (`rabbitmq-erlang-cookie`) se generan al azar. Si los Secrets se crearon
  antes de que existiera la cookie, repetir `--aplicar`: los que ya existen dan `AlreadyExists` y se crea solo el que falta.
- TLS interno y `ca-interna`: si en PC-A no existe `certs/internal/`, crearlo con
  `python3 backend/reverse-proxy/secure-channel/generar_certs_internos.py`; después, los tres primeros comandos de
  [ACCESO.md](ACCESO.md#3-certificados).
- Certificado público, **en PC-A**:
  ```bash
  sudo bash k8s/herramientas/certificado_tailscale.sh --simular
  sudo bash k8s/herramientas/certificado_tailscale.sh                         # ⚠ Secret waf-tls
  sudo bash k8s/herramientas/certificado_tailscale.sh --instalar-renovacion   # ⚠ temporizador mensual
  ```

## Fase 8. Despliegue por etapas

[K3S.md](K3S.md), sección 5.3: etapas 1 a 5, una cada vez, con sus criterios para pasar a la siguiente. Con el perfil reducido, las
mismas etapas desde `k8s/perfiles/reducido/etapas/<n>`, **siempre** desde ahí.

En la etapa 1, RabbitMQ forma su clúster de 3 nodos en unos 3 minutos: `rabbitmq-0` espera 60 s y lo funda, y los otros dos se unen
a él. Los tres PCs deben estar encendidos.

## Fase 9. Prueba de humo

Desde cualquier equipo del tailnet:
1. Abrir `https://pc-a.<tailnet>.ts.net:30443`: **sin aviso de certificado**.
2. Registrarse, iniciar sesión y jugar una partida contra el bot hasta el final.
3. Pedir el análisis de la partida y esperar el resultado del Tutor.
4. Desde otro equipo, una partida entre dos jugadores.
5. App móvil, con Tailscale en el teléfono: `.\gradlew installDebug -PinsightfulDebugBaseUrl=https://pc-a.<tailnet>.ts.net:30444/`
   (Windows).
6. En los logs del WAF (`kubectl -n insightfulgames logs deploy/waf-web`) dos equipos aparecen con dos IP distintas (I4).
7. Desde fuera del tailnet, `https://pc-a.<tailnet>.ts.net:30443` **no responde**.

## Fase 10. Pruebas de tolerancia a fallos

[PRUEBAS-3-NODOS.md](PRUEBAS-3-NODOS.md): réplicas repartidas, Game Logic con 3 réplicas, caída de un nodo, recuperación de los hubs.

## Si algo falla

| Síntoma | Causa probable | Qué hacer |
|---|---|---|
| Un nodo `NotReady` | Tailscale desconectado, clave caducada o el PC suspendido | `tailscale status` en ese nodo; fase 0 (key expiry); en WSL, `vmIdleTimeout=-1` |
| Pods `Pending` | No cabe | `capacidad.py --nodos-json`; perfil reducido |
| `ErrImagePull` | Etiqueta o espacio mal escritos, o repositorio privado sin Secret | `validar_k8s.py --desplegable`; Secret `dockerhub` |
| `CreateContainerConfigError` | Falta un Secret | `crear_secrets.py` sin `--aplicar` dice cuál |
| Aviso de certificado en el navegador | Se entró por la IP, o `waf-tls` no es el de Tailscale | Entrar por el nombre; repetir `certificado_tailscale.sh` |
| El tablero se cierra (4403) | El origen no coincide con la barra del navegador | `comun/acceso-configmap.yaml` debe tener exactamente `https://pc-a.<tailnet>.ts.net:30443` |
| `rabbitmq-N` sin Ready; su log dice «esperando a que responda otro nodo» | Volumen vacío y los demás nodos de RabbitMQ caídos | Encender los demás: se une solo ([DATOS.md](DATOS.md#6-rabbitmq)) |
| Tras apagar los 3 PCs, RabbitMQ no arranca | Cada nodo espera al último que se apagó | Encender ese PC; si no va a volver, `force_boot` ([DATOS.md](DATOS.md#6-rabbitmq)) |
| Pods de nodos distintos no se hablan | Red entre Pods (flannel) por Tailscale | `comprobar_nodo.sh` (vxlan, tailscale0); `ufw status` debe permitir 8472/udp en tailscale0 |
