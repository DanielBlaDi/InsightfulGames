# Balanceo del gateway web

El ensayo compara una y tres réplicas mediante el acceso HTTPS de Tailscale. Envía solicitudes autenticadas a través del WAF y del proxy. Cada tratamiento sigue el orden **1 → 3 → 3 → 1**.

| Tratamiento | Carga ofrecida | Duración |
|---|---:|---:|
| HTTP con reutilización | 10 y 30 solicitudes/s | 90 s por ensayo |
| HTTP con conexiones nuevas | 10 solicitudes/s | 90 s |
| WSS opcional | 1 conexión/s | 45 s |

## Ejecutar

Necesita k6, acceso autorizado a las métricas, los logs de Pods y el escalado, y una cuenta de prueba. Use el contexto y el origen del despliegue. La primera orden muestra el plan y no ejecuta la prueba.

```bash
python3 -B performance/load-balancer/run.py --http-only
context=$(kubectl config current-context)
origin=$(kubectl --context "$context" -n insightfulgames get configmap insightfulgames-acceso \
  -o jsonpath='{.data.WS_ALLOWED_ORIGINS}')
read -r -p 'Destino SSH de PC-A (o local si el generador está allí): ' probe_host
private_dir=$(mktemp -d)

python3 -B performance/load-balancer/session.py \
  --origin "$origin" --output "$private_dir/session.json"
python3 -B performance/load-balancer/run.py --execute --http-only \
  --context "$context" --origin "$origin" --probe-host "$probe_host" \
  --session "$private_dir/session.json"
```

Para incluir WSS, genere la sesión con `--game-id <UUID>` de una partida local activa sin reloj y ejecute sin `--http-only`. Conserve la sesión fuera del repositorio y retírela al terminar.

El ejecutor restaura tres réplicas. Si se interrumpió el acceso a la API, compruebe que el ensayo haya terminado y restaure el Deployment:

```bash
kubectl --context "$context" -n insightfulgames scale deploy/api-gateway-component --replicas=3
kubectl --context "$context" -n insightfulgames rollout status deploy/api-gateway-component --timeout=3m
```

## Revisar los resultados

Los archivos quedan en `evidence/load-balancer/runs/`, fuera de Git. Use `comparison.json` para los pares y `summary.json` para los datos de cada ensayo. Presente las tasas ofrecidas y completadas, latencias p50/p95/p99, errores, iteraciones omitidas y CPU/memoria. El reparto por Pod se obtiene de las solicitudes marcadas en el gateway. En WSS, distinga nuevas conexiones de la afinidad de una conexión abierta.

Compare por separado los pares sin cambios de Pods ni errores en la recogida de datos. El ejecutor marca una ventana de red inestable si la pérdida supera 2 % o el RTT máximo alcanza 6 s. Registre la colocación de cada réplica y considere el enlace al interpretar los cambios. [Resultados de referencia](../../docs/p4-readiness.md#ejecución-del-balanceo-http)
