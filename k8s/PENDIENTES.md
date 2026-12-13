# Qué falta antes de desplegar

Los manifiestos de los 22 servicios están completos, pero **no se pueden desplegar** mientras queden marcadores. El orden de
todo el despliegue está en [DESPLIEGUE-3-PCS.md](DESPLIEGUE-3-PCS.md). Los marcadores se completan de una vez con
`herramientas/completar_marcadores.py`, que valida los datos y después ejecuta esta comprobación:

```bash
python k8s/validar_k8s.py --desplegable      # termina en error si queda alguno
```

## 1. Marcadores

| Marcador | Dónde se completa | Qué bloquea |
|---|---|---|
| `<PENDIENTE_IP_TAILSCALE_PC_A>` | `nodos/pc-a.config.yaml`, `nodos/pc-b.config.yaml`, `nodos/pc-c.config.yaml` | Instalar los nodos |
| `<PENDIENTE_NOMBRE_MAGICDNS_PC_A>` | `comun/acceso-configmap.yaml` (origen público, p. ej. `pc-a.tail1234.ts.net`) | Desplegar los gateways y los hubs (decisión A1) |
| `<PENDIENTE_IP_TAILSCALE_PC_B>` | `nodos/pc-b.config.yaml` | Incorporar PC-B |
| `<PENDIENTE_IP_TAILSCALE_PC_C>` | `nodos/pc-c.config.yaml` | Incorporar PC-C |
| `<PENDIENTE_ORGANIZACION_DOCKER_HUB>` | `transformaciones/kustomization.yaml` | Las 15 imágenes propias (etapa 2 en adelante) |
| `<PENDIENTE_USUARIO_DOCKER_HUB>` | Mismo archivo, si no hay organización; y al crear el Secret `dockerhub` | Igual |
| `<PENDIENTE_TOKEN_DOCKER_HUB>` | **En ningún archivo.** Se escribe al iniciar sesión ([IMAGENES.md](IMAGENES.md)) | Publicar las imágenes, y descargarlas si son privadas |
| `<PENDIENTE_COMMIT>` | `transformaciones/kustomization.yaml`; lo da `git rev-parse` al construir | Igual que la organización |
| `<PENDIENTE_HORARIO_MONGO>`, `<PENDIENTE_HORARIO_MONGO_ANALYSIS>`, `<PENDIENTE_HORARIO_MYSQL>`, `<PENDIENTE_HORARIO_POSTGRES>` | `respaldos/cronjobs.yaml` | Solo los respaldos |
| `<PENDIENTE_RETENCION_DIAS>` | `respaldos/configmap.yaml` | Solo los respaldos |

Las IP de Tailscale solo aparecen en `nodos/` (la de PC-A, en las tres plantillas); el validador no admite IP en los manifiestos.
El origen público usa el nombre MagicDNS. `grep -rn PENDIENTE_ k8s --include=*.yaml` lista todos los marcadores.

## 2. Credenciales que faltan

Cuatro variables nuevas, para el usuario con el que las réplicas copian cada base. No están en el `.env` porque Compose no replica:
`MYSQL_REPLICATION_USER`, `MYSQL_REPLICATION_PASSWORD`, `POSTGRES_REPLICATION_USER` y `POSTGRES_REPLICATION_PASSWORD`. Cómo
definirlas: [VARIABLES.md](VARIABLES.md#3-crear-los-secrets).

## 3. Decisiones que necesitan aprobación

| # | Decisión | Opciones | Recomendación |
|---|---|---|---|
| A1 | **Certificado público** (incompatibilidad I1) | a) Reemitirlo con la IP de PC-A, con el método actual · b) Nombre MagicDNS y `tailscale cert` · c) Dejarlo y aceptar el aviso del navegador | **Decidido: b)** (2026-12-12). Resuelve I1, I2 e I3 sin instalar ninguna CA. Requiere activar MagicDNS y los certificados HTTPS en la consola de Tailscale, y renovarlo antes de 90 días ([ACCESO.md](ACCESO.md#3-certificados)) |
| A2 | **Almacenamiento** | a) `local-path`, el de K3s · b) Longhorn | a) ([DATOS.md](DATOS.md#3-almacenamiento)) |
| A3 | **Horario de cada respaldo** y zona horaria | Los cuatro horarios | Sin propuesta: depende de cuándo estén encendidos los equipos |
| A4 | **Retención** de los respaldos | Días que se conserva cada copia | Sin propuesta: depende del disco de PC-A |
| A5 | **Repositorios de Docker Hub** públicos o privados | Públicos: sin credencial en el clúster. Privados: Secret `dockerhub` | Privados, si el plan de la cuenta admite 15 |
| A6 | **Commit base** de las imágenes | Qué ramas entran antes de construir | Congelar el alcance en esta rama (D-9). Por ahora `daniel/fix-P3` (Circuit Breaker y PGN) queda fuera |

## 4. Incompatibilidades encontradas

| # | Problema | Consecuencia | Alternativa |
|---|---|---|---|
| I1 | El certificado público actual solo cubre `localhost`, `127.0.0.1`, `::1` y `10.0.2.2` | Entrando por la IP de PC-A, el navegador avisa y **la app móvil no conecta** | **Resuelta con A1 b)**: certificado de Tailscale para el nombre MagicDNS |
| I2 | La versión *release* de Android solo acepta autoridades del sistema | Con un certificado propio solo sirve la versión *debug*, con la CA instalada en el teléfono | **Resuelta con A1 b)**: Let's Encrypt es una autoridad del sistema |
| I3 | Entrar por una IP activa la regla 920350 del CRS en **todas** las peticiones: 3 puntos de los 5 que bloquean | El uso normal pasa (comprobado), pero una petición legítima que active otra regla menor recibiría un 403 | **Resuelta con A1 b)** si se entra por el nombre. Por la IP sigue pasando: no publicarla |
| I4 | Tailscale enmascara por defecto el tráfico que reenvía, también el de los NodePort | El WAF vería una sola IP y todos compartirían el límite de intentos de login | `tailscale set --snat-subnet-routes=false` en PC-A ([ACCESO.md](ACCESO.md)). Por confirmar en el nodo |
| I5 | PC-A es el único control plane, la única entrada y el destino de los respaldos | Si cae, no hay acceso ni se reprograma nada. Lo que corre en PC-B y PC-C sigue, pero nadie lo alcanza | Riesgo aceptado en esta fase |
| I6 | MySQL y PostgreSQL no conmutan solos | Sin su principal, Auth o Profile dejan de funcionar hasta promover una réplica a mano | [DATOS.md](DATOS.md#5-promover-una-réplica-mysql-y-postgresql) |

## 5. Comprobar en los equipos

No bloquea la preparación:
- **CPU y memoria.** Con 3 nodos de 4 CPU y 8 GiB cabe todo, también con uno caído ([K3S.md](K3S.md), sección 10). Con 4 CPU y
  6 GiB hace falta el perfil reducido (`perfiles/reducido/`) para tolerar la caída de un nodo. `herramientas/comprobar_nodo.sh` lo
  dice en cada equipo.
- **Arquitectura.** Las imágenes se construyen para amd64.
- **WSL o máquina virtual.** En WSL hay que confirmar systemd, el módulo `vxlan` y que Windows no lo apague por inactividad. Una máquina
  virtual Ubuntu evita las tres dudas. `comprobar_nodo.sh` revisa las tres.
