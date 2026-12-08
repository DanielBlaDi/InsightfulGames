#!/usr/bin/env bash
# Prepara y levanta Insightful Games en un solo paso (macOS y Linux). En Windows se usa iniciar.cmd.
#
#   bash iniciar.sh                          # lo normal
#   bash iniciar.sh --ip-lan 192.168.0.14    # además, para entrar desde un teléfono u otro equipo
#   bash iniciar.sh --sin-arrancar           # solo prepara .env y certificados
#   bash iniciar.sh --renovar-certificado    # regenera certs/edge (p. ej. si se reinstaló mkcert)
#
# 1. Comprueba que Docker responda (en macOS abre Docker Desktop si está cerrado).
# 2. Instala mkcert si falta (macOS con Homebrew; en Linux indica el comando), instala su CA en el sistema y genera
#    el certificado público de desarrollo en certs/edge. Copia el certificado de la CA (solo el público) a
#    certs/ca-desarrollo.crt.
# 3. Con un contenedor de un solo uso (no hace falta Python): completa .env sin cambiar ningún valor que ya tenga,
#    genera las contraseñas que falten y crea los certificados internos (WAF -> reverse proxy).
# 4. docker compose up -d --build --wait
# Se puede repetir sin miedo, por ejemplo después de un git pull: no borra ni cambia nada que ya exista.
set -euo pipefail
cd "$(dirname "$0")"

paso() { printf '\n\033[36m==> %s\033[0m\n' "$*"; }
fallar() { printf '\n\033[31m%s\033[0m\n' "$*" >&2; exit 1; }
docker_responde() { docker info --format '{{.ServerVersion}}' >/dev/null 2>&1; }
valor_env() { # valor_env CLAVE DEFECTO
  local v
  v="$(sed -n "s/^$1=//p" .env 2>/dev/null | head -n 1 | tr -d '\r' | xargs)"
  printf '%s' "${v:-$2}"
}

IPS=()
SIN_ARRANCAR=0
RENOVAR=0
while [ $# -gt 0 ]; do
  case "$1" in
    --ip-lan)
      [ $# -ge 2 ] || fallar "--ip-lan necesita una IP o un nombre."
      IFS=',' read -r -a partes <<<"$2"
      for p in "${partes[@]}"; do if [ -n "$p" ]; then IPS+=("$p"); fi; done
      shift 2 ;;
    --sin-arrancar) SIN_ARRANCAR=1; shift ;;
    --renovar-certificado) RENOVAR=1; shift ;;
    -h | --help) sed -n '2,16p' "$0"; exit 0 ;;
    *) fallar "Opción desconocida: $1 (usa --help)." ;;
  esac
done
# "${IPS[@]}" con el arreglo vacío falla con set -u en bash 3.2 (macOS): se usa esta forma.
# Los bucles usan if en vez de [ ] && ...: con set -e, un && que termina en falso puede cortar el script.
ips() { printf '%s\n' ${IPS[@]+"${IPS[@]}"}; }

# ---------------------------------------------------------------- 1. Docker
paso "Docker"
command -v docker >/dev/null 2>&1 || fallar "No se encontró Docker. Instala Docker Desktop (macOS) o Docker Engine con el plugin compose (Linux) y vuelve a ejecutar iniciar."
if ! docker_responde; then
  if [ "$(uname -s)" = "Darwin" ] && open -a Docker >/dev/null 2>&1; then
    echo "Docker Desktop está cerrado: abriéndolo (puede tardar un par de minutos)..."
    for _ in $(seq 1 80); do docker_responde && break; sleep 3; done
  fi
  docker_responde || fallar "Docker no responde. Ábrelo (macOS: Docker Desktop; Linux: sudo systemctl start docker) y vuelve a ejecutar iniciar."
fi
docker compose version >/dev/null 2>&1 || fallar "Falta Docker Compose v2 (\"docker compose\"). En Linux instala el paquete docker-compose-plugin."
echo "Docker responde."

# ---------------------------------------------------------------- 2. Certificado público (mkcert)
paso "Certificado HTTPS de desarrollo (mkcert)"
if ! command -v mkcert >/dev/null 2>&1; then
  if command -v brew >/dev/null 2>&1; then
    echo "Instalando mkcert con Homebrew..."
    brew install mkcert nss
  else
    fallar "Falta mkcert. Instálalo y vuelve a ejecutar iniciar:
  Debian/Ubuntu:  sudo apt install mkcert libnss3-tools
  Fedora:         sudo dnf install mkcert nss-tools
  Arch:           sudo pacman -S mkcert nss
  Otros:          https://github.com/FiloSottile/mkcert#installation"
  fi
fi
echo "Instalando la CA de desarrollo en el sistema (puede pedir tu contraseña la primera vez)."
mkcert -install || fallar "mkcert -install falló."

CA_ORIGEN="$(mkcert -CAROOT)/rootCA.pem"
[ -f "$CA_ORIGEN" ] || fallar "No se encontró la CA de mkcert en $CA_ORIGEN."
mkdir -p certs/edge
CA_DESTINO=certs/ca-desarrollo.crt
CA_CAMBIO=0 # si la CA de mkcert cambió (se reinstaló), el certificado anterior ya no sirve
if [ -f "$CA_DESTINO" ] && ! cmp -s "$CA_ORIGEN" "$CA_DESTINO"; then CA_CAMBIO=1; fi
cp "$CA_ORIGEN" "$CA_DESTINO" # solo el certificado público, nunca rootCA-key.pem

NOMBRES="localhost 127.0.0.1 ::1 10.0.2.2" # 10.0.2.2 = este PC visto desde el emulador Android
while IFS= read -r ip; do if [ -n "$ip" ]; then NOMBRES="$NOMBRES $ip"; fi; done < <(ips)
ARCHIVO_NOMBRES=certs/edge/nombres.txt
GENERAR=0
if [ ! -f certs/edge/tls.crt ] || [ ! -f certs/edge/tls.key ]; then GENERAR=1; fi
if [ -n "$(ips)" ] && [ "$(cat "$ARCHIVO_NOMBRES" 2>/dev/null)" != "$NOMBRES" ]; then GENERAR=1; fi
if [ "$CA_CAMBIO" = 1 ] || [ "$RENOVAR" = 1 ]; then GENERAR=1; fi
if [ "$GENERAR" = 1 ]; then
  # shellcheck disable=SC2086 # NOMBRES se separa a propósito en varios argumentos
  mkcert -cert-file certs/edge/tls.crt -key-file certs/edge/tls.key $NOMBRES || fallar "mkcert no pudo generar el certificado en certs/edge."
  printf '%s\n' "$NOMBRES" >"$ARCHIVO_NOMBRES"
else
  echo "certs/edge ya existe: no se toca (usa --renovar-certificado para regenerarlo)."
fi
# El WAF corre con el usuario nginx (uid 101): tiene que poder leer la clave montada. certs/ está fuera de Git.
chmod 644 certs/edge/tls.key

# ---------------------------------------------------------------- 3. .env y certificados internos
PROYECTO="${COMPOSE_PROJECT_NAME:-$(sed -n 's/^name:[[:space:]]*//p' compose.yaml | head -n 1 | tr -d '\r')}"
PROYECTO="${PROYECTO:-$(basename "$PWD" | tr '[:upper:]' '[:lower:]')}"
if [ ! -f .env ]; then
  VOLUMENES="$(docker volume ls -q --filter "label=com.docker.compose.project=$PROYECTO" | tr '\n' ' ')"
  if [ -n "${VOLUMENES// /}" ]; then
    fallar "No hay .env, pero ya existen datos de las bases de '$PROYECTO'. Un .env nuevo tendría otras
contraseñas y las bases no aceptarían la conexión.
  - Si tienes tu .env anterior, ponlo de nuevo en la raíz y vuelve a ejecutar iniciar.
  - Si esos datos NO te importan, bórralos (se pierden usuarios y partidas) y vuelve a ejecutar iniciar:
      docker volume rm $VOLUMENES"
  fi
fi

paso ".env y certificados internos (contenedor de un solo uso; la primera vez tarda un minuto)"
docker build -q -t insightfulgames-preparar -f scripts/Dockerfile.preparar scripts >/dev/null ||
  fallar "No se pudo construir scripts/Dockerfile.preparar (¿hay conexión a internet?)."
ARGUMENTOS=()
while IFS= read -r ip; do if [ -n "$ip" ]; then ARGUMENTOS+=(--ip-lan "$ip"); fi; done < <(ips)
docker run --rm -v "$PWD:/repo" -w /repo -e HOST_UID="$(id -u)" -e HOST_GID="$(id -g)" \
  insightfulgames-preparar python scripts/preparar_entorno.py ${ARGUMENTOS[@]+"${ARGUMENTOS[@]}"}

if [ "$SIN_ARRANCAR" = 1 ]; then
  printf '\n\033[32mListo: .env y certificados preparados. Para levantar: docker compose up -d --build --wait\033[0m\n'
  exit 0
fi

# ---------------------------------------------------------------- 4. Imágenes y contenedores
paso "Construyendo las imágenes (la primera vez, o después de un pull con cambios, tarda varios minutos)"
if ! docker compose build; then
  # Con poca RAM, construir todas a la vez agota el tiempo de BuildKit ("context deadline exceeded"):
  # se reintenta de a una. La caché conserva lo que ya se construyó.
  printf '\n\033[33mLa construcción en paralelo falló (suele ser falta de memoria). Reintentando de a una imagen...\033[0m\n'
  for servicio in $(docker compose config --services); do
    echo "  - $servicio"
    docker compose build "$servicio" || fallar "No se pudo construir '$servicio'. El error está arriba; si dice 'context deadline exceeded', cierra programas para liberar memoria y vuelve a ejecutar iniciar."
  done
fi

paso "Levantando los contenedores"
# En la primera instalación las bases tardan minutos en inicializarse y algunos servicios (o RabbitMQ) fallan el
# primer arranque y se recuperan al reiniciarse, pero Compose se rinde en cuanto ve una dependencia "unhealthy".
# Cada intento nuevo arranca lo que ya tiene sus dependencias listas.
# Se reintenta hasta 15 minutos en total: en un equipo con poca RAM, MySQL puede tardar 5 minutos en inicializarse.
LIMITE=$(($(date +%s) + 900))
until docker compose up -d --wait --wait-timeout 600; do
  if [ "$(date +%s)" -ge "$LIMITE" ]; then
    docker compose ps -a --format 'table {{.Service}}\t{{.Status}}' || true
    fallar "Algún servicio no quedó listo (arriba, el que no dice healthy o Up). Mira por qué con: docker compose logs --tail 80 <servicio>"
  fi
  printf '\n\033[33mAlgún servicio todavía no está listo (en la primera instalación es normal: las bases se están inicializando). Reintentando en 15 s...\033[0m\n'
  sleep 15
done

PUERTO_WEB="$(valor_env FRONTEND_HTTPS_PORT 8443)"
PUERTO_MOVIL="$(valor_env MOBILE_HTTPS_PORT 8444)"
if [ "$PUERTO_WEB" = 443 ]; then WEB=https://localhost; else WEB="https://localhost:$PUERTO_WEB"; fi
printf '\n\033[32mListo. Insightful Games está corriendo:\033[0m\n'
echo "  Web:          $WEB"
echo "  App Android:  abre mobile/ en Android Studio y pulsa Run (el emulador usa https://10.0.2.2:$PUERTO_MOVIL/)"
while IFS= read -r ip; do
  if [ -n "$ip" ]; then echo "  Otro equipo:  https://$ip:$PUERTO_WEB  (teléfono: https://$ip:$PUERTO_MOVIL/)"; fi
done < <(ips)
echo "  Registros:    docker compose logs -f <servicio>"
echo "  Detener:      docker compose down   (los datos se conservan)"
