# Acceso, Tailscale y TLS

**Nada de esto se ha ejecutado.** Los comandos con ⚠ cambian un equipo o el clúster.

```
navegador ─► https://IP_TAILSCALE_PC_A:30443 ─► waf-web ─TLS interno─► reverse-proxy-web ─► frontend / gateway web
app móvil ─► https://IP_TAILSCALE_PC_A:30444 ─► waf-mobile ─TLS interno─► reverse-proxy-mobile ─► gateway móvil
             http://IP_TAILSCALE_PC_A:30080  ─► waf-web: solo redirige a HTTPS
```

Son los tres únicos NodePort. Los demás Services son `ClusterIP`.

## 1. Nodos

| Equipo | Papel | Plantilla de `/etc/rancher/k3s/config.yaml` |
|---|---|---|
| PC-A | Control plane, worker, entrada y respaldos | `nodos/pc-a.config.yaml` |
| PC-B, PC-C | Workers | `nodos/pc-b.config.yaml`, `nodos/pc-c.config.yaml` |

Orden: Tailscale en los tres equipos, completar las IP en las plantillas, cortafuegos, K3s en PC-A y, al final, en PC-B y PC-C.
⚠ En PC-B y PC-C el token se lee de un archivo con permisos 600 (`K3S_TOKEN_FILE`), copiado desde
`/var/lib/rancher/k3s/server/node-token` de PC-A. No va en las plantillas ni en Git.

**Limitación de un solo control plane:** si cae PC-A no hay API. PC-B y PC-C siguen ejecutando lo que tengan, pero nada se reprograma, los
WAF no responden y no se puede entrar.

## 2. Cerrar los NodePort a todo lo que no sea Tailscale

Un NodePort escucha en todas las interfaces del nodo. Se cierra en cuatro capas:

| Capa | Dónde | Qué hace |
|---|---|---|
| `nodeport-addresses=100.64.0.0/10` | `nodos/*.config.yaml` | Los NodePort solo existen en la IP de Tailscale. **Es la principal** |
| NetworkPolicy del WAF | `waf/networkpolicy.yaml` | Solo admite orígenes de `100.64.0.0/10` |
| ACL de Tailscale | Consola de Tailscale | Qué usuarios llegan a los puertos 30080, 30443 y 30444 de PC-A |
| Cortafuegos del nodo | Abajo | Cierra la API, el kubelet y la red de Pods |

**Una regla de `ufw` para los puertos 30000-32767 no basta:** el tráfico de un NodePort se redirige antes de llegar a las reglas de entrada.

⚠ Cortafuegos en cada nodo, con acceso a la consola del equipo por si se corta SSH:

```bash
sudo ufw default deny incoming
sudo ufw allow in on tailscale0 to any port 22 proto tcp         # SSH por Tailscale
sudo ufw allow in on tailscale0 to any port 8472 proto udp       # red entre Pods (VXLAN de flannel)
sudo ufw allow in on tailscale0 to any port 10250 proto tcp      # kubelet
sudo ufw allow in on tailscale0 to any port 6443 proto tcp       # API: solo en PC-A
sudo ufw allow from 10.42.0.0/16                                 # Pods
sudo ufw allow from 10.43.0.0/16                                 # Services
sudo ufw enable
```

En WSL también interviene el cortafuegos de Windows.

### La IP real del cliente
El límite de intentos de login depende de ella. Hacen falta tres cosas:
1. `externalTrafficPolicy: Local` en los WAF. Ya está.
2. ⚠ En PC-A, `sudo tailscale set --snat-subnet-routes=false`. Por defecto Tailscale enmascara el tráfico que reenvía, y el de un NodePort
   cuenta como reenviado: el WAF vería siempre la misma IP.
3. `real-ip.conf` en los proxies (`reverse-proxy/configmap.yaml`). Ya está, y comprobado en contenedores.

**Prueba en el clúster:** entrar desde dos equipos y ver dos IP distintas en `kubectl logs deploy/waf-web`.

## 3. Certificados

| Objeto | Origen | Estado |
|---|---|---|
| Secret `reverse-proxy-web-tls` | `certs/internal/reverse-proxy-web/` | Sirve sin cambios (vence el 2028-01-13) |
| Secret `reverse-proxy-mobile-tls` | `certs/internal/reverse-proxy-mobile/` | Igual |
| ConfigMap `ca-interna` | `certs/internal/ca/ca.crt` | Sirve. **`ca.key` no va nunca al clúster** |
| Secret `waf-tls` | `certs/edge/` | **No cubre la IP de PC-A** (decisión A1 en [PENDIENTES.md](PENDIENTES.md)) |

⚠ Antes de la etapa 5. El namespace ya existe desde la etapa 0:

```bash
ns='-n insightfulgames'
kubectl $ns create secret tls reverse-proxy-web-tls    --cert=certs/internal/reverse-proxy-web/tls.crt    --key=certs/internal/reverse-proxy-web/tls.key
kubectl $ns create secret tls reverse-proxy-mobile-tls --cert=certs/internal/reverse-proxy-mobile/tls.crt --key=certs/internal/reverse-proxy-mobile/tls.key
kubectl $ns create configmap ca-interna --from-file=ca.crt=certs/internal/ca/ca.crt
kubectl $ns create secret tls waf-tls --cert=certs/edge/tls.crt --key=certs/edge/tls.key
```

Al renovar un certificado hay que reiniciar su Deployment: Nginx lo lee al arrancar.

**Certificado público.** El NodePort no aporta HTTPS: lo termina el WAF, como en Compose. El certificado actual vale para `localhost`,
`127.0.0.1`, `::1` y `10.0.2.2`. Con él se puede desplegar y probar con `curl -k`, pero el navegador avisa y la app no conecta. No se ha
generado otro: requiere aprobación.

**App móvil.** La dirección se fija al compilar: `-PinsightfulDebugBaseUrl=https://<IP de PC-A>:30444/`.

## 4. El origen público

`comun/acceso-configmap.yaml` define `WS_ALLOWED_ORIGINS` una sola vez para el gateway web y los dos hubs. Debe ser **exactamente** lo que
aparece en la barra del navegador, con el puerto. Si se entra por un nombre en lugar de la IP, hay que cambiarlo ahí.

## 5. Segmentación

| Red de Compose | Etiqueta `insightfulgames.io/zone` | Quién |
|---|---|---|
| `public_network` | `public` | WAF y proxies |
| `private_api` | `private-api` | Frontend y gateways |
| `private_back` | `private-back` | El resto |

Las subredes `10.20.x.x` no se copian: en Kubernetes separan las NetworkPolicy, no los rangos de IP. Las etiquetas son informativas. Las
reglas son más estrictas que en Compose: todo denegado, y cada par origen-destino abierto por nombre, en la entrada y en la salida. Ningún
Pod sale a Internet. La matriz completa está en `CONEXIONES`, en `validar_k8s.py`.

**Son obligatorias:** varios servicios internos confían en la cabecera `X-User-Id` sin autenticar a quien llama.

## 6. Acceso administrativo

- `kubectl` por Tailscale, contra `https://<IP de PC-A>:6443`.
- Para el equipo, la cuenta limitada de `propuestas/acceso-equipo/rbac.yaml`, no el `k3s.yaml` de administrador.
- Bases y RabbitMQ sin puerto publicado: `kubectl exec` o `kubectl port-forward`.
