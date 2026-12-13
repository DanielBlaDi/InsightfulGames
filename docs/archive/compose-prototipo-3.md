# Despliegue histórico de Docker Compose del Prototipo 3

Docker Compose agrupaba las cargas en un solo equipo. Las redes privadas separaban el perímetro, los gateways y el backend, y los volúmenes con nombre conservaban las bases. Solo los WAF publicaban puertos del host. Este procedimiento conserva el entorno de desarrollo y la referencia para las mediciones anteriores. El despliegue distribuido del Prototipo 4 se describe en [la guía K3s](../deployment.md).

Desde la raíz de una copia autorizada, prepare Git, Docker Engine o Docker Desktop con Compose v2, mkcert y Python con `cryptography`. Obtenga las credenciales por un canal privado. Si trabaja con valores nuevos, consulte [`.env.example`](../../.env.example) y prepare `.env` sin sobrescribir otros valores en uso.

```bash
docker version
docker compose version
umask 077
mkdir -p certs/edge
mkcert -install
mkcert -cert-file certs/edge/tls.crt -key-file certs/edge/tls.key localhost 127.0.0.1 ::1 10.0.2.2
python3 -B backend/reverse-proxy/secure-channel/generar_certs_internos.py
```

Para el entorno local, configure los siguientes valores en el archivo privado. En Linux los archivos montados deben ser legibles por el servicio no privilegiado de cada contenedor. Configure propiedad o ACL específicas. La clave de la CA no se monta en ningún contenedor. Consulte el [procedimiento histórico de certificados y emulador](secure-channel-tls.md#8-procedimiento-de-despliegue-windows-docker-desktop-powershell).

```dotenv
FRONTEND_PORT=8080
FRONTEND_HTTPS_PORT=8443
MOBILE_HTTPS_PORT=8444
HSTS_MAX_AGE=0
EDGE_TLS_DIR=./certs/edge
INTERNAL_CA_CERT=./certs/internal/ca/ca.crt
INTERNAL_WEB_TLS_DIR=./certs/internal/reverse-proxy-web
INTERNAL_MOBILE_TLS_DIR=./certs/internal/reverse-proxy-mobile
COOKIE_SECURE=true
WS_ALLOWED_ORIGINS=https://localhost:8443
```

```bash
docker compose config --quiet
docker compose up --build -d
docker compose ps -a
curl -fsS https://localhost:8443/api/health
```

Abra `https://localhost:8443` en el navegador. Android usa `https://10.0.2.2:8444/` desde el emulador con la CA de desarrollo debidamente instalada. Para diagnóstico, consulte `docker compose logs --tail=100 <servicio>`. Para retirar contenedores y redes conservando los volúmenes use `docker compose down`. La opción `-v` elimina almacenamiento y solo corresponde a una retirada definitiva autorizada. [Configuración de Compose](../../compose.yaml) · [Pruebas históricas](../testing-performance.md#referencia-de-rendimiento-en-compose)
