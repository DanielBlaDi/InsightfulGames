# Despliegue y pruebas en K3s (3 nodos)

Procedimiento por etapas para desplegar y probar los manifiestos de `k8s/` en el clúster de PC-A, PC-B y PC-C. Los comandos están en
PowerShell; con `kubectl` en Linux son los mismos, salvo las funciones `*-Ig*` de `k3s.ps1`.

> **Estado.** Nada se ha aplicado al clúster de tres nodos. Los tiempos y comportamientos de las secciones 8 y 9 son **lo esperado**,
> no resultados medidos. Antes de empezar: [PENDIENTES.md](PENDIENTES.md).
>
> En un K3d local de un nodo se probaron el gateway web y Botcito, sus NetworkPolicy y la recuperación al borrar un Pod (P1)
> ([evidencias](../docs/evidencias/fase2-k3d/README.md)). Esas pruebas se hicieron **con la configuración anterior a la
> reorganización en 22 servicios**: no demuestran que la configuración completa funcione (sección 12). El procedimiento para el clúster
> de tres nodos está en [PRUEBAS-3-NODOS.md](PRUEBAS-3-NODOS.md).

Índice:
1. Compatibilidad con K3s
2. Etapas de despliegue (Kustomize)
3. Qué necesita cada servicio para arrancar
4. Conexión desde Windows/PowerShell al clúster remoto
5. Despliegue paso a paso
6. Consultas seguras (distribución, logs, readiness, liveness, reinicios)
7. Pruebas de conectividad (NetworkPolicy)
8. Pruebas de recuperación (diseño, sin ejecutar)
9. Tolerancias y riesgo de duplicación con un nodo aislado
10. Capacidad: CPU y memoria con 3 y con 2 nodos
11. Qué se ha validado y qué falta ejecutar
12. Validación previa en un K3d local de un nodo

---

## 1. Compatibilidad con K3s

Revisión de todos los manifiestos. `validar_k8s.py` comprueba lo que se puede ver sin clúster.

| Aspecto | Qué usan los manifiestos | En K3s | Resultado |
|---|---|---|---|
| APIs | `v1`, `apps/v1`, `batch/v1`, `policy/v1`, `networking.k8s.io/v1`, `rbac.authorization.k8s.io/v1` (propuesta de acceso) | Estables en todas las versiones soportadas | Compatible |
| Exposición | NodePort 30080, 30443 y 30444 en los WAF; el resto, ClusterIP | Escuchan en todas las interfaces salvo que se limite | Compatible con `nodeport-addresses` ([ACCESO.md](ACCESO.md)). Traefik y ServiceLB, desactivados |
| NetworkPolicy | Todo denegado; entrada y salida por `podSelector` y puerto | K3s las aplica con su controlador integrado (kube-router), salvo que el servidor arranque con `--disable-network-policy` o con otro CNI | Compatible; **verificar con la sección 7** |
| DNS | Nombres cortos; los proxies usan `10.43.0.10` | Es la IP de CoreDNS con los rangos por defecto | Compatible si no se cambia `--service-cidr` |
| Sondas | `httpGet` y `exec` | Las hace el kubelet desde el nodo | Compatible (ver nota sobre NetworkPolicy en 7) |
| `seccompProfile: RuntimeDefault`, `emptyDir` en memoria | Estándar | containerd de K3s los soporta | Compatible |
| Reparto por nodo | `topologySpreadConstraints` y `podAntiAffinity` con `kubernetes.io/hostname` | K3s pone esa etiqueta en cada nodo | Compatible |
| Métricas | `kubectl top` (no lo usan los manifiestos) | metrics-server incluido | Compatible |
| Almacenamiento (bases, RabbitMQ y respaldos) | `volumeClaimTemplates` sin `storageClassName` | La StorageClass por defecto es `local-path`: el volumen queda en el disco de **un** nodo | Compatible, con las consecuencias de [DATOS.md](DATOS.md#3-almacenamiento) |
| Imágenes | Docker Hub, con el commit como etiqueta | K3s usa containerd: **no ve las imágenes del Docker local** | Requiere publicarlas ([IMAGENES.md](IMAGENES.md)) |

No se ha encontrado nada exclusivo de otra distribución: no hay Routes de OpenShift, anotaciones de proveedores de
nube, `hostPath`, contenedores privilegiados ni StorageClass de un proveedor.

**Diferencias de K3s que afectan a las pruebas:**
- **Un solo plano de control, en PC-A.** Si cae, no hay API ni scheduler: nada se reprograma hasta que vuelva, y tampoco hay entrada. Las
  pruebas de caída de nodo solo tienen sentido sobre PC-B o PC-C.
- **Sin taints en PC-A.** K3s no los pone por defecto, y no hay que añadirlos: las bases necesitan los tres nodos.
- **Parar el servicio no apaga los contenedores.** `systemctl stop k3s` o `systemctl stop k3s-agent` deja
  corriendo los contenedores (los shims de containerd siguen vivos). El nodo pasa a `NotReady`, pero los procesos
  siguen atendiendo: simula un **nodo aislado**, no una caída. Para simular una caída real: apagar la máquina
  virtual o ejecutar `k3s-killall.sh` en el nodo (sección 8).

---

## 2. Etapas de despliegue (Kustomize)

Cada componente se puede aplicar solo. Las etapas son **acumulativas**: aplicar una no retira nada de la anterior. `k8s/kustomization.yaml`
es idéntico a la etapa 5 (lo comprueba `validar_k8s.py`).

| Etapa | Añade | Pods (total) |
|---|---|---|
| `0-base` | Namespace, origen público, todo denegado salvo DNS | 0 |
| `1-datos` | RabbitMQ (3 nodos) y las cuatro bases, con sus réplicas | 15 |
| `2-dominio` | Auth, Profile, Botcito ×2, Game Logic, Tutor | 27 |
| `3-hubs-workers` | Single Player, Multiplayer, Timeout Worker, Analysis Worker | 31 |
| `4-gateways-frontend` | Los dos gateways y el frontend | 36 |
| `5-borde` | Reverse proxies y WAF: **abre el acceso desde Tailscale** | 40 |

Los respaldos (`k8s/respaldos`) van aparte, cuando se decidan sus horarios. Convienen después de la etapa 1.

---

## 3. Qué necesita cada servicio para arrancar

| Servicio | Para llegar a Ready | Además, para funcionar |
|---|---|---|
| RabbitMQ, bases | Sus Secrets, un volumen y un nodo libre por copia | — |
| Auth, Profile, Game Logic | Su Secret y su base (la esperan en un `initContainer`) | RabbitMQ |
| Tutor, Analysis Worker | Su Secret y MongoDB Analysis | RabbitMQ; Analysis Worker, también Game Logic y Botcito Analysis |
| Botcito ×2 | — | — |
| Single Player, Multiplayer | Su Secret y el ConfigMap `insightfulgames-acceso` | Game Logic, RabbitMQ |
| Timeout Worker | Game Logic | — |
| Gateways | `insightful-jwt`; el web, también `insightfulgames-acceso` | Los servicios que llaman |
| Frontend | — | Gateway web |
| Proxies | Su Secret TLS | Frontend y gateways |
| WAF | `waf-tls`, `ca-interna`, el Service de su proxy y la etiqueta de PC-A | Su proxy |

Si falta un Secret o un ConfigMap, el Pod queda en `CreateContainerConfigError` o `ContainerCreating`.

---

## 4. Conexión desde Windows/PowerShell al clúster remoto

### 4.1 Instalar kubectl (una vez)

```powershell
winget install -e --id Kubernetes.kubectl
kubectl version --client
```

La versión del cliente debe estar como mucho a una versión menor de la del servidor K3s (`kubectl version` lo
muestra cuando hay conexión).

### 4.2 Obtener las credenciales (de infraestructura, por un canal privado)

Nunca por el repositorio ni por un chat compartido. Hay dos opciones:

**A. Recomendada: cuenta limitada al namespace.** Infraestructura aplica `k8s/propuestas/acceso-equipo/rbac.yaml` y
te entrega dos cosas: el certificado de la CA del clúster (público, `server-ca.crt`) y un token temporal:
```bash
# en el servidor, lo ejecuta infraestructura
kubectl apply -f rbac.yaml
kubectl -n insightfulgames create token equipo-pruebas --duration=8h
```
Con eso, en PowerShell se arma un kubeconfig propio. El token se pide sin eco, así que no queda en el historial:
```powershell
$kc  = "$HOME\.kube\insightful-k3s.yaml"
$ca  = "$HOME\.kube\insightful-k3s-ca.crt"          # el certificado que te entregaron
$api = 'https://<IP-o-DNS-del-servidor>:6443'
New-Item -ItemType Directory -Force "$HOME\.kube" | Out-Null
kubectl config --kubeconfig=$kc set-cluster insightful-k3s --server=$api --certificate-authority=$ca --embed-certs=true
$s = Read-Host 'Token' -AsSecureString
$t = [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($s))
kubectl config --kubeconfig=$kc set-credentials equipo-pruebas --token=$t
Remove-Variable t, s
kubectl config --kubeconfig=$kc set-context insightful-k3s --cluster=insightful-k3s --user=equipo-pruebas --namespace=insightfulgames
```

**B. Copia de `/etc/rancher/k3s/k3s.yaml`.** Es administrador de todo el clúster: úsala solo si infraestructura lo
decide así. Hay que cambiar `server: https://127.0.0.1:6443` por la dirección del servidor, y esa dirección debe
estar en el certificado del API (opción `--tls-san` de K3s). Si no lo está, `kubectl` dará un error x509. **No usar
`insecure-skip-tls-verify`**: es el mismo criterio que el proyecto aplica al TLS.

**Si el puerto 6443 no es accesible desde tu red:** usa un túnel SSH (el cliente OpenSSH viene con Windows) y deja
`server: https://127.0.0.1:6443`. El certificado de K3s incluye 127.0.0.1 por defecto, así que el TLS sigue
validándose.
```powershell
ssh -N -L 6443:127.0.0.1:6443 <usuario>@<servidor>      # en otra ventana; Ctrl+C lo cierra
```

### 4.3 Proteger el archivo y usarlo solo en la sesión

```powershell
icacls "$HOME\.kube\insightful-k3s.yaml" /inheritance:r /grant:r "$($env:USERNAME):(R,W)"
$env:KUBECONFIG = "$HOME\.kube\insightful-k3s.yaml"   # solo esta ventana; no toca ~/.kube/config
kubectl config get-contexts
kubectl --context insightful-k3s get nodes -o wide
```

### 4.4 Cargar las funciones de consulta

```powershell
cd C:\ArquiSoft\Project\InsightfulGames
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass     # solo para esta ventana
. .\k8s\herramientas\k3s.ps1
Set-IgKubeconfig -Ruta "$HOME\.kube\insightful-k3s.yaml"
Set-IgContexto -Contexto insightful-k3s
Test-IgConexion          # versión, nodos y permisos (can-i)
```

`k3s.ps1` **solo** deja pasar verbos de lectura (`get`, `describe`, `logs`, `top`, `diff`, `rollout status`,
`auth can-i`...). `apply` solo pasa con `--dry-run=server`, `exec` solo para las comprobaciones de conectividad, y
`--raw` está bloqueado porque mostraría credenciales. Comprobado localmente: `delete`, `scale`, `drain`,
`cordon`, `rollout restart`/`undo` y `config use-context` quedan bloqueados.

---

## 5. Despliegue paso a paso

Los comandos que **cambian** el clúster están marcados con ⚠ y se ejecutan a mano, uno a uno.

### 5.1 Requisitos previos

1. Los tres nodos unidos y `Ready`, con su cortafuegos ([ACCESO.md](ACCESO.md), secciones 1 y 2).
2. Las imágenes publicadas ([IMAGENES.md](IMAGENES.md)).
3. Sin marcadores y validado **con `kubectl` instalado**:
   ```powershell
   python k8s\validar_k8s.py --desplegable
   ```

### 5.2 Etapa 0 y Secrets

```powershell
kubectl --context insightful-k3s apply -k k8s/etapas/0-base       # ⚠
python k8s\herramientas\crear_secrets.py --env .env --env .env.k3s --aplicar --contexto insightful-k3s   # ⚠ VARIABLES.md
```
Además, el Secret `dockerhub` si los repositorios son privados. Los certificados solo hacen falta en la etapa 5.

### 5.3 Etapas 1 a 5

El mismo ciclo en cada una. El primero valida en el servidor y no cambia nada:
```powershell
Test-IgValidacionServidor -Etapa 1-datos
kubectl --context insightful-k3s apply -k k8s/etapas/1-datos      # ⚠
Wait-IgRollout -Etapa 1-datos
Get-IgDistribucion; Get-IgSondas; Get-IgEndpoints
```

**Con el perfil reducido** (nodos de 4 CPU y 6 GiB; `herramientas/comprobar_nodo.sh` lo indica): las mismas etapas desde
`k8s/perfiles/reducido/etapas/<n>`, **en todas las etapas**, sin mezclarlas con `k8s/etapas/`. Solo cambia réplicas y requests
(MySQL y PostgreSQL con 1 principal + 1 réplica, Botcito de análisis con 2), así que en la etapa 1 hay dos copias de MySQL y de
PostgreSQL en lugar de tres:
```powershell
Test-IgValidacionServidor -Etapa 1-datos -Perfil reducido
kubectl --context insightful-k3s apply -k k8s/perfiles/reducido/etapas/1-datos      # ⚠
Wait-IgRollout -Etapa 1-datos
```

**Para pasar a la siguiente:** todo Ready, sin reinicios durante 10 minutos y sin eventos `Unhealthy`, más lo propio de cada etapa:

| Etapa | Comprobar |
|---|---|
| 1 | Una copia de cada base y un nodo de RabbitMQ por nodo; `rabbitmqctl cluster_status` con 3 nodos en marcha. `rs.status()` con un primario y dos secundarios. En MySQL, `SHOW REPLICA STATUS` sin errores; en PostgreSQL, dos filas en `pg_stat_replication`. Borrar un Pod de cada una y ver que conserva los datos |
| 2 | `/ready` correcto. Registrar un usuario crea su perfil. Pruebas de conectividad (sección 7) |
| 3 | Todas las colas de RabbitMQ con consumidor y de tipo `quorum` (`rabbitmqctl list_queues name type consumers`). Una partida vence por reloj |
| 4 | Con `port-forward` al gateway, partidas completas contra el bot y entre dos jugadores |
| 5 | Desde otro equipo de la red de Tailscale: página, login, partida y app. Desde fuera de ella, **sin respuesta**. Dos equipos se ven con dos IP en los logs del WAF |

Para probar el gateway web en la etapa 4, sin exponer nada:
```powershell
kubectl --context insightful-k3s -n insightfulgames port-forward svc/api-gateway-component 18080:8080   # otra ventana
Invoke-WebRequest -UseBasicParsing http://127.0.0.1:18080/health | Select-Object StatusCode, Content
```

**Si conviene separar fallos:** Game Logic y el gateway web se pueden arrancar con 1 réplica y subir a 3 cuando la etapa 5 funcione
(`kubectl scale`, ⚠). El siguiente `apply` vuelve a poner 3.

### 5.4 Volver atrás

- **Un componente:** `kubectl delete -k k8s/<componente>` ⚠. Los volúmenes de las bases no se borran.
- **Una versión:** la etiqueta anterior en `transformaciones/` y otro `apply`.
- **Nunca `kubectl delete -k` sobre una etapa completa:** las etapas incluyen el namespace, y al borrarlo desaparecen también los Secrets y
  **todos los volúmenes con sus datos**.

Ningún script de este repositorio ejecuta estos comandos.

---

## 6. Consultas seguras

Todas son de solo lectura (`k3s.ps1`):

| Qué | Función | Equivalente kubectl |
|---|---|---|
| Nodos, roles, taints, recursos asignables | `Get-IgNodos` | `kubectl get nodes -o wide` |
| Réplicas por nodo (Ready / terminando) | `Get-IgDistribucion` | `kubectl get pods -n insightfulgames -o wide` |
| Ready, reinicios, último motivo de terminación (OOMKilled, Error, código de salida) y fallos de sondas | `Get-IgSondas` | `kubectl get events --field-selector reason=Unhealthy` |
| Logs de todas las réplicas, con prefijo de Pod | `Get-IgLogs -Componente game-logic-component -Desde 15m` | `kubectl logs -l app.kubernetes.io/name=... --prefix` |
| Logs del contenedor anterior a un reinicio | `Get-IgLogs -Componente ... -Anterior` | `kubectl logs --previous` |
| Qué Pods reciben tráfico de cada Service | `Get-IgEndpoints` | `kubectl get endpointslices` |
| Eventos (solo avisos) | `Get-IgEventos -SoloAvisos` | `kubectl get events --field-selector type=Warning` |
| Consumo real | `Get-IgRecursos` | `kubectl top nodes / pods` |
| Registro continuo en CSV para las pruebas | `Watch-IgEstado -Intervalo 2` | — |
| Detalle de un Pod (sondas configuradas, eventos) | — | `kubectl describe pod <pod> -n insightfulgames` |

**Cómo leer liveness y readiness:**
- **Readiness fallida:** `Ready=False` sin reinicio, el Pod desaparece de `Get-IgEndpoints` y aparecen eventos
  `Unhealthy ... Readiness probe failed`.
- **Liveness fallida:** el contador de reinicios sube, el último motivo suele ser `Error` (exit 137 si lo mata el
  kubelet) y hay eventos `Liveness probe failed` seguidos de `Killing`.
- **`OOMKilled`:** el límite de memoria es bajo (los servicios Java limitan el heap al 60 %).
- **`CrashLoopBackOff` en Game Logic:** casi siempre es MongoDB (sección 3). Se diagnostica con
  `Get-IgLogs -Anterior`.

---

## 7. Pruebas de conectividad (NetworkPolicy)

### 7.1 Qué debe pasar

Todo está denegado, de entrada y de salida, salvo el DNS y los pares de `CONEXIONES` en `validar_k8s.py`. `Test-IgConectividad` prueba una
muestra con cuatro orígenes:

| Origen | Debe llegar a | A nada más |
|---|---|---|
| Pod sin permiso | — | ✔ |
| Como `reverse-proxy-web` | Gateway web, frontend | ✔ |
| Como `analysis-worker` | Game Logic, Botcito Analysis, RabbitMQ, MongoDB Analysis | ✔ |
| Gateway web (Pod real) | Auth, Game Logic, los dos hubs, Tutor, Botcito, Profile | ✔ |

### 7.2 Procedimiento

```powershell
kubectl --context insightful-k3s apply -k k8s/pruebas/conectividad     # ⚠ crea 3 Pods busybox sin privilegios
Test-IgConectividad      # no crea nada: hace exec desde esos Pods y desde el gateway real
kubectl --context insightful-k3s -n insightfulgames delete pod -l insightfulgames.io/prueba=conectividad   # ⚠ al terminar
```

`Test-IgConectividad` compara lo observado con lo esperado:
- `LLEGA`: hubo conexión.
- `TIMEOUT`: bloqueada por la política.
- `RECHAZADA`: el Service no tiene Endpoints listos; no es concluyente.

Los Pods de prueba terminan solos a las 2 h si se olvida borrarlos. Solo imitan a `reverse-proxy-web` y a
`analysis-worker`, cuyas etiquetas no selecciona ningún Service. Imitar a un componente con Service lo metería en sus
Endpoints, y `validar_k8s.py` lo impide.

**Interpretación:**
- **Si todo es `LLEGA`, también lo prohibido:** el clúster no aplica NetworkPolicy (K3s arrancado con
  `--disable-network-policy` o con un CNI sin soporte). Hay que hablarlo con infraestructura: la segmentación de
  `private_api` y `private_back` no existiría.
- **Si las sondas empiezan a fallar justo al aplicar las políticas:** el CNI está bloqueando el tráfico del kubelet
  hacia el Pod. Con el controlador de K3s no debería ocurrir; si ocurre, es un dato para infraestructura.
- **`kubectl port-forward` normalmente no pasa por la NetworkPolicy:** entra por el kubelet. No sirve para probar
  la segmentación, solo para comprobar que el servicio funciona.

---

## 8. Pruebas de recuperación (diseño; **no ejecutadas**)

El procedimiento paso a paso, con comandos y criterios de aprobación, está en [PRUEBAS-3-NODOS.md](PRUEBAS-3-NODOS.md).

Reglas comunes:
- Se ejecutan **a mano**, una acción cada vez, nunca en bucle. La única excepción es `k8s/pruebas/recuperacion_p1.sh` para P1: exige
  el contexto y borra un solo Pod por ejecución.
- Antes de cada prueba se registra el estado con `Watch-IgEstado` en otra ventana; el CSV sirve de evidencia.
- Se anota la hora exacta de la acción.
- Solo se pasa a la siguiente prueba cuando todo vuelve a estar Ready.
- Las pruebas de nodo se coordinan con infraestructura, que es quien tiene acceso a las máquinas.
- **Criterio de aborto:** si tras 10 minutos algo sigue sin recuperarse, se para la prueba, se guardan logs y eventos
  (`Get-IgLogs -Anterior`, `Get-IgEventos`) y no se ejecutan más pruebas.

Ventana de registro (déjala abierta durante cada prueba):
```powershell
. .\k8s\herramientas\k3s.ps1; Set-IgContexto -Contexto insightful-k3s
Watch-IgEstado -Intervalo 2        # muestra la ruta del CSV; Ctrl+C para parar
```

### P1. Borrar un Pod de un componente replicado (gateway, Game Logic, Botcito)

| | |
|---|---|
| Precondición | 3/3 Ready, distribución conocida (`Get-IgDistribucion`) |
| Acción ⚠ | `kubectl --context insightful-k3s -n insightfulgames delete pod <nombre-exacto>`, copiando el nombre de `Get-IgDistribucion` |
| Esperado | El Pod sale de los Endpoints; el ReplicaSet crea otro de inmediato; las otras 2 réplicas siguen atendiendo |
| Medir | En el CSV: segundos hasta 3/3 Ready. Errores vistos por un cliente durante la prueba (p. ej. `/health` en bucle por port-forward a otra réplica) |
| Éxito | El servicio nunca se queda sin réplicas Ready; vuelve a 3/3 |

### P2. Borrar el Pod de Single Player durante una partida `vs_bot`

| | |
|---|---|
| Precondición | Partida `vs_bot` en curso desde el frontend; anotar `gameId`, versión y reloj |
| Acción ⚠ | `kubectl ... delete pod <pod-single-player>` |
| Esperado | Corte del WebSocket; con `Recreate` y 1 réplica, un tiempo sin hub (arranque de la JVM); el cliente reconecta; el hub envía el estado de Game Logic; el gateway reanuda al bot si era su turno |
| Medir | Segundos sin hub (CSV); si el tablero, la versión y el reloj coinciden con Game Logic tras reconectar; si el reloj llegó a expirar |
| Éxito | La partida continúa con el estado correcto. Si el reloj expiró y timeout-worker la terminó, no es un fallo de Kubernetes, pero hay que anotarlo |

### P3. Borrar el Pod de Multiplayer durante una partida entre dos jugadores

Igual que P2, con dos navegadores. Hay que observar además:
- qué ven los dos jugadores;
- si alguno queda marcado como abandonado;
- que los plazos de reconexión se rearman completos al arrancar el Pod nuevo (`RecoverDeadlines`).

**Éxito:** la partida continúa, o termina solo por jugada o por reloj, nunca por un abandono incorrecto.

### P4. Caída real de un nodo (agente)

| | |
|---|---|
| Precondición | Etapa 5 desplegada; elegir PC-B o PC-C, nunca PC-A y qué Pods tiene (`Get-IgDistribucion`); preferir el nodo donde está un hub para medir la continuidad de la partida |
| Acción (infraestructura) ⚠ | Apagar la máquina virtual, o en el nodo `sudo /usr/local/bin/k3s-killall.sh` (para contenedores y red). **No** usar `systemctl stop k3s-agent` (eso es P5) |
| Cronología esperada | (1) Nodo `NotReady` tras el `node-monitor-grace-period` del clúster (40-50 s según la versión). (2) Sus Pods pasan a `Ready=False` y salen de los Endpoints. (3) **Hubs:** desalojo a los 30 s (`tolerationSeconds`) y recreación en otro nodo. (4) **Gateway, Game Logic y Botcito:** las réplicas del nodo caído no se recrean hasta pasados **300 s** (toleración por defecto); mientras, atienden las otras 2. (5) **Bases:** sus copias en ese nodo quedan `Terminating` (ver P6). Si una era la principal de MySQL o PostgreSQL, su servicio se detiene |
| Medir | Hora de la acción; hora de `NotReady`; hora en que cada componente vuelve a tener réplicas Ready; para el hub: tiempo total sin servicio y si la partida en curso continúa (como en P2/P3) |
| Recuperación | Encender el nodo. Kubernetes **no** reequilibra solo: las réplicas se quedan en los 2 nodos hasta un `kubectl rollout restart` ⚠ (decisión manual) |
| Éxito | Ningún componente replicado se queda sin réplicas Ready; los hubs vuelven; la partida en curso se recupera tras reconectar |

### P5. Nodo aislado de la red con los procesos vivos (partición)

Esta prueba existe por el riesgo de la sección 9.

| | |
|---|---|
| Acción (infraestructura) ⚠ | En el nodo que tiene un hub: `sudo systemctl stop k3s-agent` (el nodo deja de informar, los contenedores siguen vivos). Variante más realista: cortar con el cortafuegos solo el tráfico hacia el API (6443) y dejar el resto |
| Esperado | Nodo `NotReady`; a los 30 s el hub se desaloja **en el API** y se crea otro en otro nodo; el contenedor viejo **sigue corriendo** en el nodo aislado (infraestructura lo comprueba con `sudo k3s crictl ps`) |
| Observar | Si hay dos procesos del hub a la vez; si el viejo sigue consumiendo `game.finished` de RabbitMQ; en Multiplayer, si el viejo abandona partidas de jugadores que ya reconectaron al nuevo |
| Recuperación | `sudo systemctl start k3s-agent` (o quitar la regla del cortafuegos). El kubelet ve que su Pod está borrado y lo detiene |
| Éxito | No es una prueba de "aprobar": su objetivo es **medir** si hay duplicación y con qué efecto, para decidir entre las opciones de la sección 9 |

### P6. Caída del nodo de una base

- **MongoDB:** si era el primario, hay elección y el driver sigue al nuevo. Éxito: Game Logic sigue escribiendo con 2 de 3 miembros.
- **MySQL o PostgreSQL, si era una réplica:** nada se interrumpe. **Si era la principal,** Auth o Profile dejan de estar Ready hasta que el
  nodo vuelva o se promueva otra ([DATOS.md](DATOS.md#5-promover-una-réplica-mysql-y-postgresql)). Medir las dos opciones.
- **RabbitMQ:** siguen los otros dos nodos y las colas cuyo líder estaba allí eligen otro. Éxito: los servicios se reconectan solos,
  no se pierden eventos y, al volver el nodo, se pone al día ([DATOS.md](DATOS.md#6-rabbitmq)).
- **El Pod no se mueve:** con `local-path` su volumen está en el nodo caído, y la antiafinidad tampoco deja otro sitio.

### P7. Mantenimiento planificado: drenar un nodo

- **Acción (infraestructura) ⚠:** `kubectl drain <nodo> --ignore-daemonsets --delete-emptydir-data`, y después
  `kubectl uncordon <nodo>`.
- **Esperado:** los PDB dejan salir **una** réplica a la vez de cada componente replicado y de cada base. Los hubs se mueven con
  un corte breve: no tienen PDB a propósito, porque con 1 réplica bloquearía el drenado.

---

## 9. Tolerancias y riesgo de duplicación con un nodo aislado

**Configuración actual:**
- **Single Player y Multiplayer:** `tolerations` `not-ready`/`unreachable` con `tolerationSeconds: 30`, estrategia
  `Recreate` y 1 réplica.
- **Resto de componentes:** toleración por defecto de 300 s.

**Qué ocurre si un nodo queda aislado del plano de control pero sigue ejecutando procesos:**
1. El nodo deja de informar y pasa a `NotReady`/`Unknown`.
2. A los 30 s, el controlador marca el Pod del hub para borrado **en el API**. El kubelet del nodo aislado no
   recibe la orden, así que **el contenedor sigue vivo**.
3. El ReplicaSet ya no cuenta ese Pod y crea otro en un nodo sano. Desde ese momento hay **dos procesos del hub**.
4. El viejo sale de los Endpoints, así que no recibe conexiones nuevas a través del Service. Pero puede conservar
   WebSockets ya abiertos (si el aislamiento es parcial) y **sigue conectado a RabbitMQ y a Game Logic**.
5. **Efectos posibles:**
   - **Multiplayer:** el proceso viejo mantiene sus temporizadores de reconexión. Si un jugador reconectó al nuevo,
     el viejo puede **abandonar su partida** al vencer el plazo (llama a Game Logic). Es el riesgo más grave.
   - **Single Player y Multiplayer:** las colas `*.game-finished` son compartidas. El viejo puede consumir avisos de
     partidas cuyos jugadores ya están en el nuevo. El cliente no recibe el aviso de fin en directo, aunque el estado
     correcto esté en Game Logic.
   - **Componentes replicados (gateway, Game Logic, Botcito):** una réplica de más durante la partición no rompe
     nada nuevo. Game Logic condiciona cada escritura a la versión de la partida.
6. **`Recreate` no lo evita:** solo ordena las actualizaciones del Deployment, no los desalojos.
7. **El valor de 30 s no crea el problema, lo adelanta.** Con 300 s ocurriría igual, pero solo en particiones de
   más de 5 minutos. Con 30 s, un corte de red de un minuto ya basta para duplicar el hub.

**Opciones** (la decisión es del equipo; ninguna está aplicada):

| Opción | Evita la duplicación | Coste |
|---|---|---|
| a) Mantener Deployment y 30 s (estado actual) | No | Recuperación más rápida tras una caída real; riesgo durante particiones |
| b) Volver a 300 s | No (la reduce a particiones largas) | Hasta 5 min sin hub tras una caída real |
| c) StatefulSet de 1 réplica | **Sí**: Kubernetes no crea el sustituto hasta confirmar que el viejo terminó | Tras una caída real el hub **no vuelve solo**: hace falta que vuelva el nodo o que infraestructura aplique el taint `out-of-service`. Contradice la prioridad de recuperar la partida tras la caída de un nodo |
| d) Cambios en el código (responsables de Multiplayer y Single Player) | **Sí**, a nivel de aplicación | Abandono condicionado a un almacén compartido de presencia o a un *lease*, y avisos con reparto por Pod (los mismos cambios que hacen falta para replicar los hubs) |

**Recomendación:**
- Mantener (a) para las pruebas, porque es lo que permite medir la recuperación de una partida.
- Ejecutar P5 para cuantificar el riesgo.
- Considerar (d) un requisito de Multiplayer antes de producción.
- Si el equipo prioriza la consistencia sobre la disponibilidad, usar (c) solo para Multiplayer.

MongoDB no sufre este problema: el StatefulSet garantiza un solo Pod por identidad, y un primario
aislado deja de serlo al perder la mayoría. RabbitMQ tampoco: un nodo aislado de los otros dos se detiene
(`pause_minority`) y cierra las conexiones de sus clientes.

---

## 10. Capacidad: CPU y memoria con 3 y con 2 nodos

Solicitudes iniciales (`python k8s/herramientas/capacidad.py`), a partir del consumo en reposo, **sin medir con carga**:

| | Pods | CPU solicitada | Memoria solicitada | Límite de memoria |
|---|---|---|---|---|
| Bases y RabbitMQ | 15 | 3,24 | 7.392Mi | 17.280Mi |
| Aplicación y borde | 25 | 4,15 | 5.952Mi | 11.392Mi |
| **Total** | **40** | **7,39** | **13.344Mi** | **28.672Mi** |

Resultado para tres nodos iguales, reservando 400m de CPU y 900Mi por nodo para el sistema:

| Cada nodo | Con 3 nodos | Con uno caído |
|---|---|---|
| 2 CPU / 8 GiB | **No cabe** (CPU) | No cabe |
| 4 CPU / 6 GiB | Cabe | **No cabe** (memoria: quedan fuera Tutor, Analysis Worker y los WAF) |
| **4 CPU / 8 GiB** | Cabe | Cabe |
| 4 CPU / 12 GiB | Cabe | Cabe, con margen |

- **Mínimo recomendado: 3 nodos de 4 CPU y 8 GiB.** En una máquina virtual o WSL cuenta lo asignado, no lo que tiene el equipo.
- **Con el perfil reducido** (`perfiles/reducido/`: 37 Pods, 6,78 CPU y 11.264Mi solicitados): 3 nodos de 4 CPU y 6 GiB caben
  también con uno caído; de 4 CPU y 5 GiB, solo con los tres. Con un nodo pequeño (2 CPU y 4 GiB) junto a dos mayores cabe todo
  y se tolera perder el pequeño, pero no el grande: el pequeño debe ser PC-B o PC-C, nunca PC-A
  (`capacidad.py --carpeta perfiles/reducido/etapas/5-borde --nodo ...`).
- Con 8 GiB, la suma de los límites llega al 131 % de la memoria: si todo llegara a su límite a la vez, el sistema mataría procesos.
- Con un nodo caído quedan `Pending` cuatro copias de bases y un nodo de RabbitMQ: es lo esperado.
- PC-A lleva además los WAF, el plano de control y los respaldos: si algún equipo es más potente, debe ser ese.

Con los nodos reales (lectura):
```powershell
Save-IgNodosJson                                    # escribe %TEMP%\insightful-nodos.json
python k8s\herramientas\capacidad.py --nodos-json "$env:TEMP\insightful-nodos.json"
```

---

## 11. Qué se ha validado y qué falta ejecutar

### Validado sin clúster

| Comprobación | Resultado |
|---|---|
| `python k8s/validar_k8s.py --controles-negativos` | 688 de 688, y 55 de 55 errores provocados detectados, **renderizando con `kubectl kustomize`** v5.8.1 (2026-12-12, tras integrar la configuración de desarrollo y la comprobación del namespace por carpeta). Antes, 664 de 664 y 52 de 52 con el renderizador de Python |
| `validar_k8s.py --controles-negativos` con RabbitMQ en clúster | 723 de 723, y 67 de 67 errores provocados detectados, con `kubectl kustomize` y con el renderizador de Python (2026-12-13) |
| Scripts de las bases y respaldos, en contenedores | Correcto ([DATOS.md](DATOS.md#7-qué-se-ha-comprobado)) |
| Clúster de RabbitMQ con 3 contenedores: formación, caídas, volumen vacío y `force_boot` | Correcto ([DATOS.md](DATOS.md#7-qué-se-ha-comprobado)) |
| WAF y proxies con la configuración de sus ConfigMap, en contenedores | Correcto: rutas web y móvil, IP del cliente, `X-User-Id` vaciada, redirección al 30443 y bloqueo de una inyección SQL |
| `crear_secrets.py` | Solo en modo comprobación, sin clúster |
| `k3s.ps1` | **Modificado sin ejecutar**: no había PowerShell. Cargarlo y probarlo antes de usarlo |

### Probado en K3d local de un nodo (2026-12-12, configuración anterior a la reorganización)

Con las etapas `1-gateway-game-logic` a `3-hubs-websocket` y el ConfigMap `insightfulgames-origen-publico`, que se sustituyeron por las
etapas `0-base` a `5-borde` y por `insightfulgames-acceso`. Detalle en
[`docs/evidencias/fase2-k3d/`](../docs/evidencias/fase2-k3d/README.md).

| Nivel | Resultado |
|---|---|
| API de Kubernetes: `apply --dry-run=server --validate=strict` de las 3 etapas de entonces | Aceptadas (12, 22 y 30 objetos), sin avisos |
| Ejecución: gateway web (1 y 3 réplicas), Botcito juego y análisis (3 + 3) | 9 Pods Ready, 0 reinicios, uid 1001 / 10001, endpoints completos |
| Origen WebSocket (`k8s/pruebas/ws_origen.py`) | El origen configurado se acepta (4401 sin sesión) y uno ajeno se rechaza (4403) |
| NetworkPolicy entre Pods reales (sin la denegación por defecto actual) | Lo permitido llega y lo prohibido se rechaza; un Pod siempre puede llamarse a sí mismo |
| P1 sobre el gateway web, 4 rondas (`k8s/pruebas/recuperacion_p1.sh`) | Reemplazo Ready en 17,6-23,3 s; 0 fallos en 1.020 peticiones al Service |
| P1 sobre Botcito de juego, 2 rondas, con `/health` y jugadas reales | Reemplazo Ready en 31-32 s; `/health` sin fallos en 109 peticiones; 1 de 109 jugadas con 504 por timeout del motor con la CPU del nodo saturada |
| Defecto encontrado | `comun/` sin `namespace:`: corregido; `validar_k8s.py` comprueba ahora el namespace de cada carpeta aplicada sola |

### Probado en K3d local de un nodo con la configuración integrada (2026-12-12)

K3s v1.35.5. Detalle en [`docs/evidencias/fase2-k3d/`](../docs/evidencias/fase2-k3d/README.md), sección 8.

| Nivel | Resultado |
|---|---|
| `kubectl kustomize` de las seis etapas | Renderizan (4, 34, 65, 81, 97 y 118 objetos); `5-borde` idéntica a `k8s/`; 22 cargas y 38 Pods, todo en `insightfulgames`, sin Secrets |
| `apply --dry-run=server --validate=strict` de las seis etapas y de `desarrollo/k3d` | Aceptadas, sin errores ni avisos. No valida las imágenes ni los marcadores |
| `desarrollo/k3d` desplegado: gateway web y Botcito (3 + 3 + 3) | 9 Pods Ready, 0 reinicios, uid 1001 / 10001, sin credencial del registro, `kubectl diff` sin diferencias |
| Denegación por defecto de `comun/` y políticas de entrada y salida | 8 de 8 casos como se esperaba, incluida la salida fuera del clúster rechazada y el DNS permitido |
| Origen WebSocket desde `insightfulgames-acceso` | 4401 con el origen configurado y 4403 con uno ajeno |
| P1 sobre el gateway web y sobre Botcito de juego, una ronda cada uno | Reemplazo Ready en 27 s y 31 s; 240 de 240 y 49 de 49 peticiones correctas a través del Service |

Las bases, Game Logic, los hubs, los workers y el borde **no se han ejecutado en ningún clúster**: necesitan las etapas 1 a 5.

### Falta ejecutar en el clúster

1. `--dry-run=server` de las seis etapas en el clúster real (en K3d pasó; la versión de K3s puede ser otra).
2. El despliegue, con los criterios de la sección 5.3.
3. `Test-IgConectividad`: confirmar que K3s aplica las NetworkPolicy.
4. Que los NodePort no respondan fuera de Tailscale, y que llegue la IP real del cliente.
5. Un respaldo y una restauración reales.
6. Las pruebas P1 a P7 y la medición de recursos con carga (fase 3).

Hasta completar el punto 6 no se puede afirmar que exista tolerancia a fallos.

---

## 12. Validación previa en un K3d local de un nodo

Sirve para validar los manifiestos contra un API server real y para una primera prueba de recuperación antes de tener el clúster.
**No sustituye a las pruebas de las secciones 7 a 9:** con un nodo no hay reparto entre nodos, ni caída de un nodo, ni drenado. Está
pensado para un equipo con 2 CPU y unos 3,8 GiB para Docker, así que **no se despliegan los 22 servicios**.

### 12.1 Validar las seis etapas contra el API server (sin desplegarlas)

Desde la raíz del repositorio, en PowerShell:

```powershell
kubectl config get-contexts -o name                 # el de K3d suele ser k3d-<nombre-del-clúster>
$ctx = 'k3d-<nombre-del-clúster>'
. .\k8s\herramientas\k3s.ps1
Set-IgContexto -Contexto $ctx
Test-IgConexion

python k8s\validar_k8s.py --controles-negativos     # con kubectl instalado, renderiza con kubectl kustomize

# --dry-run=server rechaza los objetos de un namespace que no existe. Si el namespace insightfulgames no existe todavía,
# crearlo antes (kubectl create namespace insightfulgames ⚠). Ninguna de estas órdenes cambia el clúster:
Test-IgValidacionServidor -Etapa 0-base
Test-IgValidacionServidor -Etapa 1-datos
Test-IgValidacionServidor -Etapa 2-dominio
Test-IgValidacionServidor -Etapa 3-hubs-workers
Test-IgValidacionServidor -Etapa 4-gateways-frontend
Test-IgValidacionServidor -Etapa 5-borde
```

**Qué confirma:** que el API server de esa versión de K3s acepta todos los objetos (esquema, campos desconocidos, valores inválidos).
**Qué no confirma:** que existan las imágenes, que los Pods arranquen ni que las sondas respondan. Los marcadores `<PENDIENTE_...>` de
las imágenes y del origen público no los rechaza el API server: los detecta `validar_k8s.py --desplegable`.

### 12.2 Configuración de desarrollo: `k8s/desarrollo/k3d`

Despliega solo lo que llega a Ready sin bases de datos ni RabbitMQ: `comun/`, el gateway web y Botcito (juego y análisis), 9 Pods.
**No es la configuración de los tres nodos ni forma parte de ninguna etapa**; `validar_k8s.py` comprueba que sus valores no llegan a
`k8s/`. Cambia solo valores locales:
- origen público `https://localhost:8443` en `insightfulgames-acceso`, en lugar del nombre MagicDNS de PC-A;
- imágenes locales con la etiqueta `dev`, sin la credencial `dockerhub`;
- una política de salida para el Pod de prueba `prueba-como-reverse-proxy-web` hacia el gateway. En el clúster real la da
  `reverse-proxy-web-egress`; aquí no se despliega el proxy y, con la denegación por defecto de `comun/`, el Pod no podría salir.

```powershell
docker build -t api-gateway-component:dev -f backend\api-gateway\Dockerfile backend
docker build -t botcito-component:dev backend\botcito-component
docker tag botcito-component:dev botcito-analysis-component:dev
k3d image import api-gateway-component:dev botcito-component:dev botcito-analysis-component:dev -c <nombre-del-clúster>

# JWT de prueba: aleatorio, nunca se muestra (Git Bash; en PowerShell, Read-IgSecreto de la sección 5.2)
kubectl --context $ctx -n insightfulgames create secret generic insightful-jwt --from-literal=JWT_SECRET="$(openssl rand -base64 48)"   # ⚠
kubectl --context $ctx apply -k k8s\desarrollo\k3d                                                       # ⚠ 9 Pods
kubectl --context $ctx -n insightfulgames rollout status deploy/api-gateway-component --timeout=180s
kubectl --context $ctx -n insightfulgames rollout status deploy/botcito-component --timeout=240s
kubectl --context $ctx -n insightfulgames rollout status deploy/botcito-analysis-component --timeout=240s
```

**Si los Deployments ya existían con otra plantilla**, el `apply` hace un rolling update con `maxUnavailable: 0`: cada Deployment
necesita CPU libre para un Pod más (250m en Botcito) y en un nodo de 2 CPU no la hay. Los Pods nuevos se quedan `Pending`. Se
desbloquea bajando Botcito de análisis (`kubectl scale ... --replicas=1` ⚠), esperando a que **terminen** los rollouts del gateway y de
Botcito, y volviendo a aplicar `k8s/desarrollo/k3d` para recuperar las 3 réplicas. Ocurrió en la prueba de integración
(`docs/evidencias/fase2-k3d/resultados/28*`).

Comprobaciones:
```powershell
kubectl --context $ctx -n insightfulgames exec deploy/api-gateway-component -- id                  # uid=1001
kubectl --context $ctx -n insightfulgames port-forward svc/api-gateway-component 18080:8080        # otra ventana
python k8s\pruebas\ws_origen.py --url ws://127.0.0.1:18080 --permitido https://localhost:8443       # 4401 y 4403
```

### 12.3 Prueba P1 local con el script

Git Bash. El script exige el contexto explícito, comprueba que el Pod pertenece al componente indicado y borra un solo Pod:
```bash
kubectl --context k3d-insightful-test -n insightfulgames scale deploy/botcito-analysis-component --replicas=2   # ⚠ temporal
kubectl --context k3d-insightful-test apply -k k8s/pruebas/conectividad                                      # ⚠ 3 Pods de 10m
bash k8s/pruebas/recuperacion_p1.sh k3d-insightful-test gateway <pod-del-gateway> 60 normal                  # ⚠
bash k8s/pruebas/recuperacion_p1.sh k3d-insightful-test botcito <pod-de-botcito> 75 normal                   # ⚠
kubectl --context k3d-insightful-test -n insightfulgames delete pod -l insightfulgames.io/prueba=conectividad # ⚠
kubectl --context k3d-insightful-test apply -k k8s/desarrollo/k3d                                             # ⚠ análisis vuelve a 3
```
- Uso: `recuperacion_p1.sh <contexto> <gateway|botcito> <pod> [segundos] [normal|forzado]`.
- Para el gateway, el cliente es el Pod `prueba-como-reverse-proxy-web` y pide `/health`.
- Para Botcito, el cliente corre en un Pod del gateway y pide en cada vuelta `/health` y una jugada real (`POST /best-move`).
- En los dos casos llama al Service, no a un Pod concreto. Botcito tarda unos 30 s en volver a Ready: conviene darle 75 s o más.
- Con 9 réplicas, el nodo de 2 CPU solo tiene libres los 100m que necesita el reemplazo; los Pods cliente no caben sin bajar antes
  Botcito de análisis.

**Lo que esta prueba local no puede mostrar:**
- **Bases, Game Logic, hubs, workers y borde:** necesitan las etapas 1 a 5, que no caben en un nodo de 2 CPU.
- **Caída de nodo, partición y drenado (P4, P5, P7):** necesitan varios nodos.

Para retirar lo creado sin tocar el namespace: `kubectl --context $ctx delete -k k8s\desarrollo\k3d` ⚠ **borra también el namespace**
porque incluye `comun/`; para conservarlo, borrar solo los componentes (`kubectl delete -k k8s\api-gateway-web`, `k8s\botcito`) ⚠.

### 12.4 Laboratorio de varios nodos (preparado; no se pudo ejecutar en un portátil de 6 GB)

Para probar Game Logic con 3 réplicas sobre un mismo MongoDB y la caída de un nodo antes de tener el clúster. Necesita un
equipo con unos **8 GB libres para Docker**: en uno de 6 GB con otras aplicaciones abiertas, el equipo se quedó sin memoria
(`docs/evidencias/fase2-k3d/`, sección 9).

```bash
docker build -t game-logic-component:dev backend/GameLogic                       # unos 20 min la primera vez
k3d node create agente --cluster <nombre-del-clúster> --role agent --replicas 2  # ⚠ dos nodos más
k3d image import api-gateway-component:dev game-logic-component:dev -c <nombre-del-clúster>
kubectl --context $ctx -n insightfulgames scale deploy/botcito-component deploy/botcito-analysis-component --replicas=0   # ⚠ libera memoria
kubectl --context $ctx -n insightfulgames create secret generic game-logic-secrets \
  --from-literal=MONGO_URL='mongodb://mongo-0.mongo-headless:27017/insightfulgames_desarrollo?serverSelectionTimeoutMS=5000' \
  --from-literal=RABBITMQ_URL='amqp://guest:guest@rabbitmq:5672'                 # ⚠ valores de desarrollo, sin credenciales
kubectl --context $ctx apply -k k8s/desarrollo/k3d-varios-nodos                  # ⚠ Game Logic ×3 y MongoDB de un miembro
kubectl --context $ctx apply -k k8s/pruebas/conectividad                         # ⚠ Pods cliente
```

- **Game Logic con MongoDB compartido:** con las IP de los tres Pods (`kubectl get pods -o wide`),
  `kubectl -n insightfulgames exec -i deploy/api-gateway-component -- python - <ip1> <ip2> <ip3> < k8s/pruebas/game_logic_replicas.py`.
  Aprueba si termina en `RESULTADO: APROBADA`.
- **Caída de un nodo:** `kubectl rollout restart deploy/api-gateway-component` ⚠ para repartir el gateway entre los
  nodos y, con el `gameId` de la prueba anterior,
  `bash k8s/pruebas/caida_nodo_k3d.sh $ctx k3d-agente-0 <gameId> 420 120` ⚠. Mide los fallos de los clientes hasta que
  el nodo sale de los endpoints y la recreación de las réplicas a los 300 s.
- **Para retirarlo:** los comandos al final de `docs/evidencias/fase2-k3d/resultados/40-varios-nodos-abortado.txt`.

Ninguno de los dos scripts se ha ejecutado todavía contra Game Logic.
