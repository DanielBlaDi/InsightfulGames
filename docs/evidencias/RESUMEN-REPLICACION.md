# Patrón de replicación: qué está demostrado y qué falta

Resumen de las evidencias del 2026-12-12 para la entrega. Cada fila remite a su registro. "Pendiente" significa que la
prueba no se ha ejecutado; no se da por aprobada.

## 1. Diseño

| Componente | Réplicas | Por qué |
|---|---|---|
| Gateway web, Game Logic, Botcito, Botcito de análisis | 3 | Sin estado propio: el estado está en MongoDB o en la petición |
| Single Player, Multiplayer | 1, con `Recreate` | Guardan conexiones y temporizadores en memoria; con dos instancias se pierden avisos (sección 2) |
| MongoDB y MongoDB Analysis | Replica Set de 3 miembros | Conmutación automática con mayoría de 2 |
| MySQL y PostgreSQL | 1 principal + 2 réplicas | Copias al día; la promoción es manual |

Manifiestos: [`k8s/`](../../k8s/README.md). Decisiones: [`docs/auditoria/decisiones-tecnicas.md`](../auditoria/decisiones-tecnicas.md).

## 2. Docker Compose (fase 1, rama `fix/estabilizacion-pre-k3s`)

Detalle en [`docs/estabilizacion-pre-k3s.md`](../estabilizacion-pre-k3s.md) y [`fase1-compose/`](fase1-compose/README.md).
La VM se congelaba con frecuencia, así que los tiempos no son fiables.

| Prueba | Resultado |
|---|---|
| Dos instancias de Game Logic: concurrencia | 4 de 4. Escrituras simultáneas: 30 partidas × 8 jugadas, un ganador en cada una |
| Dos instancias del gateway web | 16 de 16 jugadas entre gateways |
| Dos instancias de Tutor, Botcito, Analysis Worker y Timeout Worker | Sin duplicados |
| Dos instancias de Single Player y Multiplayer | **Fallan**: por eso se mantienen con una |
| Caída de MongoDB | 7 de 7; se conservan las jugadas |
| Muerte de Game Logic, Single Player o Multiplayer | **No ejecutada** |
| Tres instancias de cualquier servicio | **No ejecutada** |

## 3. Kubernetes en K3d local de un nodo (fase 2)

Detalle en [`fase2-k3d/`](fase2-k3d/README.md). Un solo nodo de 2 CPU: no hay reparto entre nodos.

| Prueba | Resultado | Registro |
|---|---|---|
| Gateway web con 3 réplicas: Ready, endpoints y NetworkPolicy | Aprobada | `10`, `29`, `30` |
| Botcito y Botcito de análisis con 3 réplicas cada uno | Aprobada | `15`, `29` |
| P1 gateway web: borrar un Pod con tráfico por el Service | Aprobada en 5 rondas: 0 fallos en 1.260 peticiones; reemplazo Ready en 17,6-27 s | `17`-`21`, `32` |
| P1 Botcito de juego, con jugadas reales | Aprobada en 3 rondas: 1 jugada con 504 de 158, por timeout del motor con la CPU saturada; `/health` sin fallos | `23`, `24`, `33` |
| Configuración completa (22 servicios): `kubectl kustomize` y `--dry-run=server` de las seis etapas | Aceptadas por el API server, sin avisos | `26`, `27` |
| Validación estática con controles negativos | 688/688 y 55/55 | `35` |

Las rondas de los registros `17` a `24` se hicieron con la configuración anterior a la reorganización en 22 servicios;
las de `32` y `33`, con la integrada.

## 4. Pendiente

| Prueba | Qué falta | Dónde está preparada |
|---|---|---|
| Game Logic con 3 réplicas sobre el mismo MongoDB | Un entorno con memoria suficiente; el portátil de 6 GB no pudo (fase 2, sección 9) | `k8s/pruebas/game_logic_replicas.py`; [PRUEBAS-3-NODOS](../../k8s/PRUEBAS-3-NODOS.md), prueba 2 |
| Caída de un nodo | Varios nodos | `k8s/pruebas/caida_nodo_k3d.sh`; PRUEBAS-3-NODOS, prueba 5 |
| Recuperación de Single Player y Multiplayer, reconexión y jugadas confirmadas | Las etapas 1 a 4 desplegadas | PRUEBAS-3-NODOS, pruebas 6 y 7 |
| Game Logic sin MongoDB en Kubernetes | MongoDB en el clúster | PRUEBAS-3-NODOS, prueba 8 |
| Conmutación del Replica Set de MongoDB y promoción de MySQL y PostgreSQL | El clúster de tres nodos | `k8s/DATOS.md` (comprobado en contenedores, no en Kubernetes) |

Hasta ejecutar estas pruebas no se puede afirmar que el sistema tolere la caída de un nodo.
