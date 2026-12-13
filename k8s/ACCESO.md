# Acceso, Tailscale y TLS

Aplique la [guía operativa](../docs/deployment.md#2-cortafuegos-y-configuración-de-los-nodos) para habilitar la red antes de instalar K3s. En el entorno experimental PC-A usa firewalld y PC-B usa UFW. El borde web se alcanza por `https://<MagicDNS-de-PC-A>:30443`. El borde móvil usa `30444` y `30080` redirige a HTTPS web. Use el nombre completo que cubre el certificado. El nombre K3s `pc-a` identifica al nodo y se configura de forma independiente de MagicDNS.

## Límite de acceso

| Capa | Mecanismo |
|---|---|
| Borde de la tailnet | ACL sobre los NodePorts de PC-A. Operadores y pares K3s requieren acceso por separado a la API y a los puertos de nodo. |
| kube-proxy | `nodeport-addresses=100.64.0.0/10` limita la publicación de NodePort a direcciones de Tailscale. |
| NodePort | `externalTrafficPolicy: Local` evita enviar el tráfico inicial a un nodo remoto y conserva la IP de origen en este tramo. Los dos WAF se programan en PC-A mediante la etiqueta `insightfulgames.io/entrada=true`. |
| Políticas de Pods | El WAF admite el rango de Tailscale. Cada proxy admite a su WAF correspondiente. El gateway y las bases conservan Services internos y flujos explícitos de entrada y salida. |
| Proxy inverso | La configuración de IP real utiliza las cabeceras del WAF y el rango de Pods de confianza. El instalador intenta desactivar SNAT de subred en PC-A. Verifique la IP observada con dos clientes autorizados antes de considerar validado el límite de peticiones por origen. |

PC-A concentra la API y el acceso de usuarios. La [evaluación](../docs/p4-readiness.md) indica el alcance de los experimentos de conectividad y recuperación. [Configuraciones de los nodos](nodos/) · [NodePorts](waf/services.yaml) · [Política de WAF](waf/networkpolicy.yaml) · [Proxy Nginx](reverse-proxy/configmap.yaml)

## Certificados y orígenes

| Objeto | Material y verificación |
|---|---|
| Secret `waf-tls` | Certificado y clave del hostname MagicDNS de PC-A, emitidos con `tailscale cert`. Se usa en ambas entradas. Active MagicDNS y HTTPS Certificates en la consola. El nombre aparece en registros públicos de transparencia de certificados. |
| ConfigMap `ca-interna` | Certificado público de la CA interna. La clave firmante permanece en el almacén privado del equipo operador. |
| Secrets `reverse-proxy-web-tls` y `reverse-proxy-mobile-tls` | Certificados internos con SAN `reverse-proxy-web` y `reverse-proxy-mobile`. Cada WAF verifica la cadena y el nombre de su proxy. |
| ConfigMap `insightfulgames-acceso` | `WS_ALLOWED_ORIGINS` y `CORS_ORIGINS` deben coincidir con el origen HTTPS efectivo e incluir su puerto. El gateway web y los hubs leen el origen de este ConfigMap. |

La [etapa 5](../docs/deployment.md#etapa-5-infraestructura-de-entrada-segura) contiene los comandos de emisión y creación manual de `waf-tls` que funcionaron en la instalación. El script de la integración verifica el nombre del certificado con ambos orígenes del ConfigMap desplegado y contempla la primera creación del Secret. En el entorno histórico se corrigió un desajuste de nombre y ocurrió un segundo fallo cuya causa no se pudo confirmar. [Certificados de Tailscale](https://tailscale.com/docs/how-to/set-up-https-certificates) · [Automatización](herramientas/certificado_tailscale.sh)

## Renovación

Programe la renovación cuando pueda reiniciar los Deployments afectados y comprobar ambas entradas HTTPS después. Use una sesión de PC-A con contexto administrativo confirmado y variables `NS`, `IG_A_DNS` e `IG_ORIGIN` de la guía. Para el certificado público, reutilice el bloque privado de emisión de la etapa 5 y sustituya su último comando por el siguiente, dentro del mismo bloque en el que existe `tls_dir`. Así el YAML con la clave se transmite solo por el pipe.

```bash
sudo k3s kubectl -n "$NS" create secret tls waf-tls \
  --cert="$tls_dir/tls.crt" --key="$tls_dir/tls.key" \
  --dry-run=client -o yaml |
  sudo k3s kubectl -n "$NS" apply -f -
```

Después de renovar el Secret, reinicie los dos WAF y compruebe los dos hosts de servicio por su puerto desde el cliente. La entrada reiniciada puede interrumpirse temporalmente porque usa un solo Pod.

```bash
for d in waf-web waf-mobile; do
  kubectl -n "$NS" rollout restart "deployment/$d"
  kubectl -n "$NS" rollout status "deployment/$d" --timeout=3m
done
curl -fsS --max-time 15 "$IG_ORIGIN/api/health"
openssl s_client -connect "$IG_A_DNS:30444" -servername "$IG_A_DNS" \
  -verify_hostname "$IG_A_DNS" -verify_return_error -brief </dev/null
```

El instalador del temporizador mensual es opcional y requiere validar antes la ruta del script, el origen desplegado y el acceso administrativo del servicio. La renovación de certificados internos requiere preparar de forma coordinada la CA y los certificados de proxy, actualizar los objetos afectados, recargar los procesos y verificar confianza y SAN. Una CA nueva requiere un plan de transición de confianza.

## Administración

La API usa TCP `6443` y el certificado de K3s debe cubrir la dirección Tailscale de PC-A. En ese equipo use el [kubeconfig privado por sesión](../docs/deployment.md#acceso-de-administración-y-almacenamiento). Para acceso remoto limite el tráfico y los permisos del usuario. El RBAC de [`propuestas/acceso-equipo/`](propuestas/acceso-equipo/) es una propuesta de acceso limitado. Use `kubectl exec` o un port-forward local autorizado para diagnóstico puntual de bases o RabbitMQ.
