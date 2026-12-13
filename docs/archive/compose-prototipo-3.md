# Docker Compose para desarrollo

Use Docker con Compose, Python con `cryptography` y mkcert. Configure `.env` a partir de [la plantilla](../../.env.example) y mantenga las credenciales fuera de Git. Para un clúster use [K3s](../deployment.md).

Desde la raíz del repositorio:

```bash
umask 077
mkdir -p certs/edge
mkcert -install
mkcert -cert-file certs/edge/tls.crt -key-file certs/edge/tls.key \
  localhost 127.0.0.1 ::1 10.0.2.2
python3 -B backend/reverse-proxy/secure-channel/generar_certs_internos.py
docker compose config --quiet
docker compose up --build -d
docker compose ps
```

Abra `https://localhost:8443` con los puertos predeterminados. Consulte [la configuración de TLS](secure-channel-tls.md#8-procedimiento-de-despliegue-windows-docker-desktop-powershell) para ajustar los certificados y el emulador Android. Con `docker compose down` se detienen los contenedores y se conservan los volúmenes.
