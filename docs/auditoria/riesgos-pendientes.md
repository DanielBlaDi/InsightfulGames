# Riesgos y pendientes

Fecha: 2026-12-12. Clasificados según cuándo hay que resolverlos. Detalle técnico en [preparacion-k3s.md](preparacion-k3s.md) y
decisiones (D-n) en [decisiones-tecnicas.md](decisiones-tecnicas.md).

> **Actualización al preparar la fase 2.** Hecho en los manifiestos, **sin probar en un clúster**: M1 a M3, M5 a M8, y N1 a N3, N5, N7 a N9.
> - **M4:** la convención está lista; falta el commit (`<PENDIENTE_COMMIT>`).
> - **N4:** la entrada está lista; falta el certificado público (A1).
> - **N6:** los respaldos están escritos y desactivados. Faltan los horarios y la retención (A3, A4), y ensayar la restauración en el clúster.
>
> - **B1:** la rama ya está publicada en el remoto. Falta decidir el commit base (A6). **B3:** Docker Hub.
>
> Las secciones 3 y 4 siguen vigentes, y de la 1, B2 y B4. Lo que falta para desplegar: [k8s/PENDIENTES.md](../../k8s/PENDIENTES.md).

## 1. Bloqueantes para comenzar K3s

**No se conoce ningún defecto de aplicación que impida empezar.** Lo que falta es externo al código:

| # | Pendiente | Por qué bloquea | Quién |
|---|---|---|---|
| B1 | Publicar la estabilización y fijarla como base (D-9) | El commit `372ab21` solo existe en local. Desplegar `main` recuperaría los defectos P1 a P3 | Equipo |
| B2 | Clúster K3s accesible, con tamaño suficiente y NetworkPolicy activa (D-10) | No hay dónde desplegar | Infraestructura |
| B3 | Registro o método de distribución de imágenes (D-8) | K3s no ve las imágenes del Docker local | Infraestructura |
| B4 | Aprobación explícita de la fase 2 | Condición acordada | Equipo |

## 2. Necesarios durante la fase 2

### Correcciones a los manifiestos existentes

| # | Pendiente | Consecuencia si se omite | Antes de desplegar |
|---|---|---|---|
| M1 | `WS_ALLOWED_ORIGINS` en los ConfigMap de Single Player y Multiplayer | Multiplayer acepta cualquier origen; Single Player, solo el propio | Hubs |
| M2 | `readinessProbe` de Game Logic en `/ready` | Recibe tráfico sin MongoDB | Game Logic |
| M3 | Permitir al frontend en la NetworkPolicy del gateway web | Fallan las páginas con datos del servidor | Gateway web |
| M4 | Sustituir `:dev` por la etiqueta del commit | Pods con código distinto según el nodo | Todo |
| M5 | Bajar `MaxRAMPercentage` de 75 a 60 | Riesgo de `OOMKilled` en Game Logic y Single Player | Servicios Java |
| M6 | Subir a 256Mi la memoria solicitada por Botcito | Ya ocupa unos 240 MiB en reposo, más que los 192Mi solicitados | Botcito |
| M7 | `runAsNonRoot` en Game Logic, Single Player y Multiplayer | Se pierde una protección que las imágenes ya permiten | Esos tres |
| M8 | Actualizar `validar_k8s.py`, `README.md` y `K3S.md` de `k8s/` | Documentan problemas ya resueltos; el validador da 191 de 193 | Primer despliegue |

### Desarrollo nuevo

| # | Pendiente |
|---|---|
| N1 | Manifiestos de los 16 servicios que faltan |
| N2 | NetworkPolicy de denegación por defecto, también de **salida** (hoy no hay ninguna de salida) |
| N3 | Nginx: `DNS_RESOLVER`, destinos con nombre completo y `real-ip.conf` para el rango de Pods |
| N4 | Entrada, certificados y origen público (D-4, D-5) |
| N5 | Esquemas de MySQL y PostgreSQL como ConfigMap |
| N6 | Respaldos programados de las cuatro bases y una restauración probada |
| N7 | Secrets por servicio, fuera de Git |
| N8 | Replicación de las bases, en una etapa propia (D-1, D-2) |
| N9 | `SERVER_SHUTDOWN=graceful` en Single Player |

## 3. Validaciones propias de la fase 3

### Pruebas de la fase 1 que no se ejecutaron o quedaron incompletas

Se cerraron por decisión del equipo. No están aprobadas.

| # | Prueba | Estado |
|---|---|---|
| V1 | Caída larga de PostgreSQL | **Interrumpida** |
| V2 | Caída de RabbitMQ | 10 de 11 comprobaciones, con pausas de la VM. La que falló esperaba 90 s y el sistema necesita 5 minutos |
| V3 | Caída de MongoDB Analysis | No ejecutada |
| V4 | Muerte de Multiplayer, Game Logic, Single Player y de los procesos de análisis | No ejecutada |
| V5 | Reinicio completo sin pérdida de datos | No ejecutada de forma controlada |
| V6 | Señales de apagado en los contenedores de Tutor y Analysis Worker (P19) | No ejecutada |
| V7 | Secretos en los logs después de las caídas | No ejecutada; la revisión inicial no encontró contraseñas |

### Solo comprobables en K3s

| # | Validación |
|---|---|
| V8 | Tres réplicas de gateway web, Game Logic y Botcito, y caída de un Pod con partidas en curso |
| V9 | Caída real de un nodo y nodo aislado (D-3) |
| V10 | NetworkPolicy aplicada, en entrada y salida |
| V11 | IP real del cliente hasta el límite de login |
| V12 | WebSocket de larga duración a través de toda la cadena |
| V13 | Promoción manual de una réplica de cada base y restauración de un respaldo |
| V14 | Consumo real con carga, para ajustar recursos |

## 4. Mejoras futuras que no bloquean

| # | Mejora | Motivo |
|---|---|---|
| F1 | Escalar Single Player y Multiplayer | [Opciones](estado-memoria-escalabilidad.md#4-cómo-escalar-los-hubs-en-el-futuro) |
| F2 | Liberar la memoria de partidas terminadas en Multiplayer | Crece sin límite hasta el siguiente reinicio |
| F3 | Consulta paginada de partidas vencidas en Game Logic | Carga todas las activas cada segundo |
| F4 | Herramienta de migraciones (Flyway) | Un cambio de esquema exige hoy intervención manual |
| F5 | Reserva de filas en el outbox de Auth | Publica duplicados con más de una instancia |
| F6 | Autenticación entre servicios (token o mTLS) | Hoy solo los protege la red |
| F7 | Usuarios de RabbitMQ por servicio | Todos comparten el mismo |
| ~~F8~~ | ~~RabbitMQ con alta disponibilidad~~ | Resuelto en Kubernetes: 3 nodos con colas quorum ([k8s/DATOS.md](../../k8s/DATOS.md#6-rabbitmq)). En Compose sigue siendo uno |
| F9 | Reproceso de las colas `.dlq` | No hay ningún mecanismo |
| F10 | Quitar variables sin uso: `WAITING_TIMEOUT_MINUTES`, `CORS_ORIGINS`, `SERVER_PORT` en Multiplayer y `HTTP_TIMEOUT` en Tutor | Aparentan configurar algo |
| F11 | Métricas y alertas, sobre todo de las `.dlq` | Hoy un mensaje descartado pasa desapercibido |

## 5. Riesgos principales

| Riesgo | Prob. | Impacto | Mitigación |
|---|---|---|---|
| **Estadísticas o perfiles perdidos si PostgreSQL cae más que los reintentos.** Profile reintenta 5 veces, con 5 s de espera, y manda el evento a la `.dlq`, que nadie reprocesa. Con 21 s de caída se recuperó. El límite exacto no se midió | Media | Alto | F9 y F11; mientras, revisar las `.dlq` tras cada caída |
| **Dos Multiplayer a la vez cierran partidas válidas** | Baja | Alto | Una réplica con `Recreate`; V9; F1 |
| ~~Dos miembros de MongoDB con voto empeoran la disponibilidad~~ | — | — | Resuelto: tres miembros |
| **PC-A es el único control plane, la única entrada y el destino de los respaldos** | Media | Alto | Aceptado en esta fase; copia de los Secrets fuera de los nodos |
| ~~RabbitMQ es único~~ | — | — | Resuelto en Kubernetes: sigue con 2 de 3 nodos. Si se apagan los 3 y no vuelve el último, `force_boot` (k8s/DATOS.md §6) |
| **Con `local-path`, la base cae con su nodo** | Media | Alto | Respaldos, réplica en otro nodo y promoción documentada |
| **NetworkPolicy desactivada en el clúster** | Baja | Alto | Comprobarlo antes de desplegar: las llamadas internas no llevan autenticación |
| **Se pierde la IP real y todos comparten el cupo de login** | Media | Medio | N3 y V11 |
| **`JWT_SECRET` distinto entre Auth y los gateways** | Baja | Alto | Un solo Secret compartido |
| **Los resultados proceden de una VM inestable** | Cierta | Medio | Repetir en el clúster lo marcado con pausas |
