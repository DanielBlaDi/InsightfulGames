# Imágenes y Docker Hub

Registro acordado: Docker Hub. **No se ha publicado nada ni se ha iniciado sesión.**

## 1. Convención

```
docker.io/<PENDIENTE_ORGANIZACION_DOCKER_HUB>/insightfulgames-<servicio>:<commit>
```

- `<servicio>` es el nombre de la imagen en `compose.yaml`.
- `<commit>` son los 12 primeros caracteres del commit construido. Nunca `dev` ni `latest`: con `IfNotPresent`, cada nodo podría ejecutar
  un código distinto bajo la misma etiqueta.
- El único lugar donde se definen es `transformaciones/kustomization.yaml`.

## 2. Imágenes propias (15)

| Imagen | Contexto | Dockerfile |
|---|---|---|
| `reverse-proxy-web` | `backend/reverse-proxy` | `Dockerfile`, `ENTRY=web`, `HEALTH_PORT=8000` |
| `reverse-proxy-mobile` | `backend/reverse-proxy` | `Dockerfile`, `ENTRY=mobile`, `HEALTH_PORT=8090` |
| `frontend` | `frontend` | `Dockerfile` |
| `api-gateway-component` | `backend` | `api-gateway/Dockerfile` |
| `api-gateway-mobile` | `backend` | `api-gateway-mobile/Dockerfile` |
| `auth-component` | `backend/auth-component` | `Dockerfile` |
| `game-logic-component` | `backend/GameLogic` | `Dockerfile` |
| `single-player-component` | `backend/GameService` | `Dockerfile` |
| `multiplayer-component` | `backend/multiplayer-component` | `Dockerfile` |
| `tutor-component` | `backend/tutor-component` | `Dockerfile` |
| `botcito-component`, `botcito-analysis-component` | `backend/botcito-component` | `Dockerfile` (la misma) |
| `profile-stats-component` | `backend/profile-stats-component` | `Dockerfile` |
| `timeout-worker` | `backend/timeout-worker` | `Dockerfile` |
| `analysis-worker` | `backend/analysis-worker` | `Dockerfile` |

## 3. Imágenes externas

Siete servicios usan **cinco** imágenes distintas, fijadas por digest igual que en `compose.yaml`. Se descargan de su repositorio
original y no hay que publicarlas.

| Imagen | Servicios |
|---|---|
| `owasp/modsecurity-crs:4.31.0-nginx` | `waf-web`, `waf-mobile` |
| `rabbitmq:3.13-management` | `rabbitmq` |
| `mongo:7` | `mongo`, `mongo-analysis` |
| `mysql:8.4` | `mysql` |
| `postgres:16-alpine` | `postgres-profile` |

Los Pods de prueba usan además `busybox:1.36.1`.

## 4. Construir, etiquetar y publicar

⚠ Publica en un servicio externo: solo después de la aprobación. Con el árbol de Git limpio, para que la etiqueta diga la verdad.

`herramientas/publicar_imagenes.sh --espacio <espacio> [--publicar]` hace exactamente esto, con las comprobaciones (simula por
defecto; [DESPLIEGUE-3-PCS.md](DESPLIEGUE-3-PCS.md), fase 6). A mano:

```bash
git diff --quiet HEAD || echo "hay cambios sin commit: no construir"
export IMAGE_TAG=$(git rev-parse --short=12 HEAD)
ESPACIO='<PENDIENTE_ORGANIZACION_DOCKER_HUB>'

COMPOSE_PARALLEL_LIMIT=2 docker compose build

docker login -u '<PENDIENTE_USUARIO_DOCKER_HUB>'      # pide el token sin mostrarlo; nunca con -p
for i in reverse-proxy-web reverse-proxy-mobile frontend api-gateway-component api-gateway-mobile auth-component \
         game-logic-component single-player-component multiplayer-component tutor-component botcito-component \
         botcito-analysis-component profile-stats-component timeout-worker analysis-worker; do
  docker tag "$i:$IMAGE_TAG" "docker.io/$ESPACIO/insightfulgames-$i:$IMAGE_TAG" &&
  docker push "docker.io/$ESPACIO/insightfulgames-$i:$IMAGE_TAG" || break
done
docker logout
```

`docker login` guarda el token en `~/.docker/config.json`, sin cifrar salvo que haya un almacén de credenciales; por eso el `logout` final.
Usar un token con permiso de lectura y escritura para publicar, y **otro de solo lectura para el clúster**.

## 5. Descargar desde el clúster

Si los repositorios son privados, crear una vez el Secret que todos los Deployments ya referencian:

```bash
read -rsp 'Token de solo lectura: ' TOKEN; echo
kubectl -n insightfulgames create secret docker-registry dockerhub \
  --docker-username='<PENDIENTE_USUARIO_DOCKER_HUB>' --docker-password="$TOKEN"
unset TOKEN
```

El token pasa un instante como argumento de `kubectl`: hacerlo en un equipo de un solo usuario. Si son públicos, no hace falta: Kubernetes
ignora el Secret que falta.

Docker Hub limita las descargas, y más las anónimas. Los tres nodos descargan por separado: en el primer despliegue conviene avanzar por etapas.

## 6. Actualizar

1. Construir y publicar con el commit nuevo.
2. Cambiar `newTag` en `transformaciones/kustomization.yaml` (las 15 a la vez).
3. `python k8s/validar_k8s.py` y `kubectl diff -k k8s/etapas/<n>`.
4. `kubectl apply -k k8s/etapas/<n>`. Para volver atrás, la etiqueta anterior.
