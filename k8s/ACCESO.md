# Acceso, Tailscale y TLS

PC-A recibe la entrada web por HTTPS en `30443` y la entrada móvil en `30444`. El puerto `30080` redirige al sitio web seguro. Use el nombre MagicDNS de PC-A que figure en el certificado. Los servicios de aplicación son internos. [Puertos del WAF](waf/services.yaml)

## Cortafuegos

Limite VXLAN (`8472/udp`), kubelet (`10250/tcp`) y la API de K3s (`6443/tcp`) a los equipos autorizados de la tailnet. Autorice los puertos web y móvil a los clientes de la tailnet. Con UFW, use las reglas del [instalador](herramientas/instalar_nodo.sh). Con firewalld, ejecute este bloque desde la consola de PC-A para una zona nueva. `IG_PEER_IP` es la IP de Tailscale de PC-B obtenida en la [guía](../docs/deployment.md#1-dependencias-y-comprobaciones-de-los-equipos).

```bash
sudo firewall-cmd --permanent --new-zone=ig-k3s
sudo firewall-cmd --permanent --zone=ig-k3s --change-interface=tailscale0
for pair in udp:8472 tcp:10250 tcp:6443; do
  sudo firewall-cmd --permanent --zone=ig-k3s \
    --add-rich-rule="rule family=ipv4 source address=$IG_PEER_IP/32 port port=${pair#*:} protocol=${pair%:*} accept"
done
for port in 30080 30443 30444; do
  sudo firewall-cmd --permanent --zone=ig-k3s \
    --add-rich-rule="rule family=ipv4 source address=100.64.0.0/10 port port=$port protocol=tcp accept"
done
for cidr in 10.42.0.0/16 10.43.0.0/16; do
  sudo firewall-cmd --permanent --zone=trusted --add-source="$cidr"
done
sudo firewall-cmd --reload
sudo firewall-cmd --zone=ig-k3s --list-all
```

Repita las reglas por origen para cada agente adicional. Si usa SSH o la API desde otro equipo, preserve el acceso de su IP antes de recargar. Mantenga las ACL de Tailscale para controlar qué clientes pueden llegar a la entrada.

## Certificados y orígenes

El certificado de entrada está en `waf-tls`. El WAF confía en `ca-interna` y verifica el certificado de su proxy. La clave de la CA queda en el equipo operador. En `insightfulgames-acceso`, `WS_ALLOWED_ORIGINS` y `CORS_ORIGINS` deben coincidir con la URL web completa, incluido el puerto. [Configuración del borde](../docs/deployment.md#etapa-5-infraestructura-de-entrada-segura)

## Renovación

Desde PC-A, con el nombre MagicDNS de la guía:

```bash
sudo bash k8s/herramientas/certificado_tailscale.sh --nombre "$IG_A_DNS"
kubectl -n insightfulgames rollout status deploy/waf-web
kubectl -n insightfulgames rollout status deploy/waf-mobile
curl -fsS --max-time 15 "$IG_ORIGIN/api/health"
```

La renovación reinicia cada WAF si cambia el certificado. Para administrar K3s, use el [kubeconfig privado](../docs/deployment.md#acceso-de-administración-y-almacenamiento) y restrinja el acceso al puerto `6443`.
