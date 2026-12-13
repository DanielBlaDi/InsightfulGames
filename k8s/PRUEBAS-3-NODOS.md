# Pruebas en tres nodos

Prepare el [perfil de tres nodos](DESPLIEGUE-3-PCS.md), compruebe que los nodos estén `Ready` y confirme el contexto. Las pruebas de recuperación requieren un entorno de ensayo y permiso para interrumpir componentes. Use [las pruebas de conectividad](../docs/testing-performance.md#clúster-y-segmentación) antes de introducir fallos.

| Prueba | Compruebe |
|---|---|
| Colocación | Tres réplicas listas del gateway repartidas entre los nodos. Use `kubectl -n insightfulgames get pods -o wide`. |
| Reparto | Compare el tráfico por Pod con el [protocolo de balanceo](../performance/load-balancer/README.md). Registre qué tráfico generó el cliente y qué tráfico llegó a las réplicas. |
| Pérdida de una réplica | Ejecute la [sustitución controlada](../docs/testing-performance.md#sustitución-de-una-réplica). Anote el mínimo de endpoints, el tiempo de recuperación y los errores del cliente. |
| Pérdida de un nodo | Interrumpa un agente en el entorno de ensayo y observe nodos, Pods, endpoints y volúmenes. Recupere el agente antes de probar otro fallo. |
| Sesiones de juego | Durante una partida, interrumpa el hub correspondiente. Compruebe la reconexión y que el jugador vuelva al último estado persistido. |

Conserve los resultados con el perfil, las imágenes y la fecha. Las [mediciones de dos nodos](../docs/p4-readiness.md) sirven como referencia para planificar estas pruebas.
