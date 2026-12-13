# Kubernetes (K3s): manifiestos de InsightfulGames

Manifiestos de los **22 servicios** para un clúster K3s de tres nodos (PC-A, PC-B y PC-C) unidos por Tailscale.

**Estado: preparados y sin desplegar.** Solo se han validado de forma estática, y las bases y el borde además en contenedores sueltos. Nada se
ha aplicado al clúster de tres nodos. Quedan marcadores por completar y decisiones por aprobar: **[PENDIENTES.md](PENDIENTES.md)**.

**Para desplegar en los 3 PCs: [DESPLIEGUE-3-PCS.md](DESPLIEGUE-3-PCS.md)**, de cero a la aplicación funcionando, con los scripts que
automatizan cada paso.

En un K3d local de un nodo se probaron antes de esta reorganización el gateway web y Botcito, sus NetworkPolicy y la recuperación al
borrar un Pod ([evidencias](../docs/evidencias/fase2-k3d/README.md)). Esas pruebas no cubren la configuración completa.

## 1. Documentos

| Documento | Para qué |
|---|---|
| [DESPLIEGUE-3-PCS.md](DESPLIEGUE-3-PCS.md) | **Orden completo del despliegue en los 3 PCs**: Linux, Tailscale, K3s, imágenes, Secrets, etapas y prueba de humo |
| [GUIA-DESPLIEGUE-3-PCS.pdf](GUIA-DESPLIEGUE-3-PCS.pdf) | La misma guía para imprimir, más detallada (quién hace cada paso, resultados esperados, problemas frecuentes, hoja de datos). Fuente: `guia-pdf/` |
| [PENDIENTES.md](PENDIENTES.md) | Marcadores, decisiones por aprobar e incompatibilidades |
| [K3S.md](K3S.md) | Despliegue por etapas, consultas y pruebas |
| [ACCESO.md](ACCESO.md) | Nodos, Tailscale, NodePort, cortafuegos, certificados y segmentación |
| [VARIABLES.md](VARIABLES.md) | Destino de cada variable del `.env`, y cómo crear los Secrets |
| [IMAGENES.md](IMAGENES.md) | Docker Hub: nombres, construcción, publicación y actualización |
| [DATOS.md](DATOS.md) | Bases, RabbitMQ, almacenamiento y promoción de réplicas |
| [RESPALDOS.md](RESPALDOS.md) | Respaldo y restauración |
| [PRUEBAS-3-NODOS.md](PRUEBAS-3-NODOS.md) | Procedimiento de las pruebas en el clúster de tres nodos (preparado, sin ejecutar) |
| [`docs/evidencias/fase2-k3d/`](../docs/evidencias/fase2-k3d/README.md) | Resultados de las pruebas en K3d local |

El análisis previo y las decisiones están en [`docs/auditoria/`](../docs/auditoria/).

## 2. Archivos

```
k8s/
├── kustomization.yaml      los 22 servicios; igual que etapas/5-borde
├── comun/                  namespace, origen público y políticas de red por defecto
├── transformaciones/       etiquetas, imágenes propias y credencial del registro
├── <componente>/           una carpeta por componente; cada una se puede aplicar sola
├── etapas/0-base … 5-borde despliegue incremental y acumulativo
├── perfiles/reducido/      las mismas etapas con menos réplicas de MySQL, PostgreSQL y Botcito de análisis, y menos memoria
│                           pedida: para nodos de 4 CPU y 6 GiB (K3S.md, sección 10)
├── respaldos/              CronJob de las cuatro bases, desactivados y fuera de las etapas
├── nodos/                  plantillas de configuración de K3s para PC-A, PC-B y PC-C
├── pruebas/conectividad/   Pods temporales para comprobar las NetworkPolicy
├── pruebas/ws_origen.py    comprueba el origen WebSocket del gateway web
├── pruebas/recuperacion_p1.sh  prueba P1: borra un Pod del gateway web o de Botcito y mide desde el Service
├── desarrollo/k3d/         solo para un K3d local: comun, gateway web y Botcito con valores locales (K3S.md, sección 12)
├── desarrollo/k3d-varios-nodos/  laboratorio local de 3 nodos: Game Logic ×3 y MongoDB de un miembro (K3S.md, 12.4)
├── pruebas/game_logic_replicas.py  Game Logic con varias réplicas sobre el mismo MongoDB (sin ejecutar todavía)
├── pruebas/caida_nodo_k3d.sh   caída de un nodo agente en K3d con clientes activos (sin ejecutar todavía)
├── propuestas/             cuenta limitada para el equipo (RBAC)
├── herramientas/           crear_secrets.py, capacidad.py, render.py y k3s.ps1 (consultas);
│                           para los PCs: comprobar_nodo.sh, instalar_nodo.sh, certificado_tailscale.sh,
│                           completar_marcadores.py y publicar_imagenes.sh (DESPLIEGUE-3-PCS.md)
├── secrets.example.yaml    claves de los Secrets, solo con marcadores
└── validar_k8s.py          validación estática
```

## 3. Servicios

| Servicio | Carpeta | Recurso | Réplicas | Puerto del Pod | Etapa |
|---|---|---|---|---|---|
| `waf-web` | `waf` | Deployment, en PC-A | 1 | 8080, 8443 · **NodePort 30080, 30443** | 5 |
| `waf-mobile` | `waf` | Deployment, en PC-A | 1 | 8443 · **NodePort 30444** | 5 |
| `reverse-proxy-web`, `reverse-proxy-mobile` | `reverse-proxy` | Deployment | 1 | 8443 | 5 |
| `frontend-component` | `frontend` | Deployment | 1 | 8080 (Service: 80) | 4 |
| `api-gateway-component` | `api-gateway-web` | Deployment | **3** | 8080 | 4 |
| `api-gateway-mobile` | `api-gateway-mobile` | Deployment | 1 | 8090 | 4 |
| `auth-component` | `auth` | Deployment | 1 | 8081 | 2 |
| `game-logic-component` | `game-logic` | Deployment | **3** | 8082 | 2 |
| `single-player-component` | `single-player` | Deployment `Recreate` | 1 | 8083 | 3 |
| `multiplayer-component` | `multiplayer` | Deployment `Recreate` | 1 | 8084 | 3 |
| `tutor-component` | `tutor` | Deployment | 1 | 8085 | 2 |
| `botcito-component` | `botcito` | Deployment | **3** | 8086 | 2 |
| `botcito-analysis-component` | `botcito` | Deployment | **3** | 8091 | 2 |
| `profile-stats-component` | `profile-stats` | Deployment | 1 | 8087 | 2 |
| `timeout-worker` | `timeout-worker` | Deployment `Recreate`, sin Service | 1 | 8088 | 3 |
| `analysis-worker` | `analysis-worker` | Deployment `Recreate`, sin Service | 1 | 8089 | 3 |
| `rabbitmq` | `rabbitmq` | StatefulSet, clúster con colas quorum | 3 | 5672 | 1 |
| `mongo`, `mongo-analysis` | Igual | StatefulSet | 1 + 2 | 27017 | 1 |
| `mysql` | `mysql` | StatefulSet | 1 + 2 | 3306 | 1 |
| `postgres-profile` | `postgres-profile` | StatefulSet | 1 + 2 | 5432 | 1 |

Los nombres y puertos de los Services son los de Compose. En `compose.yaml` el frontend se llama `frontend`, y su contenedor, `frontend-component`.

## 4. Criterios comunes

- **Seguridad:** sin root, sin *capabilities*, sin token de la API. Red cerrada por defecto, de entrada y de salida.
- **3 réplicas** (gateway web, Game Logic y Botcito): una por nodo cuando es posible, actualización sin bajar réplicas y PDB.
- **Single Player y Multiplayer, 1 réplica:** guardan en memoria quién está conectado. Con dos, se pierden avisos o se cierran partidas válidas
  ([detalle](../docs/auditoria/estado-memoria-escalabilidad.md)). `Recreate` evita que coincidan dos en una actualización, y se
  reprograman a los 30 s si cae su nodo.
- **Los demás, 1 réplica.** En los workers, `Recreate` evita trabajo repetido. Auth publicaría eventos duplicados con más (F5).
- **Sondas:** la liveness comprueba el proceso. La readiness comprueba también la base en Auth, Profile y Game Logic. En Tutor y Analysis
  Worker `/health` depende de MongoDB, así que su liveness es una conexión TCP: si no, se reiniciarían al caer la base.
- **Arranque:** Auth, Profile y Game Logic esperan a su base en un `initContainer`.
- **Recursos:** valores iniciales a partir del consumo en reposo. Los totales están en [K3S.md](K3S.md), sección 10.

## 5. Validar

```bash
pip install pyyaml
python k8s/validar_k8s.py --controles-negativos
```

Usa `kubectl kustomize` si `kubectl` está instalado. Si no, un renderizador en Python que solo admite lo que usan estos archivos:
**antes de desplegar hay que repetirlo con `kubectl`.**
