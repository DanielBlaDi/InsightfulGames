# Descubrimiento de Game Logic

Los gateways web y móvil deben encontrar réplicas disponibles de Game Logic mientras se escala el servicio o se retira una instancia. El Prototipo 4 pide publicar la segunda réplica **en un máximo de 5 s desde que esté sana**, retirar la instancia detenida o indisponible **en un máximo de 5 s**, mantener acceso por una réplica superviviente y recuperar el acceso cuando haya otra lista. Sin instancias disponibles, los dos gateways deben devolver `503 SERVICES_UNAVAILABLE`.

## Decisión

Ambos gateways usan `http://game-logic-component:8082`. CoreDNS resuelve el nombre a la IP estable del Service `ClusterIP`. El controlador de EndpointSlices registra los Pods seleccionados por sus etiquetas y el plano de datos usa los endpoints listos para las conexiones nuevas. En Game Logic, `/ready` comprueba MongoDB y decide la elegibilidad del Pod. `/health` comprueba que la JVM atiende HTTP y sigue siendo la sonda de liveness. Los clientes conservan el mismo destino durante todo el ciclo. Las NetworkPolicies limitan los orígenes autorizados y el acceso exterior recorre TLS, WAF y los proxies existentes. [Service](../k8s/game-logic/service.yaml) · [Sondas](../k8s/game-logic/deployment.yaml) · [EndpointSlices](https://kubernetes.io/docs/concepts/services-networking/endpoint-slices/) · [Sondas de Kubernetes](https://kubernetes.io/docs/concepts/workloads/pods/probes/)

La rama `origin/service-discovery` (`5f52ddd`) implementa un monitor para Compose. Resuelve las IP de los contenedores, comprueba `/health`, publica una lista interna y los gateways la cachean y seleccionan un destino. Aporta filtrado por salud en Compose. En K3s el nombre resuelve a una IP de Service, por lo que el monitor comprobaría el Service agregado y no enumeraría sus Pods. Adaptarlo a EndpointSlices duplicaría su función, añadiría un salto y haría depender a los gateways de la disponibilidad y caché del monitor. Las pruebas de la rama usan dobles del monitor y del conector. El procedimiento Compose propone medir los cinco segundos, pero no registra tiempos que permitan dar el criterio por cumplido.

Se conserva el descubrimiento del lado del Service. Los sondeos de arranque pasan a cada 2 s con el mismo presupuesto de 180 s. La sonda de disponibilidad usa un periodo y timeout de 2 s y retira el Pod tras un fallo. El presupuesto nominal de detección de un bloqueo pasa de hasta unos 13 s a unos 4 s antes de la propagación. Un timeout aislado puede retirar una réplica y una interrupción de la base compartida puede dejar cero endpoints disponibles. El controlador, el plano de datos y las conexiones HTTP ya abiertas introducen tiempos adicionales que se deben observar en el laboratorio.

## Ensayo reproducible

Use un clúster K3s **aislado** con el [perfil desplegado](deployment.md), la configuración de sondas de esta revisión, tres réplicas listas de Game Logic y los dos puntos de entrada HTTPS disponibles. Reserve una cuenta y una base de pruebas. El ensayo crea una partida local privada y cambia temporalmente el número de réplicas de Game Logic, incluida una fase con cero réplicas. Ejecute la prueba sin actualizaciones ni otros cambios de escala en el Deployment.

```bash
# Validación local, sin conexión a Kubernetes.
python3 -B k8s/pruebas/service_discovery.py
python3 -B -m unittest discover -s k8s/pruebas -p test_service_discovery.py
python3 -B k8s/validar_k8s.py --controles-negativos
```

Desde la raíz del repositorio, seleccione el entorno aislado y su origen MagicDNS.

```bash
read -r -p 'Contexto exclusivo del laboratorio: ' IG_LAB
read -r -p 'Origen HTTPS del laboratorio (https://…:30443): ' IG_ORIGIN
lab() { kubectl --context "$IG_LAB" -n insightfulgames "$@"; }
kubectl --context "$IG_LAB" get nodes -o wide
lab get deployment game-logic-component api-gateway-component api-gateway-mobile
lab get endpointslices -l kubernetes.io/service-name=game-logic-component
lab label namespace insightfulgames testing.insightfulgames/discovery=true --overwrite

umask 077
IG_DISCOVERY_SESSION=$(mktemp -d)
trap 'rm -f -- "$IG_DISCOVERY_SESSION/session.json"; rmdir -- "$IG_DISCOVERY_SESSION"' EXIT
python3 -B performance/load-balancer/session.py --origin "$IG_ORIGIN" \
  --output "$IG_DISCOVERY_SESSION/session.json"
python3 -B k8s/pruebas/service_discovery.py --execute --test-context "$IG_LAB" \
  --origin "$IG_ORIGIN" --session "$IG_DISCOVERY_SESSION/session.json"

lab get deployment game-logic-component
lab get endpointslices -l kubernetes.io/service-name=game-logic-component
lab label namespace insightfulgames testing.insightfulgames/discovery-
```

La secuencia es 3 → 1 → 2 → 1 → 2 → 0 → 3. El ejecutor comprueba CoreDNS desde el gateway web, consulta `/ready` por IP desde ese mismo origen autorizado y toma muestras de los EndpointSlices. En paralelo lee la partida a través de los WAF web y móvil. La retirada usa una reducción controlada de dos a una réplica. El coste de eliminación favorece que se retire la inicial. Se verifica cuál salió y se comprueba desde ambos gateways que la nueva puede atender sola una vez terminado el Pod retirado. Si Kubernetes elige la otra réplica, el criterio de atención por la nueva queda pendiente.

Los resultados quedan en `out/discovery/run-*/resultado.json`. El inicio del alta se acota con el último sondeo negativo y el primero positivo de `/ready`. El inicio de la baja se acota con el envío y la confirmación de la reducción. La actualización de EndpointSlices se acota con la última consulta que aún no muestra el cambio y la primera que sí lo muestra. Si todo el intervalo está por debajo o en 5 s, cumple. Si queda por encima, excede. Si solapa el umbral, el resultado es indeterminado. Compare por separado el tiempo hasta la primera lectura válida cuando solo queda la réplica superviviente. La retirada controlada no permite extrapolar los tiempos a un nodo incomunicado o un proceso bloqueado.

| Escenario | Aceptación |
|---|---|
| Alta | Segunda réplica lista en EndpointSlices en ≤ 5 s desde `/ready`. Ambos gateways completan lecturas de la misma partida durante la incorporación. |
| Retirada | El Pod detenido deja de ser un endpoint elegible en ≤ 5 s. La réplica añadida sirve por ambos gateways cuando queda sola y los clientes conservan su destino. |
| Recuperación | Otro Pod aparece tras superar `/ready`. Queda registrado el tiempo de reincorporación. |
| Cero endpoints | Cada gateway devuelve `503 SERVICES_UNAVAILABLE`. Al restaurar tres endpoints ambos vuelven a leer la partida con el mismo destino. |

El ejecutor intenta restaurar las tres réplicas al terminar o al interrumpirse. Si falla la restauración, ejecute `lab scale deployment/game-logic-component --replicas=3` y compruebe el rollout con `lab rollout status deployment/game-logic-component --timeout=270s`. Si el Pod inicial siguiera presente después de una interrupción, verifique su anotación `controller.kubernetes.io/pod-deletion-cost`. La partida de prueba se conserva en la base del laboratorio.

## Estado de validación

Las pruebas automatizadas cubren ambos contratos `503`, la ausencia de reintentos en el gateway, la clasificación de EndpointSlices, los límites de medida y la restauración simulada. Las comprobaciones estáticas verifican el selector, el destino DNS, la elegibilidad y las sondas. Las mediciones de alta, baja y convergencia del punto de entrada quedan pendientes de ejecutar en el laboratorio.
