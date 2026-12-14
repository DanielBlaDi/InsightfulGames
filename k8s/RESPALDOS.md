# Respaldos

Preparados en `respaldos/` y **desactivados**: no están en ninguna etapa, los CronJob llevan `suspend: true` y faltan los horarios y la
retención. Ningún documento anterior los definía.

## 1. Qué se respalda

| Base | Herramienta | Contenido | Archivo |
|---|---|---|---|
| MongoDB | `mongodump --oplog` | Replica Set completo, con usuarios, en un mismo instante | `.archive.gz` |
| MongoDB Analysis | Igual | Igual | `.archive.gz` |
| MySQL | `mysqldump --single-transaction` | `insightful_auth`. Los usuarios se recrean desde los Secrets | `.sql.gz` |
| PostgreSQL | `pg_dump -Fc` | `insightful_profile` | `.dump` |

**No se respaldan:**
- RabbitMQ: los mensajes son transitorios.
- Los Secrets, los `keyfile` y los certificados: **hay que guardar una copia fuera del clúster.**

Los archivos contienen hashes de contraseñas y datos de usuarios, y no van cifrados.

## 2. Cómo funciona

- **Destino:** el volumen `respaldos`, en PC-A, con una carpeta por base. Las tareas solo se ejecutan ahí (`insightfulgames.io/respaldos=true`).
- **Escritura segura:** primero a un archivo `.parcial`, que se renombra al terminar. Un respaldo interrumpido nunca parece válido.
- **Retención:** solo se borran copias antiguas después de un respaldo correcto. Sin `RETENCION_DIAS` la tarea falla y no borra nada.
- **Red:** cada tarea solo alcanza su base.

## 3. Qué hay que decidir

| Parámetro | Dónde |
|---|---|
| Los cuatro horarios, en formato cron. Son UTC salvo que se añada `timeZone`. PC-A debe estar encendido | `respaldos/cronjobs.yaml` |
| Días de retención. El volumen es de 20 Gi, sin límite real | `respaldos/configmap.yaml` |

Dos preguntas ayudan a fijarlos: cuántas horas de datos se pueden perder y cuánto disco libre tiene PC-A.

⚠ Con los valores puestos y `suspend: false`:
```bash
kubectl apply -k k8s/respaldos
kubectl -n insightfulgames create job --from=cronjob/respaldo-mysql prueba-mysql     # un respaldo ahora
kubectl -n insightfulgames logs job/prueba-mysql
```

## 4. Restaurar

⚠ **Sustituye los datos actuales.** Antes, hacer un respaldo del estado presente y parar los servicios que escriben. Los comandos se
ejecutan en PC-A, donde está el volumen:

```bash
n='-n insightfulgames'
dir=$(sudo sh -c 'ls -d /var/lib/rancher/k3s/storage/*_insightfulgames_respaldos')
sudo ls -l "$dir"/*
```

**MySQL** (parar `auth-component`). En la principal; las réplicas lo reciben solas.
```bash
kubectl $n scale deploy/auth-component --replicas=0
sudo zcat "$dir/mysql/<archivo>.sql.gz" | kubectl $n exec -i mysql-0 -c mysql -- sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot'
kubectl $n scale deploy/auth-component --replicas=1
```

**PostgreSQL** (parar `profile-stats-component`). En una sola transacción: si falla, no cambia nada.
```bash
sudo cat "$dir/postgres-profile/<archivo>.dump" | kubectl $n exec -i postgres-profile-0 -c postgres -- \
  sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists --single-transaction'
```

**MongoDB** (parar `game-logic-component`; en la de análisis, `tutor-component` y `analysis-worker`).
```bash
sudo cat "$dir/mongo/<archivo>.archive.gz" | kubectl $n exec -i mongo-0 -c rs-init -- bash -c '
  umask 077; printf "password: %s\n" "$(jq -Rn "env.MONGO_ROOT_PASSWORD")" > /tmp/r.yaml
  h=mongo-headless.insightfulgames.svc.cluster.local
  mongorestore --config=/tmp/r.yaml --username="$MONGO_ROOT_USERNAME" --authenticationDatabase=admin \
    --host="rs0/mongo-0.$h:27017,mongo-1.$h:27017,mongo-2.$h:27017" --gzip --archive --drop --oplogReplay
  rm -f /tmp/r.yaml'
```
- Restaura también los usuarios: las contraseñas vuelven a ser las del momento del respaldo.
- `--oplogReplay` no se puede combinar con `--nsInclude`. Para recuperar una sola base, usar `--nsInclude='<base>.*'` sin `--oplogReplay`.

**Orden si se restauran varias:** MySQL, PostgreSQL y MongoDB. Como cada respaldo es de un momento distinto, puede haber usuarios sin perfil o
partidas sin contar en las estadísticas.

## 5. Limitaciones

- **PC-A guarda el único repositorio.** Si se pierde el equipo, se pierden los respaldos y su copia de las bases; quedan las de PC-B y PC-C.
  Es un riesgo aceptado.
- **Si PC-A está apagado a la hora prevista,** la tarea se ejecuta si vuelve antes de una hora; si no, se salta.
- **Nadie avisa si un respaldo falla.** Hay que mirar `kubectl get jobs`.

**Comprobado en contenedores:** respaldar y restaurar los tres motores, con todos los documentos o filas recuperados. La restauración se
probó con una base mínima. **Falta ensayarla en el clúster.**
