# Seguridad del despliegue en Kubernetes

El Prototipo 4 conserva los controles de perímetro del Prototipo 3 y traslada la segmentación a NetworkPolicies. K3s deshabilita Traefik y ServiceLB. Solo los Services de WAF son NodePort. La aplicación web entra por `30443`, el cliente móvil por `30444` y `30080` redirige a HTTPS web. `externalTrafficPolicy: Local` conserva la dirección original y descarta tráfico en nodos sin WAF. El alcance de los NodePorts se limita al CIDR Tailscale, con reglas del sistema y ACL de la tailnet para restringir los orígenes. Las APIs internas, las bases y el broker conservan Services internos. [Acceso y certificados](../k8s/ACCESO.md) · [Services del perímetro](../k8s/waf/services.yaml)

## Canales de comunicación

| Tramo | Control y alcance |
|---|---|
| Cliente → WAF | HTTPS y, para el navegador, WSS. Ambos WAF presentan el certificado del hostname MagicDNS desde `waf-tls`. El cliente valida nombre y cadena. La emisión registra públicamente el nombre certificado, mientras que el tráfico permanece sujeto a la red privada. |
| WAF → proxy inverso | TLS verificado contra `ca-interna` y el nombre `reverse-proxy-web` o `reverse-proxy-mobile`. Cada proxy monta su propio Secret. La CA firmante y su clave privada se conservan fuera de Git. |
| Proxy → aplicación | HTTP y WebSocket dentro del clúster. Nginx reenvía las rutas permitidas, elimina `X-User-Id` aportada por el cliente y bloquea rutas internas. El gateway autentica y reconstruye la identidad interna. |
| Comunicación entre Pods | Denegación de entrada y salida por defecto, excepción de DNS y políticas de mínimo alcance por carga. Se complementan con la ausencia de token de cuenta de servicio en las cargas que no necesitan la API. La autorización de tráfico entre Pods es distinta de la autorización de la API K3s. |

La CA interna autentica los proxies ante el WAF. El trayecto hacia los servicios de dominio depende de las políticas de red y de las comprobaciones JWT. [Políticas comunes](../k8s/comun/networkpolicy.yaml) · [Plantilla Nginx web](../backend/reverse-proxy/nginx/web.conf.template)

## WAF, límites y regresión del Prototipo 3

OWASP CRS con ModSecurity inspecciona el tráfico web y móvil. Las entradas tienen listas de métodos por cliente. Nginx rate-limita los intentos sobre registro e inicio de sesión por dirección IP, con `10r/s` y ráfaga de `20` en las plantillas. El gateway aplica autenticación y control de origen en WebSocket. El gateway web inspeccionado carece de una cuota general por identidad autenticada. Esta diferencia deja pendiente el escenario del Prototipo 3 que exigía ese control. [Código del gateway](../backend/api-gateway/main.py) · [Límite por dirección del proxy](../backend/reverse-proxy/nginx/common.conf.template)

| Escenario heredado | Evidencia en Kubernetes y validación restante |
|---|---|
| Proxy inverso | Configuración presente. Repetir pruebas de protección de rutas internas, falsificación de cabeceras y acceso directo a los servicios desde fuera de la tailnet. |
| Segmentación | Se observaron el flujo permitido y dos rechazos desde el cliente sin permiso. Repetir para las rutas de la matriz de políticas y verificar accesos desde la LAN y desde cada nodo. |
| Rate Limiting | Configuración perimetral presente. Confirmar conservación de IP y códigos bajo el umbral y sobre él en el acceso real. La cuota general autenticada sigue pendiente de verificación. |
| Secure Channel y WAF | Entradas TLS configuradas y acceso web operativo según el historial. Repetir SAN, cadenas, versiones TLS, renovación, WSS autorizado, rechazo por origen y casos del CRS en ambas entradas. |

[Validaciones integradas](testing-performance.md) · [Registros de segmentación](../evidence/cluster/network-isolation.txt) · [Canal seguro y pruebas históricas de Compose](archive/secure-channel-tls.md) · [Resultados y límites del Prototipo 4](p4-readiness.md)

Restrinja los kubeconfigs de administración, archivos `.env`, claves, Secrets renderizados y tokens a los operadores autorizados. Consulte los nombres de los Secrets para verificar existencia. Evite volcar su contenido o incluir sesiones de prueba en registros. El rol limitado de `k8s/propuestas/` es una propuesta. [Operación segura](deployment.md) · [Variables](../k8s/VARIABLES.md)
