# Preparación de la fase 2 (K3s): informe final

Fecha: 2026-12-12. Rama `fix/estabilizacion-pre-k3s`. **A la espera de revisión y aprobación.**

## 1. Conclusión

- **Los 22 servicios tienen manifiestos,** con red cerrada por defecto, bases replicadas y entrada solo por Tailscale.
- **El proyecto todavía no se puede desplegar.** Faltan las IP de Tailscale, la cuenta de Docker Hub, el commit de las imágenes, cuatro
  credenciales de replicación y seis decisiones: [k8s/PENDIENTES.md](../k8s/PENDIENTES.md).
- **Nada se ha probado en Kubernetes.** Hay validación estática, y pruebas en contenedores sueltos de las bases, los respaldos y el borde.
- No se instaló K3s, no se publicaron imágenes, no se tocó código de aplicación ni credenciales, y no se hicieron commits.

## 2. Qué existía y qué se hizo

| | Situación |
|---|---|
| **Documentos usados** | `docs/estabilizacion-pre-k3s.md`, los cuatro de `docs/auditoria/`, las evidencias de la fase 1, y `README.md` y `K3S.md` de `k8s/` |
| **Decisiones ya tomadas** | Réplicas de aplicación, tres fases, RabbitMQ con una instancia, hubs sin escalar; y las del encargo de la fase 2: bases 1 + 2, Docker Hub, Tailscale, NodePort en PC-A, bases vacías |
| **Reutilizado** | Manifiestos de 6 servicios, propuesta de MongoDB de 3 miembros, validador, script de capacidad, `k3s.ps1`, Pods de conectividad, RBAC, scripts de `database/`, configuración del WAF y certificados internos |

**Modificado**

| Archivos | Motivo |
|---|---|
| Gateway web, Game Logic, Botcito, Single Player, Multiplayer | Correcciones M1 a M7 y N9: orígenes permitidos, `/ready`, memoria, sin root, frontend autorizado y reglas de salida |
| `propuestas/mongodb-replicaset/` → `mongo/` | La topología de tres miembros ya está aprobada |
| `transformaciones/` | Las 15 imágenes con el formato de Docker Hub |
| `etapas/` | Reordenadas: las bases van primero |
| `validar_k8s.py` | Cubría 6 servicios y prohibía StatefulSet y NodePort. Ahora cubre los 22 |
| `capacidad.py`, `k3s.ps1`, `README.md`, `K3S.md`, RBAC, Pods de prueba | Adaptados a las etapas y servicios nuevos |
| `docs/auditoria/` | Solo avisos de qué cambió; el análisis original se conserva |

**Creado**

| Archivos | Motivo |
|---|---|
| `waf`, `reverse-proxy`, `frontend`, `api-gateway-mobile`, `auth`, `profile-stats`, `tutor`, `timeout-worker`, `analysis-worker`, `rabbitmq`, `mongo-analysis`, `mysql`, `postgres-profile` | Servicios sin manifiesto |
| `respaldos/` | CronJob de las cuatro bases, desactivados |
| `nodos/` | Plantillas de K3s para PC-A, PC-B y PC-C |
| `crear_secrets.py`, `render.py` | Crear los Secrets desde el `.env` sin escribir valores; validar sin `kubectl` |
| `PENDIENTES`, `ACCESO`, `VARIABLES`, `IMAGENES`, `DATOS` y `RESPALDOS` (`.md`) | Procedimientos que no existían |

## 3. Entregables

| # | Entregable | Dónde |
|---|---|---|
| 1 | Trabajo previo reutilizado | Sección 2 |
| 2, 3 | Inventario de los 22 servicios y árbol de directorios | [README](../k8s/README.md) |
| 4, 5 | Manifiestos actualizados y nuevos | `k8s/` |
| 6 | Variables, ConfigMaps y Secrets | [VARIABLES](../k8s/VARIABLES.md) |
| 7 | Docker Hub | [IMAGENES](../k8s/IMAGENES.md) |
| 8 | RabbitMQ (no falta ninguna decisión) | [DATOS](../k8s/DATOS.md#6-rabbitmq) |
| 9 | Almacenamiento y distribución de las bases | [DATOS](../k8s/DATOS.md) |
| 10, 11 | Tailscale, TLS y acceso | [ACCESO](../k8s/ACCESO.md) |
| 12 | Respaldos | [RESPALDOS](../k8s/RESPALDOS.md) |
| 13, 14, 15 | Incompatibilidades, datos que faltan y decisiones | [PENDIENTES](../k8s/PENDIENTES.md) |
| 16 | Plan de implementación | Sección 5, y [K3S](../k8s/K3S.md) |

## 4. Qué se comprobó

| Comprobación | Resultado |
|---|---|
| Validación estática | 664 de 664. Detecta los 52 errores provocados |
| MySQL y PostgreSQL: replicación, promoción y reincorporación del antiguo principal | Correcto |
| MongoDB: formación del grupo y escritura sin el primario inicial | Correcto |
| Respaldo y restauración de los tres motores | Correcto, con bases mínimas |
| WAF y proxies con la configuración de K3s | Correcto por HTTP. **No se probaron WebSocket** |

**Limitaciones**
- **Los manifiestos no han pasado por `kubectl`,** que no está instalado en este equipo. Se validaron con un renderizador propio en Python: hay que
  repetirlo con `kubectl` antes de desplegar.
- **`k3s.ps1` se modificó sin poder ejecutarlo.**
- Sin comprobar hasta tener clúster: volúmenes, NetworkPolicy, NodePort, IP real del cliente y caída de nodos.

Las pruebas encontraron un fallo de diseño, ya corregido: tras promover una réplica de MySQL o PostgreSQL, la instancia 0 no se podía
reincorporar como réplica. Ahora la principal es configurable (`PRINCIPAL`).

## 5. Plan de implementación

Cada paso requiere el anterior. Empieza solo con aprobación explícita.

1. **Decidir** A1 a A6 y completar los marcadores.
2. **Imágenes:** fijar el commit, construir y publicar.
3. **Nodos:** Tailscale, cortafuegos y K3s; PC-A primero.
4. **Validar** con `kubectl`: `validar_k8s.py --desplegable` y `--dry-run=server`.
5. **Etapa 0** y Secrets.
6. **Etapa 1:** datos. Después, activar los respaldos y ensayar una restauración.
7. **Etapas 2 a 4:** dominio, hubs y workers, gateways y frontend.
8. **Etapa 5:** borde. Comprobar que no se entra desde fuera de Tailscale.
9. **Fase 3:** resiliencia y recuperación, con su propia aprobación.
