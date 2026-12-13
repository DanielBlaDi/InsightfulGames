# Integración y pruebas en K3s (3 nodos, acceso remoto con kubectl)

Procedimiento incremental para desplegar y probar los manifiestos de `k8s/` en el clúster K3s que prepara el equipo
de infraestructura. Todo se hace desde Windows con PowerShell y `kubectl`; el computador local solo ejecuta
`kubectl` (no necesita Docker ni un clúster propio).

> **Estado.** En el clúster de tres nodos no se ha aplicado nada todavía. En un K3d local de un nodo (sección 12) se
> ejecutaron el dry-run en el servidor de las tres etapas, el gateway y Botcito con 3 réplicas, las NetworkPolicy
> entre esos Pods y la prueba P1 sobre el gateway y Botcito de juego. Evidencias en
> [`docs/evidencias/fase2-k3d/`](../docs/evidencias/fase2-k3d/README.md). Ninguna prueba de caída de nodo se ha
> ejecutado. Los tiempos y
> comportamientos de las secciones 8 y 9 son **lo esperado**, no resultados medidos. Los manifiestos corresponden
> al código de `fix/estabilizacion-pre-k3s` (correcciones M1 a M8 de `docs/auditoria/riesgos-pendientes.md`,
> salvo la etiqueta de imagen, M4). El orden, los comandos y los criterios para el clúster de tres nodos están en
> [PRUEBAS-3-NODOS.md](PRUEBAS-3-NODOS.md).

Índice:
1. Compatibilidad con K3s
2. Etapas de despliegue (Kustomize)
3. Qué se puede validar aislado y qué necesita servicios reales
4. Conexión desde Windows/PowerShell al clúster remoto
5. Despliegue paso a paso
6. Consultas seguras (distribución, logs, readiness, liveness, reinicios)
7. Pruebas de conectividad (NetworkPolicy)
8. Pruebas de recuperación (diseño, sin ejecutar)
9. Tolerancias y riesgo de duplicación con un nodo aislado
10. Capacidad: CPU y memoria con 3 y con 2 nodos
11. Qué se ha validado, qué depende de infraestructura y qué falta ejecutar
12. Validación previa en un K3d local de un nodo

---

## 1. Compatibilidad con K3s

Revisión de todos los manifiestos (`k8s/`, la propuesta de MongoDB y los Pods de prueba). `validar_k8s.py` lo
comprueba automáticamente (bloque "K3s").

| Aspecto | Qué usan los manifiestos | En K3s | Resultado |
|---|---|---|---|
| APIs | `v1`, `apps/v1`, `policy/v1`, `networking.k8s.io/v1`, `rbac.authorization.k8s.io/v1` (propuesta de acceso) | Estables en todas las versiones soportadas | Compatible |
| Exposición | Solo Services ClusterIP; sin Ingress, NodePort ni LoadBalancer | K3s trae Traefik (Ingress) y ServiceLB (LoadBalancer). Como no se usan, no se expone nada | Compatible; no hay que desactivarlos |
| NetworkPolicy | Políticas de entrada por `podSelector` y puerto | K3s las aplica con su controlador integrado (kube-router), salvo que el servidor arranque con `--disable-network-policy` o con otro CNI | Compatible; **verificar con la sección 7** |
| DNS | Nombres cortos de Service en el mismo namespace | CoreDNS incluido | Compatible |
| Sondas | `httpGet` y `exec` | Las hace el kubelet desde el nodo | Compatible (ver nota sobre NetworkPolicy en 7) |
| `seccompProfile: RuntimeDefault`, `emptyDir` en memoria | Estándar | containerd de K3s los soporta | Compatible |
| Reparto por nodo | `topologySpreadConstraints` y `podAntiAffinity` con `kubernetes.io/hostname` | K3s pone esa etiqueta en cada nodo | Compatible |
| Métricas | `kubectl top` (no lo usan los manifiestos) | metrics-server incluido | Compatible |
| Almacenamiento (solo la propuesta de MongoDB) | `volumeClaimTemplates` sin `storageClassName` | La StorageClass por defecto es `local-path`: el volumen queda en el disco de **un** nodo | Compatible, con la consecuencia de la sección 8 (P6) |
| Imágenes | `*-component:dev`, `imagePullPolicy: IfNotPresent` | K3s usa containerd: **no ve las imágenes del Docker local** | Requiere registro o importación (sección 5.1). `dev` se reutiliza: pendiente fijar el commit (M4) |

No se ha encontrado nada exclusivo de otra distribución: no hay Routes de OpenShift, anotaciones de proveedores de
nube, `hostPath`, contenedores privilegiados ni StorageClass de un proveedor.

**Diferencias de K3s que afectan a las pruebas:**
- **Topología del plano de control.** Con **1 servidor + 2 agentes**, si cae el nodo servidor no hay API ni
  scheduler: nada se reprograma hasta que vuelva. Las pruebas de caída de nodo solo tienen sentido sobre un
  **agente**. Con **3 servidores** (etcd integrado) se tolera la caída de uno.
- **Taints en los servidores.** K3s no pone taints en los servidores por defecto. Si infraestructura arranca los
  servidores con `--node-taint CriticalAddonsOnly=true:NoExecute`, solo quedan los agentes para la aplicación, y la
  antiafinidad obligatoria de MongoDB (un miembro por nodo) no se puede cumplir con 3 miembros.
- **Parar el servicio no apaga los contenedores.** `systemctl stop k3s` o `systemctl stop k3s-agent` deja
  corriendo los contenedores (los shims de containerd siguen vivos). El nodo pasa a `NotReady`, pero los procesos
  siguen atendiendo: simula un **nodo aislado**, no una caída. Para simular una caída real: apagar la máquina
  virtual o ejecutar `k3s-killall.sh` en el nodo (sección 8).

---

## 2. Etapas de despliegue (Kustomize)

Cada componente tiene su propio `kustomization.yaml` y se puede aplicar solo, después de `comun/` (el gateway y los
hubs leen de ahí `WS_ALLOWED_ORIGINS`). Las etapas son **acumulativas**:
aplicar una etapa no retira nada de la anterior. `k8s/kustomization.yaml` es idéntico a la etapa 3 (lo comprueba
`validar_k8s.py`).

```
k8s/
├── comun/                      Namespace insightfulgames y ConfigMap del origen público (WS_ALLOWED_ORIGINS)
├── transformaciones/           Component: etiquetas comunes e imágenes (único sitio para cambiar registro y etiqueta)
├── api-gateway-web/            Deployment, Service, ConfigMap, PDB, NetworkPolicy
├── game-logic/                 ídem
├── botcito/                    Botcito juego + análisis
├── single-player/              hub, 1 réplica
├── multiplayer/                hub, 1 réplica
├── etapas/
│   ├── 1-gateway-game-logic/   comun + api-gateway-web + game-logic              (12 objetos)
│   ├── 2-botcito/              etapa 1 + botcito                                 (22 objetos)
│   └── 3-hubs-websocket/       etapa 2 + single-player + multiplayer             (30 objetos)
├── pruebas/conectividad/       3 Pods temporales para probar NetworkPolicy (no están en ninguna etapa)
├── propuestas/
│   ├── mongodb-replicaset/     Replica Set de 3 miembros (sin desplegar)
│   └── acceso-equipo/          RBAC limitado al namespace (lo aplica infraestructura)
└── herramientas/
    ├── k3s.ps1                 funciones PowerShell de SOLO LECTURA
    └── capacidad.py            cálculo de CPU/memoria con 3 y 2 nodos
```


---

## 3. Qué se puede validar aislado y qué necesita servicios reales

Lo que necesita cada componente para llegar a Ready y para funcionar está en [README.md](README.md), sección 3.
Resumen para planificar las etapas:

- **Aislados:** el gateway (su Secret y `comun/`) y Botcito (nada externo).
- **Llegan a Ready sin RabbitMQ:** Multiplayer (comprobado en el código) y Single Player (esperado). Ambos
  necesitan su Secret.
- **No llega a Ready sin un servicio real:** Game Logic, que necesita MongoDB para arrancar (índices) y para su
  readiness (`/ready`). Si MongoDB cae después, sus réplicas salen del Service sin reiniciarse.

**Recursos que se validan sin ningún servicio de la aplicación:** Namespace, ConfigMaps, Services,
PodDisruptionBudgets y NetworkPolicies (`kubectl apply --dry-run=server` y `kubectl diff`), y los Deployments del
gateway y de Botcito.

**Dependencias externas que no existen en `k8s/`:** MongoDB, RabbitMQ, Auth, Profile/Stats, Tutor, timeout-worker,
analysis-worker, gateway móvil, reverse proxies y WAF. Las aporta infraestructura o se migran en otra fase.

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

### 5.1 Requisitos previos (infraestructura)

1. **Imágenes en los 3 nodos.** Hay dos opciones:
   - **Registro accesible desde los nodos** (recomendado). Se cambian `newName`/`newTag` en
     `k8s/transformaciones/kustomization.yaml`. Si el registro es privado: `imagePullSecrets` o
     `/etc/rancher/k3s/registries.yaml`.
   - **Importación en cada nodo**: `docker save <imagen>:<etiqueta> | sudo k3s ctr images import -`, repetido en
     los 3. Con `IfNotPresent`, un nodo sin la imagen deja el Pod en `ErrImagePull` justo cuando más se necesita,
     al reprogramar tras una caída.
   - **Etiqueta (M4):** construir con `IMAGE_TAG=$(git rev-parse --short=12 HEAD)` desde el commit base (D-9) y
     poner ese valor en los `newTag`. Con `dev`, dos nodos pueden tener versiones distintas de la misma imagen.
2. **Namespace.** Lo crea la etapa 1. Con la cuenta limitada (opción A), lo debe crear infraestructura antes
   (`kubectl create namespace insightfulgames`).
3. **MongoDB y RabbitMQ** alcanzables desde los Pods, para Game Logic y los hubs.

### 5.2 Secrets (⚠ crean objetos; los valores se piden sin eco)

```powershell
function Read-IgSecreto([string]$Nombre) {
    $s = Read-Host $Nombre -AsSecureString
    [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($s))
}
$ns = 'insightfulgames'; $ctx = 'insightful-k3s'
kubectl --context $ctx -n $ns create secret generic insightful-jwt --from-literal=JWT_SECRET=$(Read-IgSecreto 'JWT_SECRET')
kubectl --context $ctx -n $ns create secret generic game-logic-secrets `
  --from-literal=MONGO_URL=$(Read-IgSecreto 'MONGO_URL') --from-literal=RABBITMQ_URL=$(Read-IgSecreto 'RABBITMQ_URL')
# Antes de la etapa 3:
kubectl --context $ctx -n $ns create secret generic single-player-secrets --from-literal=RABBITMQ_URL=$(Read-IgSecreto 'RABBITMQ_URL')
kubectl --context $ctx -n $ns create secret generic multiplayer-secrets --from-literal=RABBITMQ_URL=$(Read-IgSecreto 'RABBITMQ_URL')
kubectl --context $ctx -n $ns get secrets          # lista los nombres; no muestra los valores
```
Los valores salen del `.env` del equipo (`MONGO_URL` con el host de MongoDB que indique infraestructura). Nunca se
guardan en `k8s/`.

### 5.3 Etapa 1: gateway y Game Logic

```powershell
Test-IgValidacionServidor -Etapa 1-gateway-game-logic    # dry-run en el servidor + diff; no cambia nada
kubectl --context insightful-k3s apply -k k8s/etapas/1-gateway-game-logic     # ⚠
Wait-IgRollout -Etapa 1-gateway-game-logic
Get-IgDistribucion; Get-IgSondas; Get-IgEndpoints
```
Si MongoDB aún no está, se puede aplicar **solo el gateway** (validable aislado):
`kubectl --context insightful-k3s apply -k k8s/comun` y después `... apply -k k8s/api-gateway-web` ⚠.

**Comprobación funcional del gateway** (sin exponer nada; el túnel se cierra con Ctrl+C):
```powershell
kubectl --context insightful-k3s -n insightfulgames port-forward svc/api-gateway-component 18080:8080   # otra ventana
Invoke-WebRequest -UseBasicParsing http://127.0.0.1:18080/health | Select-Object StatusCode, Content
```

**Readiness de Game Logic** (sin exponer nada):
```powershell
kubectl --context insightful-k3s -n insightfulgames port-forward deploy/game-logic-component 18082:8082   # otra ventana
Invoke-WebRequest -UseBasicParsing http://127.0.0.1:18082/ready | Select-Object StatusCode, Content     # 200 con MongoDB
```

**Cambio del origen público** (cuando infraestructura fije el dominio, D-5): editar
`comun/origen-publico.yaml` y aplicar la etapa vigente ⚠. El ConfigMap no reinicia los Pods, así que después:
```powershell
kubectl --context insightful-k3s -n insightfulgames rollout restart deploy/api-gateway-component deploy/single-player-component deploy/multiplayer-component   # ⚠
```

**Criterios para pasar a la etapa 2:**
- 3/3 Ready en los dos Deployments, idealmente uno por nodo.
- 0 reinicios tras 10 minutos.
- Sin eventos `Unhealthy`.
- Los logs de Game Logic muestran la conexión a MongoDB y `/ready` responde 200.

### 5.4 Etapa 2: Botcito

```powershell
Test-IgValidacionServidor -Etapa 2-botcito
kubectl --context insightful-k3s apply -k k8s/etapas/2-botcito       # ⚠
Wait-IgRollout -Etapa 2-botcito
Get-IgLogs -Componente botcito-component -Lineas 50                   # motores Stockfish arrancados
```
**Criterio para pasar a la etapa 3:** 3/3 Ready en los dos Deployments, y `/health` con 200 (desde el gateway: ver la
sección 7).

### 5.5 Etapa 3: hubs WebSocket

```powershell
Test-IgValidacionServidor -Etapa 3-hubs-websocket
kubectl --context insightful-k3s apply -k k8s/etapas/3-hubs-websocket    # ⚠
Wait-IgRollout -Etapa 3-hubs-websocket
Get-IgLogs -Componente multiplayer-component -Lineas 50                   # conexión a RabbitMQ
Get-IgLogs -Componente single-player-component -Lineas 100
```
**Criterio:** 1/1 Ready en cada hub, y logs sin errores persistentes de RabbitMQ o de Game Logic.

### 5.6 Volver atrás

Cada etapa se retira con `kubectl delete -k k8s/etapas/<n>` ⚠. Hay que tener cuidado: si se retira la etapa 1, se
borra también el Namespace **con todo lo que contenga**, Secrets incluidos. Para retirar un solo componente:
`kubectl delete -k k8s/botcito` ⚠. Ningún script de este repositorio ejecuta estos comandos.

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
- **`OOMKilled`:** el límite de memoria es bajo. Game Logic y Single Player limitan el heap al 60 % y dejan el
  resto para la JVM; si aun así ocurre, hay que medir con `Get-IgRecursos` y subir el límite.
- **Game Logic `Ready=False` sin reinicios:** `/ready` no llega a MongoDB. Es lo esperado con la base caída; la
  liveness usa `/health` y no lo reinicia.
- **`CrashLoopBackOff` en Game Logic:** casi siempre es MongoDB al arrancar (sección 3). Se diagnostica con
  `Get-IgLogs -Anterior`.
- **`CreateContainerConfigError`:** falta un Secret o el ConfigMap `insightfulgames-origen-publico` (`comun/`).

---

## 7. Pruebas de conectividad (NetworkPolicy)

### 7.1 Matriz esperada

Cada servicio acepta, en su puerto, solo a quienes lo llaman en `compose.yaml`:

| Origen \ Destino | gateway 8080 | Game Logic 8082 | Single Player 8083 | Multiplayer 8084 | Botcito 8086 | Botcito análisis 8091 |
|---|---|---|---|---|---|---|
| reverse-proxy-web | ✔ | ✘ | ✘ | ✘ | ✘ | ✘ |
| frontend-component | ✔ | ✘ | ✘ | ✘ | ✘ | ✘ |
| api-gateway-component | — | ✔ | ✔ | ✔ | ✔ | ✘ |
| api-gateway-mobile | ✘ | ✔ | ✔ | ✘ | ✘ | ✘ |
| single-player / multiplayer | ✘ | ✔ | ✘ | ✘ | ✘ | ✘ |
| timeout-worker | ✘ | ✔ | ✘ | ✘ | ✘ | ✘ |
| analysis-worker | ✘ | ✔ | ✘ | ✘ | ✘ | ✔ |
| cualquier otro Pod | ✘ | ✘ | ✘ | ✘ | ✘ | ✘ |

Las políticas solo filtran la **entrada**. La salida (DNS, MongoDB y RabbitMQ externos) no se restringe.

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
`analysis-worker`, que no tienen Service en el clúster. El acceso de `frontend-component` se probará cuando se
migre el frontend. Imitar a un componente con Service lo metería en sus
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
- Se ejecutan **a mano**, una acción cada vez, nunca en bucle. La única excepción es `k8s/pruebas/recuperacion_p1.sh`
  para P1: exige el contexto y borra un solo Pod por ejecución.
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
| Apagado | Con `SERVER_SHUTDOWN=graceful` (Game Logic) y `preStop`, el Pod debería terminar sus peticiones antes de salir: revisar en `Get-IgLogs -Anterior` que no haya peticiones cortadas |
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
- en los logs del Pod nuevo, la línea `reconnect deadlines recovered` con el número de partidas y de plazos
  rearmados (`RecoverDeadlines`, solo con prueba unitaria hasta ahora);
- si un jugador que **no** vuelve pierde por abandono al vencer el plazo nuevo (`RECONNECT_WINDOW_SECONDS`);
- que un jugador que **sí** vuelve no quede marcado como abandonado.

**Éxito:** la partida continúa, o termina por jugada, por reloj o por un abandono real; nunca por un abandono
incorrecto.

### P3b. MongoDB no disponible para Game Logic

| | |
|---|---|
| Precondición | Etapa 1 desplegada; MongoDB lo gestiona infraestructura |
| Acción (infraestructura) ⚠ | Detener MongoDB, o cortar el acceso de los Pods a su puerto |
| Esperado | `/ready` falla en las 3 réplicas: `Ready=False` y fuera de los Endpoints, **sin reinicios** (la liveness usa `/health`). Al volver MongoDB, vuelven a Ready solas |
| Medir | Segundos hasta `Ready=False` y hasta volver a Ready (CSV); reinicios (deben ser 0); respuesta del gateway mientras tanto |
| Éxito | Ningún reinicio de Game Logic y recuperación sin intervención |

### P4. Caída real de un nodo (agente)

| | |
|---|---|
| Precondición | Etapa 3 desplegada; saber qué nodo es agente y qué Pods tiene (`Get-IgDistribucion`); preferir el nodo donde está un hub para medir la continuidad de la partida |
| Acción (infraestructura) ⚠ | Apagar la máquina virtual, o en el nodo `sudo /usr/local/bin/k3s-killall.sh` (para contenedores y red). **No** usar `systemctl stop k3s-agent` (eso es P5) |
| Cronología esperada | (1) Nodo `NotReady` tras el `node-monitor-grace-period` del clúster (40-50 s según la versión). (2) Sus Pods pasan a `Ready=False` y salen de los Endpoints. (3) **Hubs:** desalojo a los 30 s (`tolerationSeconds`) y recreación en otro nodo. (4) **Gateway, Game Logic y Botcito:** las réplicas del nodo caído no se recrean hasta pasados **300 s** (toleración por defecto); mientras, atienden las otras 2. (5) Con la propuesta de MongoDB: el miembro caído queda `Terminating`/`Unknown` (ver P6) |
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

### P6. Caída del nodo de un miembro de MongoDB (solo si se despliega la propuesta)

- **Esperado:** si era el primario, hay elección y el driver de Game Logic sigue al nuevo.
- **El Pod del StatefulSet no se recrea solo:** se queda `Terminating` hasta que vuelva el nodo. Infraestructura
  puede forzarlo con `kubectl taint nodes <nodo> node.kubernetes.io/out-of-service=nodeshutdown:NoExecute` ⚠, solo
  si el nodo está realmente apagado.
- **Con `local-path` (K3s por defecto) el miembro no puede moverse aunque se fuerce:** su volumen está en el disco
  del nodo caído. Con 3 nodos y uno caído no habría otro nodo libre de todos modos, por la antiafinidad.
- **Éxito:** Game Logic sigue escribiendo con 2 de 3 miembros.

### P7. Mantenimiento planificado: drenar un nodo

- **Acción (infraestructura) ⚠:** `kubectl drain <nodo> --ignore-daemonsets --delete-emptydir-data`, y después
  `kubectl uncordon <nodo>`.
- **Esperado:** los PDB dejan salir **una** réplica a la vez de cada componente replicado. Los hubs se mueven con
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
     el viejo puede **abandonar su partida** al vencer el plazo (llama a Game Logic). Es el riesgo más grave. A la
     inversa, `RecoverDeadlines` del proceso nuevo no ve a los jugadores que sigan conectados al viejo y les arma
     un plazo. El abandono lleva la versión de la partida, lo que puede frenar algunos casos; no está medido.
   - **Single Player y Multiplayer:** las colas `*.game-finished` son compartidas. El viejo puede consumir avisos de
     partidas cuyos jugadores ya están en el nuevo. El cliente no recibe el aviso de fin en directo, aunque el estado
     correcto esté en Game Logic.
   - **Componentes replicados (gateway, Game Logic, Botcito):** una réplica de más durante la partición no rompe
     nada nuevo. Game Logic ya admite varias instancias (escrituras condicionadas e índices únicos; README,
     sección 4).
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

MongoDB (propuesta) no sufre este problema: el StatefulSet garantiza un solo Pod por identidad, y un primario
aislado deja de serlo al perder la mayoría.

---

## 10. Capacidad: CPU y memoria con 3 y con 2 nodos

Requests y limits de los manifiestos (`python k8s/herramientas/capacidad.py`). Los requests de memoria cubren la
lectura en reposo de la auditoría; con carga no se han medido:

| Componente | Pods | requests CPU | requests memoria | limits CPU | limits memoria |
|---|---|---|---|---|---|
| api-gateway-component | 3 | 0,30 | 384Mi | 1,50 | 768Mi |
| game-logic-component | 3 | 0,75 | 1.536Mi | 3,00 | 2.304Mi |
| botcito-component | 3 | 0,75 | 768Mi | 6,00 | 1.536Mi |
| botcito-analysis-component | 3 | 0,75 | 768Mi | 6,00 | 1.536Mi |
| single-player-component | 1 | 0,20 | 384Mi | 1,00 | 640Mi |
| multiplayer-component | 1 | 0,10 | 64Mi | 0,50 | 256Mi |
| **Total etapa 1** | 6 | 1,05 | 1.920Mi | 4,50 | 3.072Mi |
| **Total etapa 2** | 12 | 2,55 | 3.456Mi | 16,50 | 6.144Mi |
| **Total etapa 3 (k8s/)** | 14 | **2,85** | **3.904Mi** | 18,00 | 7.040Mi |
| MongoDB (propuesta: mongod + rs-init) | 3 | 0,78 | 1.728Mi | 3,60 | 3.840Mi |
| **Total con MongoDB** | 17 | **3,63** | **5.632Mi** | 21,60 | 10.880Mi |

El scheduler solo mira los **requests**. Se reservan, por estimación, 400m de CPU y 900Mi por nodo para K3s,
CoreDNS, metrics-server, Traefik y local-path (`--reserva` lo cambia).

Resultado del script para nodos iguales (no cambió al subir Botcito a 256Mi; el límite es la CPU):

| Tamaño de cada nodo | Sin MongoDB, 3 nodos | Sin MongoDB, 2 supervivientes | Con MongoDB, 3 nodos | Con MongoDB, 2 supervivientes |
|---|---|---|---|---|
| 2 CPU / 4 GiB | Cabe | Cabe (justo: unos 2,85 de 3,2 CPU utilizables) | Cabe | **No cabe** (faltan unos 0,2 CPU; quedan Pending 2 gateways y Multiplayer) |
| 2 CPU / 8 GiB | Cabe | Cabe | Cabe | **No cabe** (el límite es la CPU) |
| 4 CPU / 4 GiB | Cabe | Cabe | Cabe | Cabe |
| 4 CPU / 8 GiB | Cabe | Cabe | Cabe | Cabe |

Con 2 supervivientes, un miembro de MongoDB queda siempre `Pending`. Es lo esperado: la antiafinidad lo impone.

**Conclusiones:**
- Con nodos de **2 CPU**, la aplicación cabe con un nodo caído **solo sin** el Replica Set. Con él, hay que bajar
  requests (Botcito es el candidato: 1,5 CPU entre los dos roles) o usar nodos de 3-4 CPU.
- La suma de los **limits** de memoria supera la memoria utilizable en nodos de 4 GiB (113 % con MongoDB). Si todos
  los Pods llegaran a su límite a la vez, habría OOM. Hay que calibrar con `Get-IgRecursos` bajo carga.
- Con los nodos reales (lectura):
  ```powershell
  Save-IgNodosJson                                    # escribe %TEMP%\insightful-nodos.json
  python k8s\herramientas\capacidad.py --nodos-json "$env:TEMP\insightful-nodos.json" --con-mongo
  ```

---

## 11. Qué se ha validado, qué depende de infraestructura y qué falta ejecutar

### Validado localmente, sin clúster (resultados reales)

| Comprobación | Resultado |
|---|---|
| `python k8s/validar_k8s.py --controles-negativos`: componentes, sondas (`/ready`), usuarios de las imágenes, memoria, apagado, origen WebSocket, NetworkPolicy, Secrets, Mongo RS, **etapas** (incluido el namespace de cada carpeta aplicada sola) y **compatibilidad K3s** | 255/255; 61/61 controles negativos detectados; 6 pendientes M4 (etiqueta `dev`) |
| `kubectl kustomize` de `k8s/`, de las 3 etapas, de cada componente, de los Pods de prueba y de la propuesta de MongoDB | Todos renderizan (12, 22 y 30 objetos); la etapa 3 es idéntica a `k8s/` |
| `k3s.ps1` en Windows PowerShell 5.1 | 0 errores de sintaxis; carga correcta; 13 verbos peligrosos bloqueados en la prueba |
| `capacidad.py` | Ejecutado con los escenarios de la sección 10 |

### Probado en K3d local de un nodo (2026-12-12, K3s v1.35.5)

| Nivel | Resultado |
|---|---|
| API de Kubernetes: `apply --dry-run=server --validate=strict` de las 3 etapas | Aceptadas (12, 22 y 30 objetos), sin avisos |
| Ejecución: gateway (1 y 3 réplicas), Botcito juego y análisis (3 + 3) | 9 Pods Ready, 0 reinicios, uid 1001 / 10001, endpoints completos, `/health` 200 |
| Origen WebSocket (`k8s/pruebas/ws_origen.py`) | El origen configurado se acepta (4401 sin sesión) y uno ajeno se rechaza (4403) |
| NetworkPolicy entre Pods reales | Lo permitido llega y lo prohibido se rechaza; un Pod siempre puede llamarse a sí mismo |
| P1 sobre el gateway, 4 rondas (`k8s/pruebas/recuperacion_p1.sh`) | Reemplazo Ready en 17,6-23,3 s; 0 fallos en 1.020 peticiones al Service |
| P1 sobre Botcito de juego, 2 rondas, con `/health` y jugadas reales (`POST /best-move`) | Reemplazo Ready en 31-32 s; `/health` sin fallos en 109 peticiones; 1 de 109 jugadas con 504 por timeout del motor en una réplica superviviente, con la CPU del nodo saturada |
| Defecto encontrado | `comun/` sin `namespace:`: corregido y cubierto por el validador |

### Verificable sin clúster (puedes repetirlo tú)

- Validación y render: los comandos de la tabla anterior.
- **Capacidad** con los tamaños de nodo que te indiquen.
- **Coherencia con `compose.yaml`:** nombres de Service, puertos y variables (lo hace `validar_k8s.py`).
- **Que no haya credenciales** en `k8s/` (lo hace `validar_k8s.py`) y que `git status` no muestre `secrets.yaml` ni
  `keyfile`.

### Depende de infraestructura

| Configuración | Por qué importa |
|---|---|
| Topología: 1 servidor + 2 agentes o 3 servidores | Define qué nodo se puede tirar en P4 y si el clúster sobrevive a la caída del servidor |
| Taints en los servidores | Si los hay, solo 2 nodos ejecutan la aplicación |
| NetworkPolicy activa (sin `--disable-network-policy`) | Sin ella no hay segmentación |
| `--tls-san` del API, o un túnel SSH | Para conectarse sin desactivar TLS |
| Cuenta limitada (`propuestas/acceso-equipo/rbac.yaml`) y token | Para no repartir el kubeconfig de administrador |
| Registro de imágenes o importación en los 3 nodos | Sin imagen en el nodo destino, la recuperación falla con `ErrImagePull` |
| `node-monitor-grace-period` del clúster | Junto con los 30 s de los hubs, fija el tiempo hasta que se reprograman |
| MongoDB y RabbitMQ (dónde están, credenciales, alta disponibilidad) | Game Logic no arranca sin MongoDB; RabbitMQ es un punto único de fallo |
| StorageClass (si se despliega el Replica Set) | Con `local-path`, un miembro no puede cambiar de nodo |
| Tamaño real de los nodos | Sección 10 |
| Quién ejecuta las acciones de nodo (P4-P7) | Requieren acceso a las máquinas |

### Falta ejecutar en el clúster (nada de esto se ha hecho)

1. `Test-IgConexion` y `Test-IgValidacionServidor` para las 3 etapas (`--dry-run=server`) en el clúster real. En
   K3d pasó (sección 12), pero la versión de K3s del clúster puede ser otra.
2. Despliegue de las etapas 1, 2 y 3 con sus criterios de paso.
3. `Test-IgConectividad`: confirmar que K3s aplica las NetworkPolicy.
4. Pruebas de recuperación P1 a P7 (y P3b) con su registro CSV. P1 solo está hecha sobre el gateway y Botcito de
   juego, en un nodo.
5. Medición real de recursos (`Get-IgRecursos`) y ajuste de requests y limits.

Hasta completar los puntos 4 y 5 no se puede afirmar que exista tolerancia a fallos.

---

## 12. Validación previa en un K3d local de un nodo

Sirve para adelantar la validación del API server y una primera prueba de recuperación antes de tener el clúster.
**No sustituye a las pruebas de las secciones 7 a 9:** con un nodo no hay reparto entre nodos, ni caída o
aislamiento de un nodo, ni drenado. Está pensado para un equipo con 2 CPU y unos 3,8 GiB para Docker, así que
**no se despliega la etapa 3** (`capacidad.py --nodo 2,3800Mi` deja 7 Pods en `Pending`) ni Game Logic sin MongoDB.

### 12.1 Validar los manifiestos contra el API server (sin desplegar la aplicación)

Desde la raíz del repositorio, en PowerShell:

```powershell
kubectl config get-contexts -o name                 # el de K3d suele ser k3d-<nombre-del-clúster>
$ctx = 'k3d-<nombre-del-clúster>'
. .\k8s\herramientas\k3s.ps1
Set-IgContexto -Contexto $ctx
Test-IgConexion                                     # versión, nodo y permisos

python k8s\validar_k8s.py --controles-negativos     # estático: 255/255 y 61/61

# --dry-run=server rechaza los objetos de un namespace que aún no existe. Este paso crea solo el namespace y el
# ConfigMap del origen público, sin Pods:
kubectl --context $ctx apply -k k8s\comun          # ⚠

Test-IgValidacionServidor -Etapa 1-gateway-game-logic
Test-IgValidacionServidor -Etapa 2-botcito
Test-IgValidacionServidor -Etapa 3-hubs-websocket

Save-IgNodosJson                                    # %TEMP%\insightful-nodos.json (lectura)
python k8s\herramientas\capacidad.py --nodos-json "$env:TEMP\insightful-nodos.json" --etapa 1-gateway-game-logic
```

**Qué confirma:**
- **El dry-run en el servidor:** que el API server de la versión de K3s instalada acepta todos los objetos.
  Revisa esquema, campos desconocidos y valores inválidos, y no crea nada.
- **`kubectl diff`:** muestra lo que crearía cada etapa.

**Qué no confirma:**
- que las imágenes existan;
- que los Pods arranquen;
- que las sondas respondan;
- que las NetworkPolicy se apliquen.

Para retirar lo creado: `kubectl --context $ctx delete -k k8s\comun` ⚠ (borra el namespace y todo lo que contenga).

### 12.2 Primera prueba de recuperación local (gateway y Botcito)

Son los componentes que llegan a Ready sin servicios externos. Con 3 réplicas cada uno (9 Pods) piden 1,9 CPU y
1.990Mi, y caben en un nodo de 2 CPU, aunque justos: en la prueba real usaron 2,2 GiB. Las imágenes se construyen
sin Compose (no hace falta `.env`) y se importan con la etiqueta `dev`, que es la que esperan los manifiestos. Botcito
de análisis usa la misma imagen que Botcito, como en `compose.yaml`:

```powershell
docker build -t api-gateway-component:dev -f backend\api-gateway\Dockerfile backend
docker build -t botcito-component:dev backend\botcito-component
docker tag botcito-component:dev botcito-analysis-component:dev
k3d image import api-gateway-component:dev botcito-component:dev botcito-analysis-component:dev -c <nombre-del-clúster>

# JWT de prueba: aleatorio, nunca se muestra (Git Bash; en PowerShell, Read-IgSecreto de la sección 5.2)
kubectl --context $ctx -n insightfulgames create secret generic insightful-jwt --from-literal=JWT_SECRET="$(openssl rand -base64 48)"   # ⚠
kubectl --context $ctx apply -k k8s\api-gateway-web                 # ⚠ 3 Pods
kubectl --context $ctx apply -k k8s\botcito                         # ⚠ 6 Pods (juego y análisis)
kubectl --context $ctx -n insightfulgames rollout status deploy/api-gateway-component --timeout=180s
kubectl --context $ctx -n insightfulgames rollout status deploy/botcito-component --timeout=240s
kubectl --context $ctx -n insightfulgames rollout status deploy/botcito-analysis-component --timeout=240s
```

**Comprobaciones tras el despliegue** (resultados reales en `docs/evidencias/fase2-k3d/`):
```powershell
kubectl --context $ctx -n insightfulgames exec deploy/api-gateway-component -- id                  # uid=1001
kubectl --context $ctx -n insightfulgames get endpointslices -l kubernetes.io/service-name=api-gateway-component
kubectl --context $ctx -n insightfulgames port-forward svc/api-gateway-component 18080:8080        # otra ventana
python k8s\pruebas\ws_origen.py --url ws://127.0.0.1:18080 --permitido https://localhost:8443       # 4401 y 4403
```

**Prueba P1 local con el script** (Git Bash; exige el contexto explícito y borra un solo Pod):
```bash
kubectl --context k3d-insightful-test -n insightfulgames scale deploy/botcito-analysis-component --replicas=2   # ⚠ temporal
kubectl --context k3d-insightful-test apply -k k8s/pruebas/conectividad                                      # ⚠ 3 Pods de 10m
bash k8s/pruebas/recuperacion_p1.sh k3d-insightful-test gateway <pod-del-gateway> 60 normal                  # ⚠
bash k8s/pruebas/recuperacion_p1.sh k3d-insightful-test botcito <pod-de-botcito> 75 normal                   # ⚠
kubectl --context k3d-insightful-test -n insightfulgames delete pod -l insightfulgames.io/prueba=conectividad # ⚠
kubectl --context k3d-insightful-test apply -k k8s/botcito                                                    # ⚠ vuelve a 3
```
Con las 9 réplicas de gateway y Botcito, el nodo de 2 CPU solo tiene libres los 100m que necesita el reemplazo. Los
Pods cliente no caben sin bajar antes Botcito de análisis.

Uso: `recuperacion_p1.sh <contexto> <gateway|botcito> <pod> [segundos] [normal|forzado]`. Para el gateway, el cliente
es el Pod `prueba-como-reverse-proxy-web` y pide `/health`. Para Botcito, el cliente corre en un Pod del gateway y
pide en cada vuelta `/health` y una jugada real (`POST /best-move`). En los dos casos llama al Service, no a un Pod
concreto. El script comprueba que el Pod pertenece al componente indicado antes de borrarlo. Botcito tarda unos 30 s
en volver a Ready, así que conviene darle 75 s o más.

**Prueba P1 local a mano:**
1. En una ventana, `Watch-IgEstado -Intervalo 2`.
2. En otra, `Get-IgDistribucion` para elegir un Pod del gateway.
3. Borrarlo con `kubectl --context $ctx -n insightfulgames delete pod <pod>` ⚠.
4. Mientras se recrea, `/health` en bucle por `port-forward` a **otra** réplica no debería fallar
   (`port-forward` se ata a un solo Pod, aunque se indique el Service). Esta variante no mide lo que ve un cliente
   del Service; para eso está el script.
5. Repetir con un Pod de Botcito.

Se mide lo mismo que en P1 (sección 8): segundos hasta volver a 3/3 Ready, y errores vistos por el cliente.

**Lo que esta prueba local no puede mostrar:**
- **Game Logic y los hubs:** necesitan MongoDB, RabbitMQ y la imagen Java. Compilarla con 2 CPU es lento.
- **Caída de nodo, partición y drenado (P4, P5, P7):** necesitan varios nodos.
- **Si el K3d aplica las NetworkPolicy:** hay que comprobarlo con la sección 7 cuando estén los Pods de prueba.

Al terminar: `kubectl --context $ctx delete -k k8s\comun` ⚠.
