# Ampliación de InsightfulGames a tres nodos K3s

La [guía de despliegue principal](../docs/deployment.md) documenta el procedimiento previo y la configuración observada en PC-A y PC-B. PC-C no estuvo disponible para los experimentos del Prototipo 4. Esta página describe el perfil de expansión.

| Perfil | Nodos necesarios | MongoDB por conjunto | MySQL y PostgreSQL por motor | Botcito de análisis | Pods finales |
|---|---:|---:|---:|---:|---:|
| Temporal | 2 | 2 | 2 | 2 | 33 |
| Reducido | 3 | 3 | 2 | 2 | 35 |
| Normal | 3 | 3 | 3 | 3 | 38 |

Los tres perfiles mantienen tres copias del gateway web. El perfil reducido conserva tres votantes en cada conjunto MongoDB. PC-A sigue como servidor, worker y punto de entrada. PC-B y PC-C son agentes. El cambio de perfil conserva un único plano de control.

## Añadir el agente

1. En PC-C, repita las [comprobaciones](../docs/deployment.md#1-dependencias-y-comprobaciones-de-los-equipos) con ambos pares, y registre su IPv4 Tailscale.
2. En PC-A añada los permisos para PC-C en la zona `ig-k3s`. En cada agente verifique con UFW los flujos Flannel y kubelet desde los pares. Revise la ACL de la tailnet para los tres equipos.
3. En PC-C siga los requisitos del [instalador](../docs/deployment.md#preparar-las-plantillas-con-las-direcciones-reales) y transfiera el token de incorporación a un archivo privado como en la unión de PC-B.
4. En PC-C ejecute la instalación con la IPv4 de PC-A. A continuación retorne a la terminal administrativa de PC-A y compruebe capacidad y almacenamiento.

```bash
# PC-C
sudo bash k8s/herramientas/instalar_nodo.sh pc-c --ip-pc-a "$IG_A_IP" \
  --token-file "$IG_JOIN_DIR/node-token"
sudo rm -f -- "$IG_JOIN_DIR/node-token"
rmdir -- "$IG_JOIN_DIR"

# PC-A
kubectl wait --for=condition=Ready node/pc-c --timeout=5m
kubectl get nodes -o wide
kubectl get storageclass
kubectl get nodes -o json > "$IG_SESSION/nodos.json"
python3 -B k8s/herramientas/capacidad.py --nodos-json "$IG_SESSION/nodos.json"
```

## Elegir y aplicar el perfil

En PC-A, exporte `IG_A_DNS` e `IG_ORIGIN` como en la [guía principal](../docs/deployment.md#3-credenciales-imágenes-y-renderizado-temporal). Renderice seis etapas con tres miembros por conjunto MongoDB y con el origen de PC-A. Sustituya `--perfil normal` por `--perfil reducido` para conservar dos instancias de MySQL, PostgreSQL y Botcito de análisis.

```bash
export IG_RENDER_DIR=out/k8s-tres-nodos
python3 -B k8s/herramientas/preparar_perfil.py --nombre-pc-a "$IG_A_DNS" \
  --nodos 3 --perfil normal --salida "$IG_RENDER_DIR"
python3 -B k8s/herramientas/verificar_imagenes.py "$IG_RENDER_DIR/5-borde.yaml"
```

Para una instalación nueva use los YAML resultantes en la [secuencia principal](../docs/deployment.md#4-aplicación-de-las-seis-etapas), con el conteo de Pods correspondiente al perfil elegido.

Para **ampliar un clúster inicializado**, mantenga los PVC y credenciales originales. Prepare y valide el cambio de StatefulSets y los ConfigMaps relacionados. Abra una ventana de mantenimiento y registre los nuevos Pods en el primario de cada conjunto MongoDB. Antes de declarar operativa la ampliación, verifique mayoría, secundario sincronizado, aplicaciones y nuevas ubicaciones. Aplique primero los objetos de datos del perfil ampliado y espere a que el nuevo proceso `mongod` de cada conjunto acepte conexiones. Su estado `Ready` puede depender de su incorporación al grupo. El siguiente bloque aplica la etapa de datos y comprueba ambos procesos. Requiere el `IG_RENDER_DIR` ampliado y la partición de MySQL que corresponda a la ventana de mantenimiento. Consulte primero el estado de [ambos conjuntos](DATOS.md#verificación-de-mongodb) e introduzca el nombre del Pod primario según el resultado para cada motor.

```bash
kubectl apply --dry-run=server --validate=strict -f "$IG_RENDER_DIR/1-datos.yaml"
kubectl apply -f "$IG_RENDER_DIR/1-datos.yaml"
for db in mongo mongo-analysis; do
  kubectl -n "$NS" get pods -l "app.kubernetes.io/name=$db" -o wide
  kubectl -n "$NS" exec "$db-2" -c rs-init -- mongosh --quiet --nodb --eval '
    const a = new Mongo("mongodb://127.0.0.1:27017/?directConnection=true").getDB("admin");
    if (!a.runCommand({hello: 1}).ok) quit(1);
  '
done
```

Cuando ambos procesos respondan y los nombres internos estén disponibles, registre los miembros que falten. Después compruebe el rollout de ambos StatefulSets, confirme los estados y la mayoría y continúe con las etapas acumulativas.

```bash
for db in mongo mongo-analysis; do
  read -r -p "Pod primario del conjunto $db: " primary
  case "$primary" in "$db-0"|"$db-1") ;; *) break ;; esac
  nuevo="$db-2.$db-headless.$NS.svc.cluster.local:27017"
  kubectl -n "$NS" exec "$primary" -c rs-init -- mongosh --quiet --nodb --eval '
    const a = new Mongo("mongodb://127.0.0.1:27017/?directConnection=true").getDB("admin");
    a.auth(process.env.MONGO_ROOT_USERNAME, process.env.MONGO_ROOT_PASSWORD);
    if (!a.runCommand({hello:1}).isWritablePrimary) quit(1);
    const current = a.runCommand({replSetGetConfig: 1});
    if (!current.ok) quit(1);
    const config = current.config;
    const host = "'"$nuevo"'";
    if (!config.members.some(m => m.host === host)) {
      config.members.push({_id: Math.max(...config.members.map(m => m._id)) + 1, host});
      config.version++;
      const r = a.runCommand({replSetReconfig: config});
      if (!r.ok) quit(1);
    }
  ' || break
done
```

Mantenga la partición de rollout de MySQL si todavía se necesita proteger al primario reparado y planifique su retirada aparte. [Ampliar un Replica Set](https://www.mongodb.com/docs/v7.0/tutorial/expand-replica-set/) · [Comprobación de bases](DATOS.md)

La [guía de pruebas de tres nodos](PRUEBAS-3-NODOS.md) conserva los experimentos propuestos. El [PDF de instalación anterior](GUIA-DESPLIEGUE-3-PCS.pdf) y su fuente `guia-pdf/` corresponden a la preparación histórica de la topología. Para el procedimiento operativo use la guía de despliegue principal.
