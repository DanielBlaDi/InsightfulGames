#!/usr/bin/env bash
# Construye las 15 imágenes propias con la etiqueta del commit y las publica en Docker Hub (k8s/IMAGENES.md, sección 4).
#
#   bash k8s/herramientas/publicar_imagenes.sh --espacio miequipo                       # SIMULACIÓN (por defecto)
#   bash k8s/herramientas/publicar_imagenes.sh --espacio miequipo --usuario yo --publicar
#
# Se ejecuta en un equipo con Docker y el .env del proyecto (Linux, macOS o Git Bash en Windows), desde cualquier carpeta.
#   --espacio   organización o usuario de Docker Hub (el mismo que se pasa a completar_marcadores.py --dockerhub)
#   --usuario   cuenta con la que se inicia sesión (por defecto, el espacio)
#   --publicar  construye, inicia sesión (pide el token SIN mostrarlo) y publica. Sin él solo dice lo que haría.
# Exige el árbol de Git limpio: la etiqueta es `git rev-parse --short=12 HEAD` y debe describir exactamente el código.
# Publicar envía las imágenes a un servicio externo: hazlo solo con la aprobación del equipo (A5 y A6 de PENDIENTES.md).
set -euo pipefail

IMAGENES=(reverse-proxy-web reverse-proxy-mobile frontend api-gateway-component api-gateway-mobile auth-component
          game-logic-component single-player-component multiplayer-component tutor-component botcito-component
          botcito-analysis-component profile-stats-component timeout-worker analysis-worker)
ESPACIO=""; USUARIO=""; PUBLICAR=0
while [ $# -gt 0 ]; do
  case "$1" in
    --espacio) ESPACIO="${2:?falta el espacio}"; shift ;;
    --usuario) USUARIO="${2:?falta el usuario}"; shift ;;
    --publicar) PUBLICAR=1 ;;
    --simular) PUBLICAR=0 ;;
    *) sed -n '2,11p' "$0"; exit 2 ;;
  esac
  shift
done
morir() { echo "ERROR: $*" >&2; exit 1; }
[[ "$ESPACIO" =~ ^[a-z0-9]+([._-][a-z0-9]+)*$ ]] || morir "falta --espacio, o no es válido (minúsculas y números)"
USUARIO=${USUARIO:-$ESPACIO}

cd "$(dirname "${BASH_SOURCE[0]}")/../.."
command -v docker >/dev/null || morir "falta docker"
[ ${#IMAGENES[@]} = 15 ] || morir "la lista de imágenes no tiene 15 (IMAGENES.md)"

sucio=$(git status --porcelain)
if [ -n "$sucio" ]; then
  [ $PUBLICAR = 1 ] && morir "hay cambios sin commit: la etiqueta no describiría el código. Haz commit o guarda los cambios"
  echo "AVISO: hay cambios sin commit; con --publicar el script se detendría aquí."
fi
IMAGE_TAG=$(git rev-parse --short=12 HEAD)
export IMAGE_TAG
echo "Commit: $IMAGE_TAG ($(git log -1 --format='%s' HEAD))"
echo "Rama:   $(git rev-parse --abbrev-ref HEAD)"
[ -f .env ] || morir "falta .env en la raíz del repositorio (docker compose lo necesita para construir)"
docker compose config -q || morir "docker compose config falla: revisa el .env"

destino() { echo "docker.io/$ESPACIO/insightfulgames-$1:$IMAGE_TAG"; }
if [ $PUBLICAR = 0 ]; then
  echo
  echo "SIMULACIÓN. Con --publicar haría:"
  echo "  COMPOSE_PARALLEL_LIMIT=2 IMAGE_TAG=$IMAGE_TAG docker compose build ${IMAGENES[*]}"
  echo "  docker login -u $USUARIO          (pide el token sin mostrarlo)"
  for i in "${IMAGENES[@]}"; do echo "  docker push $(destino "$i")"; done
  echo "  docker logout"
  echo
  echo "Después: python k8s/herramientas/completar_marcadores.py --dockerhub $ESPACIO --commit $IMAGE_TAG"
  exit 0
fi

echo "== Construcción (puede tardar más de 20 minutos la primera vez)"
COMPOSE_PARALLEL_LIMIT=2 docker compose build "${IMAGENES[@]}"

echo "== Docker Hub"
trap 'docker logout >/dev/null 2>&1 || true' EXIT          # el token no queda guardado aunque algo falle
docker login -u "$USUARIO"
for i in "${IMAGENES[@]}"; do
  docker tag "$i:$IMAGE_TAG" "$(destino "$i")"
  docker push "$(destino "$i")"
done
echo
echo "Publicadas las 15 imágenes con la etiqueta $IMAGE_TAG."
echo "Siguiente: python k8s/herramientas/completar_marcadores.py --dockerhub $ESPACIO --commit $IMAGE_TAG"
