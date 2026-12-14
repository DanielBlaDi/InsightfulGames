# Seguridad

El acceso pasa por un WAF y un proxy inverso por canal. El navegador usa HTTPS y WSS en el puerto web. Android usa HTTPS en su entrada. Los NodePorts se restringen a Tailscale.

- El WAF termina TLS y aplica OWASP CRS. Para reenviar tráfico al proxy, verifica su certificado con la CA interna.
- El proxy elimina el `X-User-Id` aportado por el cliente. El gateway identifica al usuario con el JWT.
- Las [NetworkPolicies](../k8s/comun/networkpolicy.yaml) deniegan el tráfico entre Pods por defecto. La configuración habilita DNS y permite los accesos que necesita cada componente.
- El proxy limita registro e inicio de sesión a 10 solicitudes/s por IP, con ráfaga de 20. Los gateways consultan una cuota autenticada compartida antes de crear partidas, importar PGN o solicitar análisis.

Restrinja el acceso a los kubeconfigs, archivos `.env` y claves privadas. Para comprobar el despliegue, pruebe TLS y WSS por el borde, y verifique que un Pod sin permisos no alcance los servicios internos. [Acceso y certificados](../k8s/ACCESO.md) · [Pruebas](testing-performance.md)

## Cuota autenticada

El Prototipo 3 exige cinco solicitudes por usuario y operación en una ventana móvil de 60 s. La sexta devuelve `429 RATE_LIMIT_EXCEEDED` con `Retry-After` antes de alcanzar Game Logic o Tutor. `POST /games` comparte el cupo entre web y móvil. `POST /tutor/analyses` tiene un cupo propio. La importación PGN usa un tercero. La descarga, las jugadas y las lecturas conservan sus contratos.

La rama `origin/security-p4` recupera el contrato y propone pruebas de regresión de WAF. Su contador vive en un proceso, de modo que cada réplica dispondría de cinco permisos y un reinicio perdería el registro. La integración conserva la ventana móvil y usa una transacción de MySQL sobre una fila indexada por usuario y operación. El reloj de MySQL y el bloqueo de fila coordinan admisiones simultáneas, incluso durante un rollout. Auth vuelve a verificar el JWT HS256 recibido por su enlace interno existente. La operación se decide en el gateway y Auth toma la identidad del `sub`. Si falla la consulta de cuota, el gateway devuelve `503 SERVICES_UNAVAILABLE` y evita la operación. La consulta tiene un plazo de 3 s y un circuito propio. [Bloqueo de filas InnoDB](https://dev.mysql.com/doc/refman/8.4/en/innodb-locking-reads.html)

Se reutilizan Auth, el primario MySQL, sus credenciales y sus NetworkPolicies. Un contador local evita la consulta adicional pero multiplica el cupo. Un almacén nuevo, como Redis, requeriría servicio, persistencia, accesos y una política ante fallos propios. El diseño añade una escritura por admisión en el primario existente. La cuota queda indisponible si falla ese primario o Auth. La tabla retiene hasta cinco marcas por clave y elimina registros expirados por lotes. El token se verifica en ambos extremos del enlace HTTP interno de Auth, protegido por la segmentación existente.

| Control | Alcance | Resultado esperado |
|---|---|---|
| Cuota autenticada | Usuario y operación, entre réplicas y canales | `429 RATE_LIMIT_EXCEEDED` y `Retry-After` |
| Throttling | Capacidad local de cada réplica de Game Logic | `429 TOO_MANY_REQUESTS` |
| Circuit Breaker | Fallos por proceso de gateway y destino lógico | `503 SERVICES_UNAVAILABLE` hasta la recuperación |

Un reintento de PGN cuenta como solicitud de seguridad antes de consultar la clave idempotente. Con cupo disponible, una repetición válida conserva el mismo identificador. Las reglas de CRS y los certificados del borde se mantienen en los manifiestos originales.

## Regresión del Prototipo 3

| Escenario original | Criterio y comprobación en K3s |
|---|---|
| Proxy S1 web y móvil | Inspeccionar la configuración efectiva de 10/s más ráfaga de 20, preservación de IP de cliente y respuesta 429 del proxy. Hacer un login legítimo en cada entrada. La proporción original a alta tasa y el aislamiento por IP requieren evidencia de ejecución. |
| Proxy S2 web y móvil | Confirmar los únicos NodePorts, la regla de bloqueo interno y el rechazo de una ruta interna canónica por cada entrada. El objetivo original es cero accesos internos y cero reenvíos al gateway. |
| Proxy S3 web y móvil | Verificar en la configuración efectiva que se descarta `X-User-Id` y en las pruebas locales que el JWT prevalece. En el laboratorio comprobar aislamiento entre dos cuentas y rechazo sin sesión. El criterio original es cero datos ajenos. |
| Segmentación T1 | Comparar la matriz de comunicaciones del validador con las NetworkPolicies activas. Usar los Pods de conectividad para comprobar un origen permitido y otro denegado. El criterio es cero accesos fuera de la matriz. |
| Segmentación T2 | Verificar servicios privados, salida denegada y DNS por CoreDNS. En K3s resolver un nombre externo y poder conectarse a su destino son condiciones distintas. Las subredes y el alcance DNS de Compose no se trasladan literalmente. |
| Cuota S1/S2/S3 | Cinco admisiones y sexta rechazada con espera positiva, cuota independiente para otra cuenta y cada operación, renovación a los 60 s. Verificar ambos canales y los tres Pods web. |
| WAF1 y WAF2 | Confirmar CRS activo, auditoría y solicitudes legítimas admitidas. Contrastar la evidencia previa de bloqueo y de ausencia de reenvío. Esta guía verifica la configuración y los controles benignos. La tasa de bloqueo para solicitudes hostiles no se ha medido en K3s. |
| Canal seguro SC1 | Negociar TLS 1.2 y 1.3 en ambas entradas, verificar las versiones antiguas con un cliente que pueda ofrecerlas, completar HTTPS y WSS y comprobar `Secure`, `HttpOnly` y `SameSite=Lax` en la sesión web. |
| Canal seguro SC2 | Confirmar CA interna y SNI en ambos WAF. Validar el certificado público con CA y nombre correctos y probar localmente que un nombre incorrecto o una CA ajena se rechazan. El HTTP 502 de la cadena completa queda pendiente de evidencia. |
| Canal seguro SC3 | El HTTP web redirige a HTTPS y el móvil solo publica HTTPS. Verificar una consulta HTTP sin sesión y autenticación legítima por TLS. |

Use un laboratorio aislado con los cinco componentes de la revisión. Prepare dos cuentas distintas y deje pasar 65 s desde sus creaciones o análisis previos. La prueba funcional crea partidas privadas en la base de laboratorio. El reenvío opcional a cada Pod escucha solo en loopback y comprueba la cuota compartida con las entradas que pasan por el WAF.

```bash
lab() { kubectl --context "$IG_LAB" -n insightfulgames "$@"; }
lab get nodes
lab label namespace insightfulgames testing.insightfulgames/security=true --overwrite
umask 077
IG_SEC=$(mktemp -d)
python3 -B performance/load-balancer/session.py --origin "$IG_ORIGIN" --output "$IG_SEC/a.json"
python3 -B performance/load-balancer/session.py --origin "$IG_ORIGIN" --output "$IG_SEC/b.json"

# Opcional para probar individualmente los tres Pods web desde la sesión de administración.
mapfile -t IG_PODS < <(lab get pods -l app.kubernetes.io/name=api-gateway-component -o name)
test "${#IG_PODS[@]}" -eq 3
IG_FORWARD=()
for i in 0 1 2; do
  lab port-forward --address 127.0.0.1 "${IG_PODS[i]}" "$((18081+i)):8080" > "$IG_SEC/pod-$i.log" 2>&1 &
  IG_FORWARD+=("$!")
done
trap 'kill "${IG_FORWARD[@]}" 2>/dev/null || true; lab label namespace insightfulgames testing.insightfulgames/security-;
      rm -f -- "$IG_SEC"/{a.json,b.json,pod-0.log,pod-1.log,pod-2.log,ca.crt,proxy.crt}; rmdir -- "$IG_SEC"' EXIT
sleep 2
python3 -B k8s/pruebas/cuota_seguridad.py --execute --test-context "$IG_LAB" --origin "$IG_ORIGIN" \
  --session "$IG_SEC/a.json" --other-session "$IG_SEC/b.json" \
  --replica-port 18081 --replica-port 18082 --replica-port 18083 \
  --output "out/security/$(date -u +%Y%m%dT%H%M%SZ).json"
```

Use Python con las dependencias de desarrollo del gateway web. Para una primera prueba a través del borde, omita reenvíos y opciones `--replica-port` y elimine los dos archivos privados al terminar. La comprobación de réplicas requiere repetir el ensayo con los tres reenvíos.

```bash
IG_HOST=${IG_ORIGIN#https://}
IG_HOST=${IG_HOST%:*}
lab get svc -o 'custom-columns=NOMBRE:.metadata.name,TIPO:.spec.type,PUERTOS:.spec.ports[*].nodePort'
for channel in web mobile; do
  lab exec "deploy/reverse-proxy-$channel" -- nginx -T 2>&1 | rg 'limit_req|X-User-Id|location.*internal'
  lab exec "deploy/waf-$channel" -- nginx -T 2>&1 | rg 'modsecurity|proxy_ssl_verify|proxy_ssl_server_name|ssl_protocols'
  lab exec "deploy/waf-$channel" -- curl --fail --silent --show-error --output /dev/null \
    --cacert /etc/nginx/upstream-ca/ca.crt "https://reverse-proxy-$channel:8443/health"
done
for port in 30443 30444; do
  curl -sS --tlsv1.2 --tls-max 1.2 -o /dev/null -w '%{http_code}\n' "https://$IG_HOST:$port/healthz"
  curl -sS --tlsv1.3 --tls-max 1.3 -o /dev/null -w '%{http_code}\n' "https://$IG_HOST:$port/healthz"
done
curl -sSI "http://$IG_HOST:30080/estadisticas"
python3 -B k8s/pruebas/ws_origen.py --url "wss://$IG_HOST:30443/api" --permitido "$IG_ORIGIN"
```

Para SC2 extraiga únicamente los certificados públicos al directorio temporal. Repita la última verificación con la CA pública del sistema para comprobar la separación de confianza.

```bash
lab get configmap ca-interna -o jsonpath='{.data.ca\.crt}' > "$IG_SEC/ca.crt"
lab get secret reverse-proxy-web-tls -o jsonpath='{.data.tls\.crt}' | base64 -d > "$IG_SEC/proxy.crt"
openssl verify -CAfile "$IG_SEC/ca.crt" -verify_hostname reverse-proxy-web "$IG_SEC/proxy.crt"
openssl verify -CAfile "$IG_SEC/ca.crt" -verify_hostname otro-proxy.invalid "$IG_SEC/proxy.crt"
# La segunda verificación debe fallar por nombre.
```

Retire los dos certificados públicos después de la comprobación. Observe la cookie en el navegador con una cuenta de laboratorio y registre solo sus atributos. Para T1/T2 siga la [prueba de conectividad](testing-performance.md#clúster-y-segmentación) y compruebe las reglas de salida con la validación estática de Kubernetes.

**Estado.** Las suites locales comprueban JWT, aislamiento de operación y usuario, concurrencia, expiración y fallo cerrado. El bloqueo de fila se probó con MySQL 8.4. La regresión de ejecución en K3s queda pendiente. Las [evidencias anteriores](../backend/reverse-proxy/escenarios/resultados.json) corresponden a Compose.
