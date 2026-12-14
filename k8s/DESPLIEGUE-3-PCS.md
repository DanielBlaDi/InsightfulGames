# Ampliación a tres nodos

Parta de la [guía de despliegue](../docs/deployment.md). PC-A sigue alojando el plano de control y la entrada. PC-B y PC-C son agentes.

Configure Tailscale y el [cortafuegos](ACCESO.md#cortafuegos) para que PC-C alcance a los otros nodos. Transfiera el token de incorporación de la misma forma que para PC-B. En PC-C:

```bash
read -r -p 'IPv4 de Tailscale de PC-A: ' IG_A_IP
read -r -p 'Ruta privada del token: ' IG_TOKEN_FILE
sudo bash k8s/herramientas/instalar_nodo.sh pc-c --ip-pc-a "$IG_A_IP" --token-file "$IG_TOKEN_FILE"
```

Desde el equipo operador:

```bash
kubectl wait --for=condition=Ready node/pc-c --timeout=5m
export IG_RENDER_DIR=out/k8s-tres-nodos
python3 -B k8s/herramientas/preparar_perfil.py --nombre-pc-a "$IG_A_DNS" \
  --nodos 3 --perfil normal --salida "$IG_RENDER_DIR"
python3 -B k8s/herramientas/verificar_imagenes.py "$IG_RENDER_DIR/5-borde.yaml"
```

`IG_A_DNS` se define en la [guía principal](../docs/deployment.md#3-credenciales-imágenes-y-renderizado-temporal). El perfil normal despliega 38 Pods. Con `--perfil reducido` se despliegan 35 y se conservan tres miembros por conjunto MongoDB. Para una instalación nueva, aplique [las seis etapas](../docs/deployment.md#4-aplicación-de-las-seis-etapas).

## Ampliar un clúster con datos

Haga un respaldo y conserve los PVC y los Secrets. Aplique `1-datos.yaml` del perfil nuevo y espere a que arranque el tercer proceso de cada MongoDB. Si el conjunto ya existe, registre el nuevo miembro desde su primario. Ejemplo para las partidas:

```bash
NS=insightfulgames
kubectl -n "$NS" apply --dry-run=server --validate=strict -f "$IG_RENDER_DIR/1-datos.yaml"
kubectl -n "$NS" apply -f "$IG_RENDER_DIR/1-datos.yaml"
kubectl -n "$NS" get pods -l app.kubernetes.io/name=mongo
read -r -p 'Pod primario de MongoDB: ' PRIMARY
kubectl -n "$NS" exec "$PRIMARY" -c rs-init -- mongosh --quiet --nodb --eval '
  const admin = new Mongo("mongodb://127.0.0.1:27017/?directConnection=true").getDB("admin");
  admin.auth(process.env.MONGO_ROOT_USERNAME, process.env.MONGO_ROOT_PASSWORD);
  const member = "mongo-2.mongo-headless.insightfulgames.svc.cluster.local:27017";
  const current = admin.runCommand({replSetGetConfig: 1});
  if (!current.ok || !admin.runCommand({hello: 1}).isWritablePrimary) quit(1);
  const cfg = current.config;
  if (!cfg.members.some(m => m.host === member)) {
    cfg.members.push({_id: 1 + Math.max(...cfg.members.map(m => m._id)), host: member});
    cfg.version++;
    if (!admin.runCommand({replSetReconfig: cfg}).ok) quit(1);
  }
'
```

Para análisis, use el primario de `mongo-analysis` y el nombre `mongo-analysis-2.mongo-analysis-headless.insightfulgames.svc.cluster.local:27017`. Espere a que ambos miembros estén en `SECONDARY` y [verifique la sincronización](DATOS.md#verificación-de-mongodb) antes de continuar.
