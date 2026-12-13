"""Validación ESTÁTICA de los manifiestos de k8s/. No necesita clúster ni lo contacta.

    pip install pyyaml
    python k8s/validar_k8s.py
    python k8s/validar_k8s.py --controles-negativos      # además, comprueba que cada regla detecta su error
    python k8s/validar_k8s.py --desplegable              # además, falla si quedan marcadores <PENDIENTE_...> que bloquean
                                                         # el despliegue (los de respaldos/ solo se informan)

Renderiza con herramientas/render.py: `kubectl kustomize` si kubectl está instalado; si no, un equivalente en Python.

Comprueba:
  Inventario   los 22 servicios de compose.yaml, con su tipo, réplicas, puerto e imagen.
  Pods         sin root, sin capabilities, sin enableServiceLinks; sondas contra endpoints que existen en el código;
               requests <= limits.
  Variables    cada variable de compose.yaml llega al contenedor; las secretas, solo desde un Secret documentado; los
               valores fijos no cambian salvo los de DIFERENCIAS.
  Red          todo denegado por defecto; la matriz CONEXIONES coincide con las reglas de entrada Y de salida; cada URL de
               un ConfigMap está permitida; solo los WAF usan NodePort.
  Datos        3 copias de cada base, una por nodo y con su volumen; Service del principal; mongo-analysis igual a mongo;
               esquemas SQL iguales a los de database/. RabbitMQ: clúster de 3 nodos con colas quorum por defecto.
  Etapas       acumulativas, y la última idéntica a k8s/. Cada carpeta aplicada sola deja todo en insightfulgames.
  Desarrollo   k8s/desarrollo/k3d (K3d local) fuera de k8s/ y de las etapas, sin dejar sus valores en ellas.
  Perfil       perfiles/reducido: las mismas etapas, con los mismos objetos; solo cambian réplicas y requests.
  Respaldos    fuera de las etapas, suspendidos y con la imagen de su base.
  Acceso       el origen público es el nombre MagicDNS de PC-A (no una IP), con el NodePort HTTPS.
  Marcadores   cada <PENDIENTE_...> está en PENDIENTES.md; ninguna IP en los manifiestos; en nodos/, solo IP de
               Tailscale y solo donde K3s las necesita (completar_marcadores.py las escribe).

NO sustituye a `kubectl apply --dry-run=server` ni a la prueba en el clúster.
"""

import argparse
import copy
import re
import sys
from pathlib import Path

import yaml

K8S = Path(__file__).resolve().parent
ROOT = K8S.parent
sys.path.insert(0, str(K8S / "herramientas"))
from render import RenderError, con_kubectl, pod_spec, render  # noqa: E402

NOMBRE = "app.kubernetes.io/name"
BACK = ROOT / "backend"
MARCADOR = re.compile(r"<PENDIENTE_[A-Z0-9_]+>")
CRED_RE = re.compile(r"(mongodb|amqp|mysql|postgres(ql)?)://[^<\s:\"']+:[^<@\s\"']+@")  # usuario:clave@ reales
# Únicas IP literales admitidas: valores por defecto de K3s, rango de Tailscale, bucle local y la versión del CRS no cuenta.
IPS = {"10.43.0.10", "10.42.0.0", "100.64.0.0", "127.0.0.1"}
APIS = {"v1", "apps/v1", "batch/v1", "policy/v1", "networking.k8s.io/v1"}

# nombre en Kubernetes -> carpeta, tipo, puerto del Pod, réplicas y (readiness, liveness, archivo con el endpoint).
# Una sonda None es una comprobación de otro tipo (TCP o exec) explicada en el manifiesto.
APPS = {
    "waf-web": ("waf", "Deployment", 8443, 1, "/healthz", "/healthz", None),
    "waf-mobile": ("waf", "Deployment", 8443, 1, "/healthz", "/healthz", None),
    "reverse-proxy-web": ("reverse-proxy", "Deployment", 8443, 1, "/health", "/health",
                          BACK / "reverse-proxy/nginx/web.conf.template"),
    "reverse-proxy-mobile": ("reverse-proxy", "Deployment", 8443, 1, "/health", "/health",
                             BACK / "reverse-proxy/nginx/mobile.conf.template"),
    "frontend-component": ("frontend", "Deployment", 8080, 1, "/health", "/health", ROOT / "frontend/server/index.js"),
    "api-gateway-component": ("api-gateway-web", "Deployment", 8080, 3, "/health", "/health", BACK / "api-gateway/main.py"),
    "api-gateway-mobile": ("api-gateway-mobile", "Deployment", 8090, 1, "/health", "/health",
                           BACK / "api-gateway-mobile/main.py"),
    "auth-component": ("auth", "Deployment", 8081, 1, "/ready", "/health", BACK / "auth-component/src/main"),
    "game-logic-component": ("game-logic", "Deployment", 8082, 3, "/ready", "/health", BACK / "GameLogic/src/main"),
    "single-player-component": ("single-player", "Deployment", 8083, 1, "/health", "/health", BACK / "GameService/src/main"),
    "multiplayer-component": ("multiplayer", "Deployment", 8084, 1, "/health", "/health",
                              BACK / "multiplayer-component/internal/httpapi/http.go"),
    "tutor-component": ("tutor", "Deployment", 8085, 1, "/health", None, BACK / "tutor-component/main.py"),
    "botcito-component": ("botcito", "Deployment", 8086, 3, "/health", "/health", BACK / "botcito-component/main.py"),
    "botcito-analysis-component": ("botcito", "Deployment", 8091, 3, "/health", "/health", BACK / "botcito-component/main.py"),
    "profile-stats-component": ("profile-stats", "Deployment", 8087, 1, "/ready", "/health",
                                BACK / "profile-stats-component/src/main"),
    "timeout-worker": ("timeout-worker", "Deployment", 8088, 1, "/health", "/health", BACK / "timeout-worker/src/main"),
    "analysis-worker": ("analysis-worker", "Deployment", 8089, 1, "/health", None, BACK / "analysis-worker/main.py"),
    "rabbitmq": ("rabbitmq", "StatefulSet", 5672, 3, None, None, None),
    "mongo": ("mongo", "StatefulSet", 27017, 3, None, None, None),
    "mongo-analysis": ("mongo-analysis", "StatefulSet", 27017, 3, None, None, None),
    "mysql": ("mysql", "StatefulSet", 3306, 3, None, None, None),
    "postgres-profile": ("postgres-profile", "StatefulSet", 5432, 3, None, None, None),
}
EN_COMPOSE = {"frontend-component": "frontend"}                 # el resto se llama igual
SIN_SERVICE = {"timeout-worker", "analysis-worker"}             # nadie los llama
UNA_SOLA_COPIA = {"single-player-component", "multiplayer-component", "timeout-worker", "analysis-worker"}  # Recreate
BASES = ["mongo", "mongo-analysis", "mysql", "postgres-profile"]
REPLICADOS = [n for n, a in APPS.items() if a[1] == "Deployment" and a[3] == 3]
NODEPORTS = {("waf-web", "http"): 30080, ("waf-web", "https"): 30443, ("waf-mobile", "https"): 30444}
# Se crean fuera de secrets.example.yaml (ACCESO.md, IMAGENES.md)
SECRETS_TLS = {"waf-tls", "reverse-proxy-web-tls", "reverse-proxy-mobile-tls"}
EXTERNOS_CM = {"ca-interna"}

# destino -> orígenes permitidos. Son las llamadas reales de compose.yaml; de aquí salen las reglas de entrada y de salida.
GATEWAYS = {"api-gateway-component", "api-gateway-mobile"}
CONEXIONES = {
    "reverse-proxy-web": {"waf-web"},
    "reverse-proxy-mobile": {"waf-mobile"},
    "frontend-component": {"reverse-proxy-web"},
    "api-gateway-component": {"reverse-proxy-web", "frontend-component"},
    "api-gateway-mobile": {"reverse-proxy-mobile"},
    "auth-component": GATEWAYS,
    "profile-stats-component": GATEWAYS,
    "tutor-component": GATEWAYS,
    "single-player-component": GATEWAYS,
    "multiplayer-component": {"api-gateway-component"},
    "botcito-component": {"api-gateway-component"},
    "game-logic-component": GATEWAYS | {"single-player-component", "multiplayer-component", "timeout-worker",
                                        "analysis-worker"},
    "botcito-analysis-component": {"analysis-worker"},
    "rabbitmq": {"auth-component", "game-logic-component", "single-player-component", "multiplayer-component",
                 "tutor-component", "profile-stats-component", "analysis-worker"},
    "mongo": {"game-logic-component", "mongo", "respaldo-mongo"},
    "mongo-analysis": {"tutor-component", "analysis-worker", "mongo-analysis", "respaldo-mongo-analysis"},
    "mysql": {"auth-component", "mysql", "respaldo-mysql"},
    "postgres-profile": {"profile-stats-component", "postgres-profile", "respaldo-postgres-profile"},
}
# Tráfico entre los miembros de un clúster que no usa el puerto de servicio: (origen, destino, puerto).
INTERNOS = {("rabbitmq", "rabbitmq", 4369), ("rabbitmq", "rabbitmq", 25672)}     # epmd y distribución de Erlang
RABBIT_DOMINIO = "rabbitmq-headless.insightfulgames.svc.cluster.local"
# Variables de compose.yaml que aquí cambian de valor o no existen, y por qué (VARIABLES.md las explica).
DIFERENCIAS = {
    ("waf-web", "SSL_REDIRECT_PORT"): "NodePort",
    ("waf-mobile", "SSL_REDIRECT_PORT"): "NodePort",
    ("reverse-proxy-web", "PUBLIC_HTTPS_PORT"): "NodePort",
    **{(b, v): "lo hace rs-init" for b in ("mongo", "mongo-analysis")
       for v in ("MONGO_INITDB_ROOT_USERNAME", "MONGO_INITDB_ROOT_PASSWORD", "MONGO_INITDB_DATABASE")},
}
SECRETA = re.compile(r"PASSWORD|_PASS\b|SECRET|USERNAME|_USER\b|^(MONGO|MONGO_ANALYSIS|RABBITMQ)_URL$")

PERFIL = "perfiles/reducido/etapas/"
CAMBIOS_PERFIL = {"mysql": 2, "postgres-profile": 2, "botcito-analysis-component": 2}   # réplicas en el perfil reducido
ORIGEN_RE = re.compile(r"https://(<PENDIENTE_NOMBRE_MAGICDNS_PC_A>|[a-z0-9-]+\.[a-z0-9-]+\.ts\.net):30443")
CAMPOS_IP_NODO = {"node-ip", "advertise-address", "tls-san", "server"}     # únicos campos de nodos/ con IP de Tailscale
TAILSCALE = re.compile(r"100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}")  # 100.64.0.0/10

ETAPAS = {
    "0-base": set(),
    "1-datos": {"rabbitmq", *BASES},
    "2-dominio": {"auth-component", "profile-stats-component", "botcito-component", "botcito-analysis-component",
                  "game-logic-component", "tutor-component"},
    "3-hubs-workers": UNA_SOLA_COPIA,
    "4-gateways-frontend": GATEWAYS | {"frontend-component"},
    "5-borde": {"reverse-proxy-web", "reverse-proxy-mobile", "waf-web", "waf-mobile"},
}


# --- utilidades ---------------------------------------------------------------------------------------------------------

def cpu(v):
    v = str(v)
    return float(v[:-1]) / 1000 if v.endswith("m") else float(v)


def mem(v):
    v = str(v)
    u = {"Ki": 2**10, "Mi": 2**20, "Gi": 2**30}
    return float(v[:-2]) * u[v[-2:]] if v[-2:] in u else float(v)


def key(d):
    return d["kind"], d["metadata"]["name"]


def casa(selector, labels):
    ok = all(labels.get(k) == v for k, v in (selector.get("matchLabels") or {}).items())
    for e in selector.get("matchExpressions") or []:
        ok = ok and e["operator"] == "In" and labels.get(e["key"]) in e["values"]
    return ok


def pod_labels(d):
    if d["kind"] == "Pod":
        return d["metadata"]["labels"]
    if d["kind"] == "CronJob":
        return d["spec"]["jobTemplate"]["spec"]["template"]["metadata"]["labels"]
    return d["spec"]["template"]["metadata"]["labels"]


def contenedores(s):
    return s["containers"] + (s.get("initContainers") or [])


def plantillas():
    docs = []
    for f in ("secrets.example.yaml", "mongo/secrets.example.yaml", "mongo-analysis/secrets.example.yaml"):
        docs += [d for d in yaml.safe_load_all((K8S / f).read_text(encoding="utf-8")) if d]
    return docs


def compose():
    return yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8-sig"))["services"]


def endpoint_existe(ruta, fuente):
    archivos = [fuente] if fuente.is_file() else [*fuente.rglob("*.java"), *fuente.rglob("*.go")]
    return any(re.search(rf"[\"' ]{ruta}[\"' ]", a.read_text(encoding="utf-8")) for a in archivos)


def pares(nps, sentido):
    """{(origen, destino, puerto)} autorizados por las políticas en un sentido, y las reglas que no son por nombre."""
    out, raras = set(), []
    for np in nps:
        sel = np["spec"]["podSelector"].get("matchLabels") or {}
        for r in np["spec"].get("ingress" if sentido == "Ingress" else "egress") or []:
            for otro in r.get("from" if sentido == "Ingress" else "to") or [{}]:
                ps = otro.get("podSelector") or {}
                ml, me = ps.get("matchLabels") or {}, ps.get("matchExpressions") or []
                nombres = [ml[NOMBRE]] if set(ml) == {NOMBRE} and not me else []
                if len(me) == 1 and not ml and me[0]["key"] == NOMBRE and me[0]["operator"] == "In":
                    nombres = me[0]["values"]
                if not nombres or set(otro) != {"podSelector"} or set(sel) != {NOMBRE} or not r.get("ports"):
                    raras.append((np["metadata"]["name"], otro, r.get("ports")))
                    continue
                for n in nombres:
                    a, b = (n, sel[NOMBRE]) if sentido == "Ingress" else (sel[NOMBRE], n)
                    out |= {(a, b, p["port"]) for p in r["ports"]}
    return out, raras


# --- comprobaciones -----------------------------------------------------------------------------------------------------

def comprobar(r):
    """r: {carpeta: documentos renderizados o None}; "." es k8s/ completo."""
    res = []

    def check(nombre, ok, detalle=""):
        res.append((nombre, bool(ok), detalle))

    docs, resp = r["."], r["respaldos"] or []
    por = lambda kind, ds=docs: {d["metadata"]["name"]: d for d in ds if d["kind"] == kind}
    cargas = {**por("Deployment"), **por("StatefulSet")}
    servicios, cms, nps = por("Service"), por("ConfigMap"), por("NetworkPolicy")
    tareas = por("CronJob", resp)
    todos = docs + resp
    texto = yaml.safe_dump_all(todos, allow_unicode=True, width=10**6)
    comp = compose()
    claves = {(d["metadata"]["name"], k) for d in plantillas() for k in d["stringData"]}

    # Inventario
    check("Inventario: k8s/ tiene exactamente los 22 servicios de compose.yaml",
          {EN_COMPOSE.get(n, n) for n in cargas} == set(comp) and len(cargas) == 22,
          {EN_COMPOSE.get(n, n) for n in cargas} ^ set(comp))
    check("Inventario: apiVersion conocidas (sin CRD ni APIs de otra distribución)", {d["apiVersion"] for d in todos} <= APIS)
    check("Inventario: sin Ingress, sin Secrets y sin objetos ajenos al namespace",
          not any(d["kind"] in ("Ingress", "Secret") for d in todos)
          and {d["metadata"].get("namespace") for d in todos if d["kind"] != "Namespace"} == {"insightfulgames"})
    check("Inventario: ninguna credencial en los manifiestos", not CRED_RE.search(texto))
    check("Inventario: las plantillas de Secrets solo contienen marcadores <...>",
          all("<" in v and not CRED_RE.search(v) for d in plantillas() for v in d["stringData"].values()))

    propias = set()
    for n, (carpeta, tipo, puerto, replicas, ready, live, fuente) in APPS.items():
        d = cargas.get(n)
        check(f"{n}: existe como {tipo}", d and d["kind"] == tipo)
        if not d:
            continue
        spec, s, labels = d["spec"], pod_spec(d), pod_labels(d)
        c = s["containers"][0]
        check(f"{n}: {replicas} réplica(s)", spec.get("replicas") == replicas, spec.get("replicas"))
        check(f"{n}: el selector coincide con las etiquetas del Pod y lleva su nombre",
              casa(spec["selector"], labels) and labels.get(NOMBRE) == n)
        puertos = {p["name"]: p["containerPort"] for p in c.get("ports", [])}
        check(f"{n}: escucha en {puerto}", puerto in puertos.values(), puertos)

        # Imagen
        ci, img = comp[EN_COMPOSE.get(n, n)]["image"], c["image"]
        if "@sha256:" in ci:
            check(f"{n}: misma imagen externa que compose.yaml, por digest", img == ci, img)
        else:
            base = ci.split(":")[0]
            propias.add(base)
            check(f"{n}: imagen docker.io/<espacio>/insightfulgames-{base}, con etiqueta que no es dev ni latest",
                  re.fullmatch(rf"docker\.io/[^/]+/insightfulgames-{base}:(?!dev$|latest$).+", img), img)
            check(f"{n}: imagePullSecrets dockerhub", s.get("imagePullSecrets") == [{"name": "dockerhub"}])
        check(f"{n}: los demás contenedores usan la misma imagen",
              all(x["image"] == img for x in contenedores(s)), [x["image"] for x in contenedores(s)])

        # Estrategia y reparto
        if tipo == "Deployment":
            est = spec.get("strategy", {})
            if n in UNA_SOLA_COPIA:
                check(f"{n}: Recreate (nunca dos a la vez en una actualización)", est.get("type") == "Recreate")
            else:
                check(f"{n}: RollingUpdate con maxUnavailable 0", est.get("rollingUpdate", {}).get("maxUnavailable") == 0)
        if n in ("single-player-component", "multiplayer-component"):
            tol = {t.get("key"): t for t in s.get("tolerations") or []}
            check(f"{n}: se reprograma en <= 60 s si cae su nodo",
                  all(0 < tol.get(k, {}).get("tolerationSeconds", 300) <= 60
                      for k in ("node.kubernetes.io/not-ready", "node.kubernetes.io/unreachable")))
        if n in REPLICADOS:
            t = s.get("topologySpreadConstraints") or []
            check(f"{n}: reparto entre nodos (maxSkew 1, hostname, ScheduleAnyway)",
                  len(t) == 1 and t[0]["maxSkew"] == 1 and t[0]["topologyKey"] == "kubernetes.io/hostname"
                  and t[0]["whenUnsatisfiable"] == "ScheduleAnyway" and casa(t[0]["labelSelector"], labels))
        pdb = [p for p in por("PodDisruptionBudget").values() if casa(p["spec"]["selector"], labels)]
        if replicas == 3:
            check(f"{n}: PodDisruptionBudget maxUnavailable 1", len(pdb) == 1 and pdb[0]["spec"].get("maxUnavailable") == 1)
        else:
            check(f"{n}: sin PodDisruptionBudget (con 1 réplica bloquearía el drenado)", not pdb)

        # Sondas
        check(f"{n}: startup, readiness y liveness", all(c.get(p) for p in ("startupProbe", "readinessProbe", "livenessProbe")))
        ruta = lambda p: ((c.get(p) or {}).get("httpGet") or {}).get("path")
        check(f"{n}: readiness {ready} y liveness {live} como está acordado",
              (ruta("readinessProbe"), ruta("livenessProbe")) == (ready, live), (ruta("readinessProbe"), ruta("livenessProbe")))
        if fuente:
            check(f"{n}: las rutas de las sondas existen en el código",
                  all(endpoint_existe(x, fuente) for x in {ready, live} - {None}))
        margen = lambda p: (c.get(p) or {}).get("periodSeconds", 10) * (c.get(p) or {}).get("failureThreshold", 3)
        check(f"{n}: >= 60 s para arrancar, y la liveness tolera más que la readiness",
              margen("startupProbe") >= 60 and margen("livenessProbe") > margen("readinessProbe"))

        # Variables
        cenv = {k: str(v) for k, v in (comp[EN_COMPOSE.get(n, n)].get("environment") or {}).items()}
        env, secretas, roto = {}, {}, []
        for x in s["containers"]:
            for e in x.get("envFrom", []):
                env.update(cms.get(e["configMapRef"]["name"], {}).get("data", {}))
            for e in x.get("env", []):
                vf = e.get("valueFrom", {})
                if "secretKeyRef" in vf:
                    secretas[e["name"]] = (vf["secretKeyRef"]["name"], vf["secretKeyRef"]["key"])
                elif "configMapKeyRef" in vf:
                    cm = cms.get(vf["configMapKeyRef"]["name"], {}).get("data", {})
                    if vf["configMapKeyRef"]["key"] not in cm:
                        roto.append(vf["configMapKeyRef"])
                    env[e["name"]] = cm.get(vf["configMapKeyRef"]["key"])
                elif "value" in e:
                    env[e["name"]] = e["value"]
        faltan = {k for k in cenv if k not in env and k not in secretas and (n, k) not in DIFERENCIAS}
        check(f"{n}: recibe todas las variables de compose.yaml", not faltan and not roto, sorted(faltan) or roto)
        check(f"{n}: las variables secretas solo llegan de un Secret documentado",
              not [k for k in env if SECRETA.search(k)] and set(secretas.values()) <= claves,
              [k for k in env if SECRETA.search(k)] or set(secretas.values()) - claves)
        check(f"{n}: los valores fijos de compose.yaml no cambian",
              all(env[k] == v for k, v in cenv.items() if k in env and "${" not in v and (n, k) not in DIFERENCIAS),
              {k: (env[k], v) for k, v in cenv.items() if k in env and "${" not in v and env[k] != v})

        # Service
        sv = [x for x in servicios.values() if casa({"matchLabels": {k: v for k, v in x["spec"]["selector"].items()
              if k != "statefulset.kubernetes.io/pod-name"}}, labels)]
        check(f"{n}: " + ("sin Service (nadie lo llama)" if n in SIN_SERVICE else "con Service hacia un puerto que existe"),
              not sv if n in SIN_SERVICE else sv and all(p["targetPort"] in puertos for x in sv for p in x["spec"]["ports"]))

    check("Inventario: 15 imágenes propias", len(propias) == 15, sorted(propias))
    for nombre, x in servicios.items():
        elegidos = [n for n, d in cargas.items() if casa({"matchLabels": {k: v for k, v in x["spec"]["selector"].items()
                    if k != "statefulset.kubernetes.io/pod-name"}}, pod_labels(d))]
        check(f"Service {nombre}: selecciona un solo componente", len(elegidos) == 1, elegidos)

    # Todos los Pods, también los de respaldo
    cm_todos = set(cms) | set(por("ConfigMap", resp)) | EXTERNOS_CM
    for n, d in {**cargas, **tareas}.items():
        s = pod_spec(d)
        sc = s.get("securityContext") or {}
        check(f"{n}: sin root, con uid numérico y seccomp RuntimeDefault",
              sc.get("runAsNonRoot") is True and sc.get("runAsUser", 0) > 0
              and (sc.get("seccompProfile") or {}).get("type") == "RuntimeDefault")
        check(f"{n}: sin escalada de privilegios ni capabilities en ningún contenedor",
              all((c.get("securityContext") or {}).get("allowPrivilegeEscalation") is False
                  and (c["securityContext"].get("capabilities") or {}).get("drop") == ["ALL"]
                  and not c["securityContext"].get("privileged") for c in contenedores(s)))
        check(f"{n}: sin token de la API ni variables de Services",
              s.get("automountServiceAccountToken") is False and s.get("enableServiceLinks") is False)
        check(f"{n}: sin acceso al nodo (hostPath, hostNetwork, hostPort)",
              not s.get("hostNetwork") and not s.get("hostPID") and not any(v.get("hostPath") for v in s.get("volumes", []))
              and not any("hostPort" in p for c in contenedores(s) for p in c.get("ports", [])))
        rec = [(c.get("resources") or {}) for c in contenedores(s)]
        check(f"{n}: requests <= limits en todos los contenedores",
              all({"cpu", "memory"} <= set(x.get("requests") or {}) and {"cpu", "memory"} <= set(x.get("limits") or {})
                  and cpu(x["requests"]["cpu"]) <= cpu(x["limits"]["cpu"])
                  and mem(x["requests"]["memory"]) <= mem(x["limits"]["memory"]) for x in rec))
        refs = {v["configMap"]["name"] for v in s.get("volumes", []) if "configMap" in v}
        refs |= {e["configMapRef"]["name"] for c in contenedores(s) for e in c.get("envFrom", []) if "configMapRef" in e}
        sec = {v["secret"]["secretName"] for v in s.get("volumes", []) if "secret" in v}
        sk = {(e["valueFrom"]["secretKeyRef"]["name"], e["valueFrom"]["secretKeyRef"]["key"]) for c in contenedores(s)
              for e in c.get("env", []) if "secretKeyRef" in e.get("valueFrom", {})}
        check(f"{n}: sus ConfigMaps existen y sus Secrets están documentados",
              refs <= cm_todos and sec <= {a for a, _ in claves} | SECRETS_TLS and sk <= claves,
              (refs - cm_todos) | (sec - {a for a, _ in claves} - SECRETS_TLS) | (sk - claves))
        vols = {v["name"] for v in s.get("volumes", [])}
        vols |= {v["metadata"]["name"] for v in d["spec"].get("volumeClaimTemplates") or []}
        check(f"{n}: cada volumen montado está declarado",
              {m["name"] for c in contenedores(s) for m in c.get("volumeMounts", [])} <= vols)

    # Red
    den = nps.get("denegar-por-defecto", {}).get("spec", {})
    check("Red: todo denegado por defecto, entrada y salida",
          den.get("podSelector") == {} and set(den.get("policyTypes", [])) == {"Ingress", "Egress"}
          and not den.get("ingress") and not den.get("egress"))
    dns = nps.get("permitir-dns", {}).get("spec", {})
    check("Red: DNS permitido solo hacia CoreDNS, por UDP y TCP",
          dns.get("podSelector") == {} and len(dns.get("egress", [])) == 1
          and {(p["protocol"], p["port"]) for p in dns["egress"][0]["ports"]} == {("UDP", 53), ("TCP", 53)}
          and all({"namespaceSelector", "podSelector"} == set(t) for t in dns["egress"][0]["to"]))
    resto = [v for k, v in nps.items() if k not in ("denegar-por-defecto", "permitir-dns")] + list(por("NetworkPolicy", resp).values())
    check("Red: cada política declara su sentido", all(
        ("Ingress" in p["spec"]["policyTypes"]) == ("ingress" in p["spec"])
        and ("Egress" in p["spec"]["policyTypes"]) == ("egress" in p["spec"]) for p in resto))
    esperado = {(o, dst, APPS[dst][2]) for dst, os in CONEXIONES.items() for o in os} | INTERNOS
    for sentido, nombre in (("Ingress", "entrada"), ("Egress", "salida")):
        obs, raras = pares(resto, sentido)
        check(f"Red: las reglas de {nombre} son exactamente la matriz CONEXIONES ({len(esperado)} pares)",
              obs == esperado, sorted(obs ^ esperado))
        if sentido == "Ingress":
            check("Red: al WAF solo se entra desde el rango de Tailscale; ninguna otra regla es por IP",
                  {x[0] for x in raras} == {"waf-web-ingress", "waf-mobile-ingress"}
                  and all(x[1] == {"ipBlock": {"cidr": "100.64.0.0/10"}} and x[2] for x in raras), raras)
        else:
            check("Red: ningún Pod sale fuera del clúster", not raras, raras)
    malas = []
    for n, d in cargas.items():
        for c in pod_spec(d)["containers"]:
            for e in c.get("envFrom", []):
                for k, v in cms.get(e["configMapRef"]["name"], {}).get("data", {}).items():
                    if k.endswith(("_URL", "_UPSTREAM")) or k == "BACKEND":
                        m = re.search(r"(?:://)?([a-z-]+)(?:\.insightfulgames\.svc\.cluster\.local)?:(\d+)", v.split("//")[-1])
                        svc = servicios.get(m[1]) if m else None
                        if not svc or int(m[2]) not in [p["port"] for p in svc["spec"]["ports"]] \
                                or n not in CONEXIONES.get(m[1], ()):
                            malas.append((n, k, v))
    check("Red: cada URL de un ConfigMap apunta a un Service y puerto que existen y está permitida", not malas, malas)
    np_vistos = {(n, p["name"]): p["nodePort"] for n, x in servicios.items() for p in x["spec"]["ports"] if "nodePort" in p}
    check("Acceso: los únicos NodePort son los de los WAF", np_vistos == NODEPORTS, np_vistos)
    check("Acceso: todos los demás Services son ClusterIP, y los NodePort conservan la IP del cliente",
          all(x["spec"].get("externalTrafficPolicy") == "Local" and x["spec"]["type"] == "NodePort" if n.startswith("waf-")
              else x["spec"].get("type", "ClusterIP") == "ClusterIP" for n, x in servicios.items()))
    for n in ("waf-web", "waf-mobile"):
        check(f"Acceso: {n} solo en PC-A", n in cargas
              and pod_spec(cargas[n]).get("nodeSelector") == {"insightfulgames.io/entrada": "true"})
    wcm = {n: cms.get(f"{n}-config", {}).get("data", {}) for n in ("waf-web", "waf-mobile", "reverse-proxy-web")}
    check("Acceso: las redirecciones y el origen público usan el NodePort HTTPS",
          (wcm["waf-web"].get("SSL_REDIRECT_PORT"), wcm["waf-mobile"].get("SSL_REDIRECT_PORT"),
           wcm["reverse-proxy-web"].get("PUBLIC_HTTPS_PORT")) == ("30443", "30444", "30443")
          and all(v.endswith(":30443") for v in cms["insightfulgames-acceso"]["data"].values()))
    acceso = cms.get("insightfulgames-acceso", {}).get("data", {})
    check("Acceso: el origen público es el nombre MagicDNS de PC-A, el del certificado (no una IP)",
          set(acceso) == {"WS_ALLOWED_ORIGINS", "CORS_ORIGINS"} and len(set(acceso.values())) == 1
          and all(ORIGEN_RE.fullmatch(v) for v in acceso.values()), acceso)
    origen = {n: [e["valueFrom"]["configMapKeyRef"] for e in pod_spec(cargas[n])["containers"][0].get("env", [])
                  if e["name"] == "WS_ALLOWED_ORIGINS"] for n in
              ("api-gateway-component", "single-player-component", "multiplayer-component") if n in cargas}
    check("Acceso: gateway web y hubs comparten un único WS_ALLOWED_ORIGINS",
          len(origen) == 3 and all(v == [{"name": "insightfulgames-acceso", "key": "WS_ALLOWED_ORIGINS"}] for v in origen.values()))

    # Datos
    for n in BASES + ["rabbitmq"]:
        d = cargas.get(n)
        if not d:
            continue
        vct = d["spec"].get("volumeClaimTemplates") or []
        check(f"{n}: un volumen propio por instancia", len(vct) == 1 and vct[0]["spec"]["accessModes"] == ["ReadWriteOnce"]
              and vct[0]["spec"]["resources"]["requests"].get("storage"))
        h = servicios.get(d["spec"]["serviceName"], {}).get("spec", {})
        check(f"{n}: Service headless con publishNotReadyAddresses",
              h.get("clusterIP") == "None" and h.get("publishNotReadyAddresses") is True)
        a = (pod_spec(d).get("affinity") or {}).get("podAntiAffinity", {}).get("requiredDuringSchedulingIgnoredDuringExecution") or []
        check(f"{n}: antiafinidad OBLIGATORIA (una instancia por nodo)",
              any(t["topologyKey"] == "kubernetes.io/hostname" and casa(t["labelSelector"], pod_labels(d)) for t in a))
    rb = cargas.get("rabbitmq")
    if rb:
        s = pod_spec(rb)
        c = s["containers"][0]
        datos = cms.get("rabbitmq-config", {}).get("data", {})
        conf, arranque = datos.get("20-cluster.conf", ""), datos.get("arranque.sh", "")
        env = {e["name"]: e.get("value") or e.get("valueFrom") for e in c.get("env", [])}
        montado = {m.get("subPath"): m["mountPath"] for m in c.get("volumeMounts", []) if m["name"] == "config"}
        check("rabbitmq: los 3 nodos se descubren por su nombre estable del Service headless",
              f"{rb['spec']['serviceName']}.insightfulgames.svc.cluster.local" == RABBIT_DOMINIO
              and "peer_discovery_backend = classic_config" in conf
              and set(re.findall(r"classic_config\.nodes\.\d+ = (\S+)", conf)) == {f"rabbit@rabbitmq-{i}.{RABBIT_DOMINIO}"
                                                                               for i in range(3)}
              and env.get("RABBITMQ_NODENAME") == f"rabbit@$(MY_POD_NAME).{RABBIT_DOMINIO}"
              and env.get("RABBITMQ_USE_LONGNAME") == "true"
              and env.get("MY_POD_NAME") == {"fieldRef": {"fieldPath": "metadata.name"}})
        check("rabbitmq: arranque en paralelo; un nodo aislado se detiene (pause_minority)",
              rb["spec"].get("podManagementPolicy") == "Parallel" and "cluster_partition_handling = pause_minority" in conf)
        ini = " ".join(" ".join(x.get("command") or []) for x in s.get("initContainers") or [])
        check("rabbitmq: la cookie de Erlang sale de su Secret y se copia a $HOME con modo 600",
              "/var/lib/rabbitmq/.erlang.cookie" in ini and "chmod 600" in ini
              and any((v.get("secret") or {}).get("secretName") == "rabbitmq-erlang-cookie" for v in s.get("volumes", [])))
        check("rabbitmq: la configuración se suma a la de la imagen (subPath en conf.d) y arranca con arranque.sh",
              montado.get("20-cluster.conf") == "/etc/rabbitmq/conf.d/20-cluster.conf"
              and c.get("command") == ["bash", montado.get("arranque.sh")]
              and arranque.rstrip().endswith("exec docker-entrypoint.sh rabbitmq-server"))
        check("rabbitmq: un volumen vacío espera al clúster y olvida su identidad anterior; nunca funda otro salvo rabbitmq-0",
              "forget_cluster_node" in arranque and '"${MY_POD_NAME##*-}" = 0' in arranque)
        check("rabbitmq: listo solo en el clúster y con colas quorum por defecto en el vhost /",
              "update_vhost_metadata / --default-queue-type quorum" in arranque and '"$(miembros)" -ge 2' in arranque
              and "/tmp/quorum-por-defecto" in " ".join(c["readinessProbe"]["exec"]["command"])
              and "/tmp/quorum-por-defecto" in arranque)
        check("rabbitmq: las colas quorum recuperan su tercera copia y un drenado no les quita la mayoría",
              "continuous_membership_reconciliation.enabled = true" in conf
              and "target_group_size = 3" in conf
              and "await_online_quorum_plus_one" in " ".join(c["lifecycle"]["preStop"]["exec"]["command"]))
    for n in ("mysql", "postgres-profile"):
        principales = {e["value"] for c in contenedores(pod_spec(cargas[n])) for e in c.get("env", []) if e["name"] == "PRINCIPAL"}
        check(f"{n}: el Service que usa la aplicación apunta solo a la instancia PRINCIPAL",
              principales == {servicios.get(n, {}).get("spec", {}).get("selector", {}).get("statefulset.kubernetes.io/pod-name")},
              principales)
    for n in ("mongo", "mongo-analysis"):
        check(f"{n}: sin Service con IP virtual (el driver debe conocer los tres miembros)", n not in servicios)
        m = pod_spec(cargas[n])["containers"][0]
        check(f"{n}: --replSet=rs0, --keyFile y sin MONGO_INITDB_*", {"--replSet=rs0"} <= set(m["args"])
              and any(a.startswith("--keyFile=") for a in m["args"])
              and not any(e["name"].startswith("MONGO_INITDB") for e in m.get("env", [])))
        js = cms.get(f"{n}-rs-init", {}).get("data", {}).get("rs-init.js", "")
        check(f"{n}: rs-init inicia los 3 miembros por su nombre estable",
              "replSetInitiate" in js and "[0, 1, 2]" in js and f"{n}-${{i}}.{n}-headless" in js)
        url = [v for d in plantillas() for k, v in d["stringData"].items()
               if k in ("MONGO_URL", "MONGO_ANALYSIS_URL") and f"@{n}-0." in v]
        check(f"{n}: las URL de la plantilla llevan los 3 miembros, replicaSet y w=majority",
              url and all(all(f"{n}-{i}.{n}-headless:27017" in u for i in range(3)) and "replicaSet=rs0" in u
                          and "w=majority" in u for u in url))
    norm = lambda ds: sorted(yaml.safe_dump(d) for d in ds)
    a = [d for d in r["mongo"] or [] if d["kind"] != "NetworkPolicy"]
    b = [d for d in r["mongo-analysis"] or [] if d["kind"] != "NetworkPolicy"]
    traducido = [yaml.safe_load(yaml.safe_dump(d, allow_unicode=True).replace("mongo-analysis", "mongo")
                                .replace("analysis-db", "game-logic-db")) for d in b]
    check("mongo-analysis: igual que mongo salvo los nombres", a and norm(a) == norm(traducido))
    for copia, original in (("mysql/01-init.sql", "database/auth/01-init.sql"),
                            ("postgres-profile/01-init.sql", "database/profile/01-init.sql")):
        check(f"{copia}: igual que {original}", (K8S / copia).read_bytes() == (ROOT / original).read_bytes())

    # Respaldos
    check("Respaldos: no están en k8s/ ni en las etapas (faltan horarios y retención)", not por("CronJob"))
    check("Respaldos: uno por base, suspendido y con la imagen de su base",
          set(tareas) == {f"respaldo-{b}" for b in BASES}
          and all(t["spec"].get("suspend") is True and t["spec"]["concurrencyPolicy"] == "Forbid"
                  and pod_spec(t)["containers"][0]["image"] == pod_spec(cargas[n[9:]])["containers"][0]["image"]
                  for n, t in tareas.items()))
    check("Respaldos: solo en PC-A", all(pod_spec(t).get("nodeSelector") == {"insightfulgames.io/respaldos": "true"}
                                         for t in tareas.values()))

    # Etapas
    previos, objetos = set(), set()
    for e, nuevos in ETAPAS.items():
        ds = r.get("etapas/" + e)
        check(f"Etapa {e}: se renderiza", ds is not None)
        if ds is None:
            continue
        previos |= nuevos
        check(f"Etapa {e}: los componentes de las anteriores más {len(nuevos)}",
              {d["metadata"]["name"] for d in ds if d["kind"] in ("Deployment", "StatefulSet")} == previos)
        check(f"Etapa {e}: no retira nada de la anterior", objetos <= {key(d) for d in ds})
        objetos = {key(d) for d in ds}
    check("Etapa 5-borde: idéntica a k8s/", r.get("etapas/5-borde") is not None and norm(r["etapas/5-borde"]) == norm(docs))

    # Perfil reducido: mismas etapas y objetos; solo réplicas y requests
    def sin_capacidad(d):
        d = copy.deepcopy(d)
        if d["kind"] in ("Deployment", "StatefulSet"):
            d["spec"].pop("replicas", None)
        for c in contenedores(pod_spec(d)) if pod_spec(d) else []:
            c.get("resources", {}).pop("requests", None)
        return d

    def requests(ds):
        return {(d["metadata"]["name"], c["name"]): c.get("resources", {}).get("requests", {})
                for d in ds if pod_spec(d) for c in contenedores(pod_spec(d))}

    for e in ETAPAS:
        p, o = r.get(PERFIL + e), r.get("etapas/" + e)
        check(f"Perfil reducido {e}: se renderiza", p is not None)
        if p is None or o is None:
            continue
        check(f"Perfil reducido {e}: los mismos objetos que la etapa, y solo cambian réplicas y requests",
              norm([sin_capacidad(d) for d in p]) == norm([sin_capacidad(d) for d in o]))
        rep = lambda ds: {d["metadata"]["name"]: d["spec"].get("replicas") for d in ds
                          if d["kind"] in ("Deployment", "StatefulSet")}
        esperado = {n: CAMBIOS_PERFIL.get(n, v) for n, v in rep(o).items()}
        check(f"Perfil reducido {e}: MySQL, PostgreSQL y Botcito de análisis con 2 réplicas; el resto como la etapa",
              rep(p) == esperado, {n: (v, esperado[n]) for n, v in rep(p).items() if v != esperado.get(n)})
        rp, ro = requests(p), requests(o)
        check(f"Perfil reducido {e}: ningún request sube y todos siguen <= limits",
              all(cpu(rp[k].get("cpu", 0)) <= cpu(v.get("cpu", 0)) and mem(rp[k].get("memory", 0)) <= mem(v.get("memory", 0))
                  for k, v in ro.items() if k in rp)          # objetos de más o de menos: los detecta la comprobación anterior
              and all(cpu(c["resources"]["requests"]["cpu"]) <= cpu(c["resources"]["limits"]["cpu"])
                      and mem(c["resources"]["requests"]["memory"]) <= mem(c["resources"]["limits"]["memory"])
                      for d in p if pod_spec(d) for c in contenedores(pod_spec(d))))
    for carpeta in sorted({a[0] for a in APPS.values()} | {"comun", "respaldos", "pruebas/conectividad"}):
        check(f"k8s/{carpeta}: se puede renderizar sola", r.get(carpeta) is not None)
        # "kubectl apply -k k8s/<carpeta>" sin namespace: en la carpeta dejaría los objetos en el del contexto.
        check(f"k8s/{carpeta}: aplicada sola, todo queda en el namespace insightfulgames",
              r.get(carpeta) is not None and all(d["metadata"].get("namespace") == "insightfulgames"
                                                 for d in r[carpeta] if d["kind"] != "Namespace"))

    # Desarrollo en K3d local: separado de la configuración de los tres nodos
    dev = r.get("desarrollo/k3d") or []
    dev_cargas = {d["metadata"]["name"]: d for d in dev if d["kind"] == "Deployment"}
    check("Desarrollo K3d: se renderiza con el gateway web y Botcito, imágenes locales :dev y sin credencial del registro",
          set(dev_cargas) == {"api-gateway-component", "botcito-component", "botcito-analysis-component"}
          and all(pod_spec(d)["containers"][0]["image"] == f"{n}:dev" and "imagePullSecrets" not in pod_spec(d)
                  for n, d in dev_cargas.items()))
    propios = {key(d) for d in dev if d["metadata"]["name"].startswith("desarrollo-")}
    check("Desarrollo K3d: nada suyo en k8s/ ni en las etapas, y el origen local no llega a k8s/",
          bool(propios) and not any(propios & {key(d) for d in (r.get(c) or [])}
                                    for c in [".", *("etapas/" + e for e in ETAPAS)])
          and "localhost" not in str(cms.get("insightfulgames-acceso", {}).get("data")))

    # Pods de prueba
    pr = r.get("pruebas/conectividad") or []
    check("Pruebas: los Pods de conectividad no reciben tráfico de ningún Service ni están en una etapa",
          len(pr) == 3 and not any(casa({"matchLabels": x["spec"]["selector"]}, pod_labels(p)) for p in pr
                                   for x in servicios.values()) and not any(key(p) in objetos for p in pr))
    check("Pruebas: sin root y con plazo máximo de vida",
          all(p["spec"]["securityContext"].get("runAsNonRoot") is True and p["spec"].get("activeDeadlineSeconds") for p in pr))

    # Marcadores, IP y documentos
    pend = K8S / "PENDIENTES.md"
    doc = pend.read_text(encoding="utf-8") if pend.is_file() else ""
    nodos = {f.name: f.read_text(encoding="utf-8") for f in sorted((K8S / "nodos").glob("*.yaml"))}
    marcas = set(MARCADOR.findall(texto + "".join(nodos.values())))
    # Los de respaldos/ no bloquean el despliegue (están fuera de las etapas); los de k8s/ y nodos/, sí.
    bloquean = set(MARCADOR.findall(yaml.safe_dump_all(docs, allow_unicode=True, width=10**6) + "".join(nodos.values())))
    check("Marcadores: todos están explicados en PENDIENTES.md", marcas <= set(MARCADOR.findall(doc)),
          sorted(marcas - set(MARCADOR.findall(doc))))
    ip_re = r"(?<![\d.-])\d{1,3}(?:\.\d{1,3}){3}(?![\d.])"
    ips = set(re.findall(ip_re, texto)) - IPS
    check("Marcadores: ninguna IP escrita a mano en los manifiestos", not ips, ips)
    conf = {n: yaml.safe_load(t) for n, t in nodos.items()}
    # En nodos/ las IP de Tailscale sustituyen a los marcadores (completar_marcadores.py): solo ahí y solo de 100.64.0.0/10
    malas = [(n, k, ip) for n, c in conf.items() for k, v in c.items()
             for ip in set(re.findall(ip_re, yaml.safe_dump(v))) - IPS
             if k not in CAMPOS_IP_NODO or not TAILSCALE.fullmatch(ip)]
    check("Nodos: solo IP de Tailscale (100.64.0.0/10), y solo en node-ip, advertise-address, tls-san y server",
          not malas, malas)
    a = conf.get("pc-a.config.yaml", {})
    check("Nodos: PC-B y PC-C se unen a la IP de PC-A, que es también su advertise-address y está en tls-san",
          a.get("advertise-address") == a.get("node-ip") and a.get("tls-san") == [a.get("node-ip")]
          and all(conf.get(f, {}).get("server") == f"https://{a.get('node-ip')}:6443"
                  for f in ("pc-b.config.yaml", "pc-c.config.yaml")))
    check("Nodos: 3 plantillas; NodePort y red de Pods solo por Tailscale; sin Traefik ni ServiceLB", len(conf) == 3
          and all(c["kube-proxy-arg"] == ["nodeport-addresses=100.64.0.0/10"] and c["flannel-iface"] == "tailscale0"
                  and "token" not in c for c in conf.values())
          and set(conf["pc-a.config.yaml"]["disable"]) == {"traefik", "servicelb"})
    check("Almacenamiento: sin storageClassName fija (decisión pendiente)", "storageClassName" not in texto)
    citados = {m for f in [*K8S.rglob("*.yaml"), *K8S.rglob("*.py"), *K8S.rglob("*.ps1"), *K8S.rglob("*.sh")]
               for m in re.findall(r"\b[A-Z0-9][A-Z0-9-]*\.md\b", f.read_text(encoding="utf-8-sig"))}  # admite PRUEBAS-3-NODOS.md
    check("Documentos: existen todos los que citan los manifiestos", all((K8S / m).is_file() for m in citados),
          sorted(m for m in citados if not (K8S / m).is_file()))
    return res, (sorted(bloquean), sorted(marcas - bloquean))


# --- controles negativos ------------------------------------------------------------------------------------------------

def obj(r, kind, n, carpeta="."):
    return next(d for d in r[carpeta] if key(d) == (kind, n))


def carga(r, n):
    return obj(r, APPS[n][1], n)


def podde(r, n):
    return pod_spec(carga(r, n))


def ctr(r, n):
    return podde(r, n)["containers"][0]


def quitar(r, kind, n, carpeta="."):
    r[carpeta].remove(obj(r, kind, n, carpeta))


NEGATIVOS = [
    ("falta un servicio", lambda r: quitar(r, "Deployment", "tutor-component")),
    ("2 réplicas en el gateway web", lambda r: carga(r, "api-gateway-component")["spec"].update(replicas=2)),
    ("Multiplayer con 3 réplicas", lambda r: carga(r, "multiplayer-component")["spec"].update(replicas=3)),
    ("Single Player con RollingUpdate", lambda r: carga(r, "single-player-component")["spec"].update(strategy={"type": "RollingUpdate"})),
    ("Multiplayer sin tolerations", lambda r: podde(r, "multiplayer-component").pop("tolerations")),
    ("Game Logic puede acumularse en un nodo", lambda r: podde(r, "game-logic-component").pop("topologySpreadConstraints")),
    ("PDB en un servicio de 1 réplica", lambda r: obj(r, "PodDisruptionBudget", "game-logic-component")["spec"]["selector"]
     .update(matchLabels={NOMBRE: "auth-component"})),
    ("imagen con etiqueta dev", lambda r: ctr(r, "auth-component").update(image="docker.io/x/insightfulgames-auth-component:dev")),
    ("otra versión de MySQL", lambda r: ctr(r, "mysql").update(image="mysql:9")),
    ("readiness de Game Logic en /health", lambda r: ctr(r, "game-logic-component")["readinessProbe"]["httpGet"].update(path="/health")),
    ("liveness del Tutor en /health (depende de MongoDB)", lambda r: ctr(r, "tutor-component").update(
        livenessProbe={"httpGet": {"path": "/health", "port": "http"}, "failureThreshold": 9})),
    ("sin startupProbe en Auth", lambda r: ctr(r, "auth-component").pop("startupProbe")),
    ("requests > limits", lambda r: ctr(r, "mysql")["resources"]["requests"].update(memory="8Gi")),
    ("falta TUTOR_URL en el gateway", lambda r: obj(r, "ConfigMap", "api-gateway-web-config")["data"].pop("TUTOR_URL")),
    ("ENGINE_ROLE cambiado", lambda r: obj(r, "ConfigMap", "botcito-analysis-config")["data"].update(ENGINE_ROLE="game")),
    ("JWT_SECRET en un ConfigMap", lambda r: obj(r, "ConfigMap", "auth-config")["data"].update(JWT_SECRET="x" * 40)),
    ("credenciales en una URL", lambda r: obj(r, "ConfigMap", "tutor-config")["data"].update(X="amqp://a:b@rabbitmq:5672")),
    ("Secret sin documentar", lambda r: next(e for e in ctr(r, "auth-component")["env"] if e["name"] == "RABBITMQ_URL")
     ["valueFrom"]["secretKeyRef"].update(name="otro")),
    ("Secret con valores en k8s/", lambda r: r["."].append(
        {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "x", "namespace": "insightfulgames"}})),
    ("ConfigMap inexistente", lambda r: quitar(r, "ConfigMap", "reverse-proxy-real-ip")),
    ("contenedor como root", lambda r: podde(r, "waf-web")["securityContext"].update(runAsUser=0)),
    ("capabilities en RabbitMQ", lambda r: ctr(r, "rabbitmq")["securityContext"].pop("capabilities")),
    ("hostPath", lambda r: podde(r, "frontend-component").setdefault("volumes", []).append({"name": "h", "hostPath": {"path": "/"}})),
    ("enableServiceLinks activado", lambda r: podde(r, "rabbitmq").pop("enableServiceLinks")),
    ("NodePort en un servicio interno", lambda r: obj(r, "Service", "rabbitmq")["spec"].update(type="NodePort")),
    ("NodePort nuevo", lambda r: obj(r, "Service", "mysql")["spec"]["ports"][0].update(nodePort=30306)),
    ("se pierde la IP del cliente", lambda r: obj(r, "Service", "waf-web")["spec"].update(externalTrafficPolicy="Cluster")),
    ("WAF en cualquier nodo", lambda r: podde(r, "waf-mobile").pop("nodeSelector")),
    ("Ingress", lambda r: r["."].append({"apiVersion": "networking.k8s.io/v1", "kind": "Ingress",
                                        "metadata": {"name": "x", "namespace": "insightfulgames"}})),
    ("sin denegación por defecto", lambda r: obj(r, "NetworkPolicy", "denegar-por-defecto")["spec"].update(policyTypes=["Ingress"])),
    ("MySQL abierto al gateway", lambda r: obj(r, "NetworkPolicy", "mysql-ingress")["spec"]["ingress"][0]["from"][0]
     ["podSelector"]["matchExpressions"][0]["values"].append("api-gateway-component")),
    ("Auth sin salida a RabbitMQ", lambda r: obj(r, "NetworkPolicy", "auth-component-egress")["spec"]["egress"].pop()),
    ("salida a Internet", lambda r: obj(r, "NetworkPolicy", "auth-component-egress")["spec"]["egress"].append(
        {"to": [{"ipBlock": {"cidr": "0.0.0.0/0"}}]})),
    ("proxy abierto a cualquier Pod", lambda r: obj(r, "NetworkPolicy", "reverse-proxy-web-ingress")["spec"]["ingress"][0]
     .update({"from": [{"podSelector": {}}]})),
    ("WAF abierto a cualquier IP", lambda r: obj(r, "NetworkPolicy", "waf-web-ingress")["spec"]["ingress"][0]["from"][0]
     ["ipBlock"].update(cidr="0.0.0.0/0")),
    ("URL a un puerto equivocado", lambda r: obj(r, "ConfigMap", "reverse-proxy-web-config")["data"].update(
        FRONTEND_UPSTREAM="frontend-component.insightfulgames.svc.cluster.local:8080")),
    ("redirección a otro puerto", lambda r: obj(r, "ConfigMap", "waf-web-config")["data"].update(SSL_REDIRECT_PORT="8443")),
    ("2 miembros de MongoDB", lambda r: carga(r, "mongo")["spec"].update(replicas=2)),
    ("dos PostgreSQL en el mismo nodo", lambda r: podde(r, "postgres-profile").pop("affinity")),
    ("MySQL sin volumen", lambda r: carga(r, "mysql")["spec"].pop("volumeClaimTemplates")),
    ("el Service de MySQL reparte entre réplicas", lambda r: obj(r, "Service", "mysql")["spec"]["selector"]
     .pop("statefulset.kubernetes.io/pod-name")),
    ("PRINCIPAL distinta de la del Service", lambda r: obj(r, "Service", "postgres-profile")["spec"]["selector"].update(
        {"statefulset.kubernetes.io/pod-name": "postgres-profile-1"})),
    ("mongo-analysis distinto de mongo", lambda r: obj(r, "StatefulSet", "mongo-analysis", "mongo-analysis")["spec"]
     ["template"]["spec"].update(terminationGracePeriodSeconds=5)),
    ("RabbitMQ con un solo nodo", lambda r: carga(r, "rabbitmq")["spec"].update(replicas=1)),
    ("dos nodos de RabbitMQ en el mismo PC", lambda r: podde(r, "rabbitmq").pop("affinity")),
    ("RabbitMQ arranca de uno en uno", lambda r: carga(r, "rabbitmq")["spec"].update(podManagementPolicy="OrderedReady")),
    ("puertos del clúster de RabbitMQ abiertos a Auth", lambda r: obj(r, "NetworkPolicy", "rabbitmq-ingress")["spec"]
     ["ingress"][1]["from"][0]["podSelector"]["matchLabels"].update({NOMBRE: "auth-component"})),
    ("cookie de Erlang sin copiar", lambda r: podde(r, "rabbitmq").pop("initContainers")),
    ("colas clásicas por defecto", lambda r: obj(r, "ConfigMap", "rabbitmq-config")["data"].update(
        {"arranque.sh": obj(r, "ConfigMap", "rabbitmq-config")["data"]["arranque.sh"].replace("quorum", "classic")})),
    ("nodo vacío que no olvida su identidad anterior", lambda r: obj(r, "ConfigMap", "rabbitmq-config")["data"].update(
        {"arranque.sh": obj(r, "ConfigMap", "rabbitmq-config")["data"]["arranque.sh"].replace("forget_cluster_node", "true")})),
    ("configuración de RabbitMQ que tapa la de la imagen", lambda r: next(
        m for m in ctr(r, "rabbitmq")["volumeMounts"] if m.get("subPath") == "20-cluster.conf").update(
        mountPath="/etc/rabbitmq/conf.d", subPath=None)),
    ("MONGO_INITDB en mongod", lambda r: ctr(r, "mongo").update(env=[{"name": "MONGO_INITDB_DATABASE", "value": "x"}])),
    ("respaldo activado sin decidir", lambda r: obj(r, "CronJob", "respaldo-mysql", "respaldos")["spec"].update(suspend=False)),
    ("etapa 5 distinta de k8s/", lambda r: r["etapas/5-borde"].pop()),
    ("servicio colado en la etapa 1", lambda r: r["etapas/1-datos"].append(
        copy.deepcopy(obj(r, "Deployment", "auth-component", "etapas/2-dominio")))),
    ("componente que no renderiza", lambda r: r.__setitem__("auth", None)),
    ("Pod de prueba que imita al gateway", lambda r: r["pruebas/conectividad"][0]["metadata"]["labels"].update(
        {NOMBRE: "api-gateway-component"})),
    ("marcador sin explicar", lambda r: obj(r, "ConfigMap", "tutor-config")["data"].update(X="<PENDIENTE_INVENTADO>")),
    ("IP inventada", lambda r: obj(r, "ConfigMap", "insightfulgames-acceso")["data"].update(X="https://100.101.102.103:30443")),
    ("origen público por IP en vez del nombre MagicDNS", lambda r: obj(r, "ConfigMap", "insightfulgames-acceso")["data"].update(
        WS_ALLOWED_ORIGINS="https://<PENDIENTE_IP_TAILSCALE_PC_A>:30443")),
    ("perfil reducido que cambia algo más que la capacidad", lambda r: pod_spec(obj(
        r, "Deployment", "auth-component", PERFIL + "2-dominio")).update(terminationGracePeriodSeconds=1)),
    ("perfil reducido con Game Logic a 1 réplica", lambda r: obj(
        r, "Deployment", "game-logic-component", PERFIL + "5-borde")["spec"].update(replicas=1)),
    ("perfil reducido que sube un request", lambda r: pod_spec(obj(r, "StatefulSet", "mongo", PERFIL + "1-datos"))
     ["containers"][0]["resources"]["requests"].update(memory="900Mi")),
    ("StorageClass fija", lambda r: carga(r, "mongo")["spec"]["volumeClaimTemplates"][0]["spec"].update(storageClassName="gp3")),
    ("comun sin namespace", lambda r: [d["metadata"].pop("namespace", None) for d in r["comun"] if d["kind"] != "Namespace"]),
    ("política de desarrollo en k8s/", lambda r: r["."].append(obj(r, "NetworkPolicy", "desarrollo-salida-pod-prueba",
                                                                   "desarrollo/k3d"))),
    ("desarrollo con la imagen de Docker Hub", lambda r: pod_spec(obj(r, "Deployment", "botcito-component",
                                                                      "desarrollo/k3d"))["containers"][0].update(image="x")),
]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--controles-negativos", action="store_true")
    ap.add_argument("--desplegable", action="store_true")
    args = ap.parse_args()
    carpetas = [".", "comun", "respaldos", "pruebas/conectividad", "desarrollo/k3d", *sorted({a[0] for a in APPS.values()}),
                *("etapas/" + e for e in ETAPAS), *(PERFIL + e for e in ETAPAS)]
    r = {}
    for c in carpetas:
        try:
            r[c] = render(K8S / c)
        except (RenderError, OSError) as e:
            print(f"NO SE RENDERIZA {c}: {e}")
            r[c] = None
    if r["."] is None:
        return 1
    print(f"k8s/: {len(r['.'])} objetos, con " + ("kubectl kustomize" if con_kubectl() else
          "el renderizador de Python (repetir con kubectl antes de desplegar)"))
    res, marcas = comprobar(copy.deepcopy(r))
    for nombre, ok, detalle in res:
        print(("OK   " if ok else "FAIL ") + nombre + (f" — {detalle}" if detalle and not ok else ""))
    bien = sum(ok for _, ok, _ in res)
    print(f"\n{bien}/{len(res)} comprobaciones estáticas superadas")
    todo = bien == len(res)
    if args.controles_negativos:
        print("\n== Controles negativos (cada error debe hacer fallar al menos una comprobación)")
        ya, detectados = {n for n, ok, _ in res if not ok}, 0
        for nombre, romper in NEGATIVOS:
            x = copy.deepcopy(r)
            romper(x)
            nuevos = [n for n, ok, _ in comprobar(x)[0] if not ok and n not in ya]
            detectados += bool(nuevos)
            print(("DETECTADO    " if nuevos else "NO DETECTADO ") + nombre + (f"  ->  {nuevos[0]}" if nuevos else ""))
        print(f"\n{detectados}/{len(NEGATIVOS)} controles negativos detectados")
        todo = todo and detectados == len(NEGATIVOS)
    bloquean, respaldos = marcas
    if respaldos:
        print(f"\nRespaldos sin activar: {len(respaldos)} marcadores (no bloquean el despliegue; PENDIENTES.md, A3 y A4):\n  "
              + "\n  ".join(respaldos))
    if bloquean:
        print(f"\nNO DESPLEGABLE TODAVÍA: quedan {len(bloquean)} marcadores por completar (PENDIENTES.md):\n  "
              + "\n  ".join(bloquean))
        todo = todo and not args.desplegable
    elif args.desplegable:
        print("\nDESPLEGABLE: no queda ningún marcador que bloquee el despliegue.")
    return 0 if todo else 1


if __name__ == "__main__":
    sys.exit(main())
