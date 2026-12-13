# Variables y Secrets

Use `.env` para las credenciales de la aplicación y `.env.k3s` para los usuarios de replicación SQL. Mantenga ambos archivos con permisos `0600` y fuera de Git.

Los [Secrets de ejemplo](secrets.example.yaml) documentan las claves esperadas. Los valores no sensibles, los nombres de servicio y los puertos están en los ConfigMaps de cada componente. El renderizador define el origen web según el nombre MagicDNS.

## 3. Crear los Secrets

En una instalación nueva, genere `.env.k3s` solo si falta:

```bash
(
  set -euo pipefail
  set -o noclobber
  umask 077
  mysql_repl=$(openssl rand -hex 16)
  postgres_repl=$(openssl rand -hex 24)
  {
    printf '%s\n' 'MYSQL_REPLICATION_USER=ig_mysql_repl' 'POSTGRES_REPLICATION_USER=ig_pg_repl'
    printf 'MYSQL_REPLICATION_PASSWORD=%s\n' "$mysql_repl"
    printf 'POSTGRES_REPLICATION_PASSWORD=%s\n' "$postgres_repl"
  } > .env.k3s
)
chmod 600 .env .env.k3s
python3 -B k8s/herramientas/crear_secrets.py --env .env --env .env.k3s
```

La verificación anterior es local. Aplique los Secrets con [la etapa 0](../docs/deployment.md#etapa-0-espacio-de-nombres-y-credenciales). El generador crea los keyfiles de MongoDB y conserva los Secrets existentes.

La contraseña de replicación de MySQL admite hasta 32 caracteres. Si cambia una credencial de una base existente, coordine el cambio con el usuario de la base y el canal de replicación. Actualizar un Secret por sí solo no modifica las credenciales almacenadas.
