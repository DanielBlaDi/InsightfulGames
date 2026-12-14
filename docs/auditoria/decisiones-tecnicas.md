# Decisiones técnicas para la migración a K3s

Fecha: 2026-12-12. Las decisiones **acordadas** las fijó el equipo. Las **pendientes** llevan una recomendación, pero no están tomadas.

> **Actualización al preparar la fase 2.** El equipo cambió la topología de las bases a **1 principal + 2 réplicas** y cerró varias
> decisiones; la sección 2 indica el estado de cada una. Lo que sigue abierto está en [k8s/PENDIENTES.md](../../k8s/PENDIENTES.md).

## 1. Decisiones acordadas

### Réplicas de aplicación

| Servicio | Réplicas | Qué lo respalda | Qué falta demostrar |
|---|---|---|---|
| API Gateway web | 3 | Prueba con 2 instancias | Tres réplicas; reconexión al caer un Pod |
| Game Logic | 3 | Concurrencia con 2 instancias sin fallos | Tres réplicas; caída de un Pod con carga |
| Botcito | 3 | Prueba con 2 instancias | Reparto con motores ocupados |
| Botcito Analysis | 3 | Misma imagen que Botcito | Cualquier prueba con varias instancias |
| Single Player | 1 | Con 2 se pierden avisos | Recuperación al recrear el Pod |
| Multiplayer | 1 | Con 2 se cierran partidas válidas | Recuperación al recrear el Pod |
| Demás servicios | 1 | Decisión de alcance | — |

Son objetivos arquitectónicos. Ninguno está demostrado en Kubernetes.

### Bases de datos

| Base | Topología acordada | Conmutación automática |
|---|---|---|
| MongoDB | Primario + 2 secundarios | Sí, con mayoría de 2 |
| MongoDB Analysis | Primario + 2 secundarios | Sí, con mayoría de 2 |
| MySQL | Principal + 2 réplicas | No: promoción manual |
| PostgreSQL | Principal + 2 réplicas | No: promoción manual |

Sustituye a la topología anterior de dos instancias. Manifiestos y procedimientos en [k8s/DATOS.md](../../k8s/DATOS.md).

### Alcance y método

- Tres fases: estabilización en Compose, migración a K3s y resiliencia en K3s. Cada paso requiere aprobación explícita.
- La ejecución de pruebas de la fase 1 está cerrada. Lo que no se ejecutó figura como no ejecutado.
- No se resuelve ahora la escalabilidad de los hubs.

### Decisiones tomadas durante la estabilización

| Decisión | Motivo |
|---|---|
| Escrituras de Game Logic condicionadas a la versión, en vez de `@Version` | Hay que proteger también los campos del outbox, que cambian sin subir la versión |
| Eventos "al menos una vez", con consumidores que toleran repetidos | "Exactamente una vez" exigiría una transacción entre MongoDB y RabbitMQ |
| `/health` indica que el proceso vive; `/ready`, que su base responde | Reiniciar un servicio no arregla su base de datos |
| RabbitMQ no cuenta para `/ready` | Sin él las partidas siguen; los eventos esperan en el outbox |
| Game Logic no arranca si hay `matchId` o `creationKey` duplicados | Decidir qué partida conservar no es tarea del arranque |
| Imágenes externas fijadas por digest | Construcciones repetibles |

## 2. Decisiones pendientes

| Decisión | Estado |
|---|---|
| D-1 Votos de MongoDB | **Resuelta:** tres miembros con voto (opción c) |
| D-2 Uso de las réplicas | **Resuelta:** todo al principal; las lecturas, progresivamente |
| D-3 Multiplayer en un nodo aislado | Abierta, para la fase 3. Los manifiestos usan la opción a) |
| D-4 Entrada | **Resuelta, distinta de la recomendación:** NodePort en PC-A, solo por Tailscale, sin ServiceLB ni Traefik |
| D-5 Certificado público | **Abierta:** A1. Sin DNS público |
| D-6 Almacenamiento | **Abierta:** A2 |
| D-7 Datos existentes | **Resuelta:** bases vacías |
| D-8 Imágenes | **Resuelta:** Docker Hub. Falta la cuenta, y si son públicas o privadas (A5) |
| D-9 Commit base | **Abierta:** A6 |
| D-10 Clúster | **Resuelta:** PC-A (control plane y worker), PC-B y PC-C. El tamaño se comprobará en los equipos |

El texto siguiente es el análisis original.

Las marcadas con ● hacen falta antes de empezar. Las demás, antes de la etapa indicada.

### D-1. Votos del secundario de MongoDB (antes de la etapa de datos)

**Con dos miembros con voto, la disponibilidad es peor que con uno.** La mayoría de 2 es 2: si cae cualquiera de los dos, el otro
deja de ser primario y no se puede escribir.

| Opción | Si cae el secundario | Si cae el primario | Coste |
|---|---|---|---|
| Dos miembros con voto | **Se detienen las escrituras** | Se detienen las escrituras | 2 nodos |
| **a) Secundario sin voto** (`votes: 0, priority: 0`) | Sigue escribiendo | Promoción manual; se puede perder lo no replicado | 2 nodos |
| b) Primario + secundario + árbitro | Sigue, pero `w=majority` se bloquea | Conmutación automática | Un proceso ligero en el tercer nodo |
| c) Tres miembros con datos | Sigue | Conmutación automática sin perder lo confirmado | Más memoria y disco |

**Recomendación: a).** Respeta lo acordado y no empeora la disponibilidad actual. Si se quiere conmutación automática, conviene
c) antes que b); ya hay una propuesta escrita en `k8s/propuestas/mongodb-replicaset/`.

Esa propuesta usa **tres miembros**, así que no coincide con la decisión acordada. Habría que adaptarla o cambiar la decisión.

### D-2. Para qué se usan las réplicas de lectura (antes de implementar la replicación)

Una réplica no recibe lecturas por existir: hay que cambiar el código y aceptar datos con retraso.

| Base | Lecturas que admiten retraso | Utilidad real |
|---|---|---|
| PostgreSQL | Perfil y estadísticas | Media |
| MongoDB | Historial de partidas | Media |
| MongoDB Analysis | Análisis terminados | Baja |
| MySQL | Casi ninguna: el login recién registrado fallaría con 401 | **Copia de seguridad en caliente, no reparto de lecturas** |

**Recomendación:** empezar con las réplicas solo como copia. Separar lecturas después, y primero en Profile.

### D-3. Multiplayer si un nodo queda aislado (antes de la fase 3)

Kubernetes puede crear otro Multiplayer mientras el anterior sigue vivo en el nodo aislado. Las pruebas muestran el efecto: la segunda
instancia cierra partidas sin actividad reciente aunque los dos jugadores estén conectados a la primera.

| Opción | Ventaja | Inconveniente |
|---|---|---|
| **a) `Deployment` con `Recreate` y 30 s de tolerancia** (manifiesto actual) | Vuelve solo tras una caída real | Riesgo si el corte de red es parcial |
| b) `StatefulSet` | Nunca hay dos | Tras una caída real alguien debe intervenir |

**Recomendación: a)** en la migración inicial, y medir el caso en la fase 3. La solución definitiva es que Multiplayer no decida los abandonos.

### D-4. Entrada al clúster (antes de la etapa del borde)

**Recomendación:** Service `LoadBalancer` de K3s (ServiceLB) hacia cada WAF, sin Traefik. El WAF ya termina TLS, y con Traefik delante
habría otro salto que puede ocultar la IP del cliente. Traefik ocupa por defecto los puertos 80 y 443: hay que desactivarlo o usar 8443 y 8444.

### D-5. Dominio y certificado público (antes de la etapa del borde)

El certificado actual solo vale para `localhost`, `127.0.0.1`, `::1` y `10.0.2.2`. La versión *release* de Android solo acepta
autoridades del sistema. **Recomendación:** un nombre de dominio real. Si solo habrá demostración local, una CA propia instalada en los equipos.

### D-6. Almacenamiento (antes de la etapa de datos)

`local-path`, el de K3s por defecto, ata cada volumen a un nodo: si el nodo cae, la base no se mueve.
**Recomendación:** `local-path` con cada copia en un nodo distinto y respaldos programados. Longhorn solo si los nodos tienen recursos de sobra.

### D-7. Datos existentes (antes de la etapa de datos)

¿Se migran los datos o se empieza con las bases vacías? Los actuales son de desarrollo y de pruebas. **Recomendación:** empezar vacías.
Evita la ventana de mantenimiento y la comprobación de duplicados.

### D-8. ● Origen de las imágenes

**Recomendación:** un registro accesible desde los nodos, con el commit como etiqueta. Importarlas a mano en cada nodo funciona para una
demostración, pero un nodo sin la imagen no puede recibir un Pod reprogramado.

### D-9. ● Commit base de la migración

La estabilización está en el commit `372ab21` de `fix/estabilizacion-pre-k3s`, todavía sin publicar en el remoto. Su código es el mismo que
se probó. **Recomendación:** publicarlo, integrarlo tras una revisión y construir las imágenes desde el commit resultante.

También hay que decidir si `Throttling`, `security-p4`, `daniel/fix-P3` y `service-discovery` entran antes. **Recomendación:** congelar
el alcance y dejarlas fuera. `service-discovery` es en gran parte redundante con los Services, y los límites en memoria de las dos
primeras se multiplican por el número de réplicas.

### D-10. ● Clúster de destino

Número de nodos, tamaño, versión de K3s y quién lo administra. **Recomendación:** 3 nodos de 4 CPU y 8 GiB
([cálculo](preparacion-k3s.md#10-recursos-y-capacidad)). La VM de desarrollo no sirve: pasó congelada cerca del 40 % del tiempo medido.
