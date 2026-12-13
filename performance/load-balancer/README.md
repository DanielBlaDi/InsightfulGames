# Experimento de balanceo del Web API Gateway

El experimento compara **una y tres réplicas** en el clúster K3s de dos nodos. Cada solicitud entra por el origen HTTPS MagicDNS en `30443`. Recorre el WAF, el proxy inverso y el Service ClusterIP del gateway, con verificación de TLS, autenticación y NetworkPolicies. El ejecutor modifica temporalmente el número de réplicas del gateway.

La ejecución del 13 de diciembre completó los **12 ensayos HTTP** y restauró tres réplicas disponibles con tres endpoints preparados. Consulte el [resumen de ejecución](../../evidence/load-balancer/ejecucion-http.json) y la [evaluación del Prototipo 4](../../docs/p4-readiness.md#ejecución-del-balanceo-http).

## Tratamientos y orden

| Tratamiento | Carga ofrecida predeterminada | Duración | Medida principal |
|---|---:|---:|---|
| HTTP con reutilización | 10 y 30 solicitudes/s | 90 s por tasa | Comportamiento habitual de reutilización de conexiones entre k6 y WAF |
| HTTP con conexiones nuevas | 10 solicitudes/s | 90 s | Las mismas rutas HTTP con reutilización desactivada en k6 |
| WSS | 1 nueva conexión/s | 45 s | Upgrades, latencia hasta el estado inicial y respuestas pong por conexión |

Cada tratamiento usa la secuencia **1, 3, 3, 1** para formar pares en ambos órdenes. Los brazos mantienen sesión, tasa, rutas, duraciones, modo de conexión y plazos. Se usa una tasa constante de llegada con una solicitud o intento de conexión por iteración. Las lecturas autenticadas son 50 % historial, 25 % perfil y 25 % estadísticas. Un historial vacío es válido. Con `--http-only` se omite WSS y se ejecutan los **12 ensayos HTTP**.

El ejecutor espera coincidencia entre réplicas y endpoints preparados, y añade 15 s de estabilización. Cada k6 parte de conexiones vacías. Los plazos son 15 s en HTTP y 25 s en WSS. Se reservan `tasa × plazo + 5` VUs, hasta 455 en la tasa alta predeterminada. Si es posible, use un cliente independiente para generar carga y evite concurrencia con otros ensayos. Registre los inicios omitidos por k6 en `dropped_iterations`. [Tasa constante](https://grafana.com/docs/k6/latest/using-k6/scenarios/executors/constant-arrival-rate/) · [Iteraciones omitidas](https://grafana.com/docs/k6/latest/using-k6/scenarios/concepts/dropped-iterations/)

La reutilización controlada por k6 corresponde al tramo cliente–WAF. Las conexiones de WAF, proxy y gateway se gestionan por separado. El Service selecciona endpoints por conexión TCP. Compare muestras de TCP/TLS con los recuentos observados por Pod. Un WebSocket permanece en la réplica elegida hasta el cierre. En WSS se esperan el estado inicial y dos pongs durante una conexión de solo lectura que se mantiene abierta 12 s. Atribuya repartos a los upgrades y preserve los mensajes de cada conexión como observaciones de afinidad. [Encaminamiento](../../backend/reverse-proxy/nginx/web.conf.template) · [Service](../../k8s/api-gateway-web/service.yaml)

## Red y atribución de tráfico

- El ejecutor verifica el origen de la sonda y mide ICMP entre PC-A y PC-B durante cada ensayo. Si el generador reside en otro equipo, facilite un destino SSH de confianza en PC-A. En el mismo PC-A use `--probe-host local` y registre la competencia por recursos con el plano de control y el borde.
- Conserve ensayos incompletos e inestables. La ventana se clasifica inestable si pierde más del 2 % de paquetes o llega a un RTT máximo de 6.000 ms. Si faltan muestras o la ventana es insuficiente, se clasifica como desconocida. Relacione las observaciones con los tiempos de prueba, endpoints y colocación. Reporte aparte los pares inestables o desconocidos. Si quedan sin pares estables y comparables, la comparación de escalado es inconcluyente.
- Cada solicitud o upgrade lleva un marcador de ensayo e identificador de muestra. El ejecutor lee los logs Uvicorn por Pod y conserva los eventos de acceso correspondientes a la lista de rutas del experimento, que excluye `/health`. Conserve Pods con cero eventos, duplicados y envíos del cliente sin correspondencia. El rechazo antes del gateway, el fallo de conexión o la pérdida de logs pueden dejar registros sin atribuir.
- Registre el nodo que atiende el brazo de una réplica y la colocación de las tres. Cambios de UID, reinicios y endpoints, huecos en métricas del gateway, fallos de k6 o llegadas omitidas impiden una comparación limpia. La ubicación y la calidad del enlace pueden dominar el resultado aunque coincidan las tasas ofrecidas.

## Ejecución programada

Use una cuenta dedicada ya creada, un contexto Kubernetes autorizado para escalar el gateway y consultar métricas y logs, y el certificado de la entrada en condiciones de confianza. K6 y Python 3 se ejecutan en el generador. En PC-A se necesita `ping` de iputils. Sincronice los relojes para facilitar la correlación. El script de sesión autentica a través del WAF y valida las tres rutas. El archivo de sesión se crea con permisos `0600` fuera del repositorio. La primera orden solo muestra el plan.

```bash
python3 -B performance/load-balancer/run.py --http-only

context=$(kubectl config current-context)
origin=$(kubectl --context "$context" -n insightfulgames get configmap insightfulgames-acceso \
  -o jsonpath='{.data.WS_ALLOWED_ORIGINS}')
read -r -p 'Destino SSH de PC-A (o local si esta máquina es PC-A): ' probe_host
private_dir=$(mktemp -d)

python3 -B performance/load-balancer/session.py \
  --origin "$origin" --output "$private_dir/session.json"

python3 -B performance/load-balancer/run.py --execute --http-only \
  --context "$context" --origin "$origin" --probe-host "$probe_host" \
  --session "$private_dir/session.json" \
  --rates 10 30 --fresh-rate 10 --seconds 90
```

La ejecución requiere tres réplicas preparadas al comenzar y comprueba que la sesión cubra la duración de la suite. Si la sesión caduca, genere otra y conserve el nuevo intento aparte. Mantenga el archivo de sesión fuera de las evidencias y evite depuración HTTP o capturas de paquetes que puedan grabar credenciales.

Para ejecutar también WSS, prepare una partida local activa y sin reloj que pertenezca a la cuenta. El UUID se usa únicamente en esta variante.

```bash
read -r -p 'UUID de partida local activa y sin reloj: ' game_id
python3 -B performance/load-balancer/session.py \
  --origin "$origin" --game-id "$game_id" --output "$private_dir/session-wss.json"
python3 -B performance/load-balancer/run.py --execute \
  --context "$context" --origin "$origin" --probe-host "$probe_host" \
  --session "$private_dir/session-wss.json" \
  --rates 10 30 --fresh-rate 10 --ws-rate 1 --seconds 90 --ws-seconds 45
```

El ejecutor procura restaurar tres réplicas al finalizar, ante un fallo ordinario, Ctrl-C, SIGTERM o SIGHUP. Si se interrumpe por la fuerza o pierde la conexión con la API, confirme que el ensayo terminó y verifique la restauración a través del contexto correcto.

```bash
kubectl --context "$context" -n insightfulgames scale deploy/api-gateway-component --replicas=3
kubectl --context "$context" -n insightfulgames rollout status deploy/api-gateway-component --timeout=3m
kubectl --context "$context" -n insightfulgames get endpointslices \
  -l kubernetes.io/service-name=api-gateway-component \
  -o 'custom-columns=PODS:.endpoints[*].targetRef.name,READY:.endpoints[*].conditions.ready'
```

Verifique tres endpoints preparados. Al retirar el archivo de sesión temporal, elimine únicamente la variante generada en el directorio privado.

```bash
rm -f -- "$private_dir/session.json" "$private_dir/session-wss.json"
rmdir -- "$private_dir"
```

## Evidencia y comparación

Cada ejecución crea un directorio privado propio bajo `evidence/load-balancer/runs/`. Los datos sin agregar quedan en disco y se excluyen de Git. Incluyen direcciones de la tailnet, identificadores de Kubernetes y metadatos de operación. El resumen versionable conserva solo el plan, los conteos de ejecución y las huellas de los archivos de referencia.

| Archivo | Contenido |
|---|---|
| `experiment.json`, `trial.json`, `before.json`, `after.json` y `restored.json` | Secuencia, tasas, tiempos, UIDs, reinicios, nodos, imágenes, endpoints y restauración |
| `k6.json.gz`, `k6-summary.json` y `k6-console.log` | Métricas de solicitudes, conexiones y estados, sin cuerpos de respuesta ni archivo de sesión |
| `resources.ndjson` | Muestras de CPU y memoria de nodos y Pods y de endpoints preparados |
| `network-pc-a-to-pc-b.log` | Tiempos de ping, pérdida y RTT máximo |
| `gateway-events.ndjson` | Accesos observados por Pod y muestra, con identificador de partida retirado en WSS |
| `summary.json` y `comparison.json` | Resultados agregados por ensayo y comparación emparejada |

Informe tasas ofrecidas, solicitudes completadas y respuestas satisfactorias por segundo. Informe p50, p95 y p99 del tiempo total HTTP y de `http_req_duration` para distinguir el coste de conexión y TLS. Separe 4xx, 5xx, fallos de transporte de estado 0 e iteraciones omitidas. En WSS informe latencia de apertura y estado inicial, éxitos y pongs. Para recursos, conserve las ventanas originales de la API y deduplique marcas repetidas al resumirlas.

Para sustentar el patrón Load Balancer, busque tráfico atribuible a cada una de las tres réplicas preparadas e indique el denominador de los porcentajes por Pod. Distinga nuevos upgrades y afinidad de sockets ya abiertos. Informe los cambios emparejados en caudal y latencia por tasa, incluidos resultados estables o peores. Interprete los resultados junto con las restricciones compartidas de WAF, proxy, servicios de dominio y enlace entre nodos.
