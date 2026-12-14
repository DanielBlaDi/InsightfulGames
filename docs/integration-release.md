# Despliegue y validación de la integración

La revisión combina Clúster, Replicación, Balanceo, Throttling, Service Discovery, Circuit Breaker, PGN y cuota autenticada. Prepare primero el [perfil K3s de la instalación](deployment.md) con sus credenciales, PVC, nombre MagicDNS y certificados existentes. Para validar esta revisión use un laboratorio distinto del clúster activo. Los comandos de publicación y aplicación se reservan para una operación autorizada.

## Imágenes y configuración

Actualice cinco imágenes. El WAF, ambos proxies, las bases, el broker y los workers pueden conservar las referencias fijadas. Auth crea la tabla auxiliar de cuota de forma idempotente en el primario MySQL. El gateway web necesita el adaptador PGN, ambos gateways incluyen Circuit Breaker y la consulta de cuota, Game Logic incluye Throttling y el modelo de importación, y el frontend incorpora los controles PGN. Las sondas de Game Logic se aplican con el Deployment. Los parámetros de Throttling y Circuit Breaker siguen en sus ConfigMaps. Mantenga el Secret JWT compartido, los permisos de Auth en MySQL y las NetworkPolicies de la instalación.

```bash
read -r -p 'Registro y espacio de imágenes (registro/espacio): ' IG_REGISTRY
IG_REV=$(git rev-parse --short=12 HEAD)
ig_image() { printf '%s/insightfulgames-%s:%s\n' "$IG_REGISTRY" "$1" "$IG_REV"; }
podman build -t "$(ig_image auth-component)" backend/auth-component
podman build -t "$(ig_image game-logic-component)" backend/GameLogic
podman build -t "$(ig_image api-gateway-component)" -f backend/api-gateway/Dockerfile backend
podman build -t "$(ig_image api-gateway-mobile)" -f backend/api-gateway-mobile/Dockerfile backend
podman build --format docker -t "$(ig_image frontend)" frontend
```

Con una sesión activa en el registro y permiso de escritura, publique las cinco etiquetas de la revisión.

```bash
for name in auth-component game-logic-component api-gateway-component api-gateway-mobile frontend; do
  podman push "$(ig_image "$name")" || break
done
```

Tras la publicación autorizada, capture los digests. El ejemplo usa el perfil de dos nodos. Para tres, cambie `--nodos` y seleccione el perfil según capacidad. Mantenga la partición MySQL en 1 si ésa es la política de la instalación.

```bash
umask 077
IG_RELEASE=$(mktemp -d)
read -r -p 'MagicDNS de PC-A en el entorno de destino: ' IG_A_DNS
for name in auth-component game-logic-component api-gateway-component api-gateway-mobile frontend; do
  ref=$(ig_image "$name")
  digest=$(skopeo inspect --format '{{.Digest}}' "docker://$ref") || exit 1
  printf '%s\t%s@%s\n' "$name" "${ref%:*}" "$digest"
done > "$IG_RELEASE/images.tsv"

python3 -B k8s/herramientas/preparar_perfil.py --nombre-pc-a "$IG_A_DNS" \
  --nodos 2 --perfil reducido --particion-mysql 1 --salida "$IG_RELEASE"
python3 -B - "$IG_RELEASE" <<'PY'
from pathlib import Path
import re
import sys
import yaml

root = Path(sys.argv[1])
images = dict(line.split("\t") for line in (root / "images.tsv").read_text().splitlines())
groups = {
    "auth": (("auth-component", "auth-config", "auth-component"),),
    "logic": (("game-logic-component", "game-logic-config", "game-logic-component"),),
    "gateways": (("api-gateway-component", "api-gateway-web-config", "api-gateway-component"),
                 ("api-gateway-mobile", "api-gateway-mobile-config", "api-gateway-mobile")),
    "frontend": (("frontend-component", "frontend-config", "frontend"),),
}
deployments = {deployment: images[image] for group in groups.values() for deployment, _, image in group}
if not all(re.fullmatch(r"[^\s]+@sha256:[0-9a-f]{64}", ref) for ref in deployments.values()):
    raise SystemExit("Las cinco referencias deben incluir digests del registro")
for path in sorted(root.glob("[0-5]-*.yaml")):
    docs = list(yaml.safe_load_all(path.read_text()))
    for doc in docs:
        name = doc["metadata"]["name"]
        if doc["kind"] == "Deployment" and name in deployments:
            pod = doc["spec"]["template"]["spec"]
            for container in pod["containers"] + pod.get("initContainers", []):
                container["image"] = deployments[name]
    path.write_text(yaml.safe_dump_all(docs, sort_keys=False, allow_unicode=True))
final = {(d["kind"], d["metadata"]["name"]): d for d in docs}
for name, group in groups.items():
    subset = [final[k] for deployment, config, _ in group
              for k in (("ConfigMap", config), ("Deployment", deployment))]
    (root / f"actualizar-{name}.yaml").write_text(yaml.safe_dump_all(subset, sort_keys=False, allow_unicode=True))
PY
python3 -B k8s/herramientas/verificar_imagenes.py "$IG_RELEASE/5-borde.yaml"
```

En un **clúster nuevo**, use los seis YAML modificados con los pasos de la [guía por etapas](deployment.md#4-aplicación-de-las-seis-etapas). En un **clúster existente**, use solo los cuatro paquetes de actualización. Compruebe primero nodos, contexto y suficiencia del almacenamiento. Conserve una copia privada de la revisión previa y de sus digests y ConfigMaps para revertir. El rollout de Auth debe terminar antes de arrancar los gateways nuevos.

```bash
kubectl --context "$IG_LAB" get nodes -o wide
lab() { kubectl --context "$IG_LAB" -n insightfulgames "$@"; }
ig_apply() {
  lab apply --dry-run=server --validate=strict -f "$IG_RELEASE/actualizar-$1.yaml" &&
    lab apply -f "$IG_RELEASE/actualizar-$1.yaml"
}
(
  set -e
  ig_apply auth
  lab rollout status deployment/auth-component --timeout=270s
  ig_apply logic
  lab rollout status deployment/game-logic-component --timeout=270s
  ig_apply gateways
  lab rollout status deployment/api-gateway-component --timeout=270s
  lab rollout status deployment/api-gateway-mobile --timeout=270s
  ig_apply frontend
  lab rollout status deployment/frontend-component --timeout=270s
  lab get deployment auth-component game-logic-component api-gateway-component api-gateway-mobile frontend-component
  lab get endpointslices -l kubernetes.io/service-name=game-logic-component
  lab get endpointslices -l kubernetes.io/service-name=api-gateway-component
)
```

Detenga la secuencia si falla un rollout. Verifique tres réplicas listas de Game Logic, tres gateways web, un gateway móvil, Auth listo y la entrada TLS disponible. Guarde la salida de estado y los digests del ensayo bajo `out/`. La configuración declarada del namespace y de las políticas debe concordar con los manifiestos.

## Secuencia de validación

Reserve cuentas distintas para los ensayos de escritura o deje recuperar la ventana de cuota. Ejecute las pruebas que interrumpen componentes en un laboratorio sin tráfico ajeno.

1. Compruebe nodos, DNS, volumen, entrada y permisos. Revise la [conectividad](testing-performance.md#clúster-y-segmentación) y la [matriz de seguridad](security.md#regresión-del-prototipo-3).
2. Compruebe cuota autenticada y PGN detrás del WAF. Conserve las respuestas del [ensayo de cuota](security.md#regresión-del-prototipo-3) y del [ensayo PGN](pgn.md#validación-reproducible) por separado. Verifique importación, reexportación, Tutor, permisos y estadísticas.
3. Pruebe [la sustitución del gateway](testing-performance.md#sustitución-de-una-réplica) y [el descubrimiento de Game Logic](service-discovery.md#ensayo-reproducible). Registre intervalos de convergencia y confirme la restauración de tres réplicas.
4. Compare [el balanceo de una y tres réplicas](../performance/load-balancer/README.md). Mantenga tasa, HTTPS y perfil constantes. Registre condiciones de red y tráfico por Pod.
5. Compare [Circuit Breaker](circuit-breaker.md#validación-en-k3s) activo e inactivo. Restaure los permisos y verifique recuperación por destino y por entrada.
6. Compare [Throttling](../performance/throttling/README.md#ejecutar-y-comparar) activo e inactivo con el mismo conjunto de cuentas. Registre por separado `RATE_LIMIT_EXCEEDED` y `TOO_MANY_REQUESTS`. Confirme que se recuperó la configuración original.

## Reversión

Si un ensayo se interrumpe, restaure primero la configuración temporal indicada por su protocolo. Los dos Deployments que cambian escala en los ensayos vuelven a tres réplicas. Use `lab rollout status` y los EndpointSlices para confirmar disponibilidad antes de abrir el siguiente ensayo.

Para revertir una actualización, utilice los cuatro paquetes archivados de una revisión que también aplique la cuota compartida. Aplíquelos y espere en el mismo orden, empezando por Auth. Conserve los PVC y la tabla de cuota. No vuelva a exponer una revisión de gateway que omita la cuota. Si la única revisión anterior carece de ese control, mantenga la entrada en mantenimiento durante la recuperación. En el laboratorio se puede cerrar temporalmente el acceso escalando `waf-web` y `waf-mobile` a cero. Restablezca una réplica de cada WAF solo después de verificar la revisión segura, la cuota y el acceso TLS.
