"""Validación ESTÁTICA de los manifiestos de k8s/ y de la propuesta de MongoDB Replica Set. No necesita clúster.

    pip install pyyaml
    python k8s/validar_k8s.py
    python k8s/validar_k8s.py --controles-negativos

Si `kubectl` está instalado, primero renderiza k8s/ con `kubectl kustomize` (sin contactar ningún clúster) y valida
ese resultado; si no, lee los archivos listados en kustomization.yaml.

Comprueba:
  Estructura   YAML válido; apiVersion/kind conocidos; nombres y etiquetas; selectores del Deployment, Service,
               PodDisruptionBudget y NetworkPolicy que coinciden con las etiquetas de los Pods; puertos con nombre.
  Réplicas     3 réplicas en los componentes sin estado en memoria (gateway web, Game Logic, Botcito juego y
               análisis) con topologySpreadConstraints (maxSkew 1, kubernetes.io/hostname, ScheduleAnyway) y PDB;
               1 réplica en Single Player y Multiplayer (estado WebSocket en memoria) con estrategia Recreate,
               tolerations not-ready/unreachable <= 60 s y SIN PDB (un PDB bloquearía el drenado del nodo).
  Requisitos
               startup/readiness/liveness contra el endpoint REAL (leído del código fuente); requests <= limits;
               ConfigMap + secretKeyRef sin credenciales; un solo MONGO_URL para todas las réplicas.
  Seguridad    solo Services ClusterIP (sin NodePort/LoadBalancer/Ingress/hostPort/hostNetwork); ningún Secret con
               valores en kustomization; NetworkPolicy de entrada en ambos servicios.
  Coherencia   mismas variables que compose.yaml (salvo las secretas), mismos nombres/puertos de servicio.
  Etapas       k8s/etapas/1..3 renderizan, son acumulativas, la 3 es idéntica a k8s/, y cada componente se puede
               renderizar solo. Pods de prueba de conectividad sin privilegios y sin imitar a nadie con Service.
  K3s          sin características de otras distribuciones (Route, anotaciones de nube, LoadBalancer, Ingress,
               hostPath, privileged, storageClassName fija).
  Mongo RS     (propuestas/mongodb-replicaset, NO desplegada) StatefulSet de 3 miembros con antiafinidad obligatoria
               por nodo, un PVC por miembro, Service headless, keyfile desde Secret, PDB, NetworkPolicy, sin
               credenciales, y que k8s/kustomization.yaml no la incluya.

NO sustituye a `kubectl apply --dry-run=server` ni a la prueba en el clúster.
"""

import argparse
import copy
import re
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
K8S = ROOT / "k8s"

MONGO = K8S / "propuestas" / "mongodb-replicaset"
KNOWN = {("v1", "Namespace"), ("v1", "ConfigMap"), ("v1", "Service"), ("v1", "Secret"),
         ("apps/v1", "Deployment"), ("policy/v1", "PodDisruptionBudget"), ("networking.k8s.io/v1", "NetworkPolicy")}
KNOWN_MONGO = KNOWN | {("apps/v1", "StatefulSet")}
FORBIDDEN_KINDS = {"Ingress", "StatefulSet", "Route", "Gateway", "HTTPRoute"}
# Servicio -> puerto, réplicas esperadas, ruta de salud declarada en el código, variables secretas, ConfigMap y
# clientes autorizados por la NetworkPolicy (los mismos que lo llaman en compose.yaml).
JAVA = ROOT / "backend" / "GameService" / "src" / "main" / "java" / "com" / "chess" / "gameservice" / "rest"
SERVICES = {
    "api-gateway-component": {
        "port": 8080, "replicas": 3, "source": ROOT / "backend" / "api-gateway" / "main.py",
        "health_re": r'@app\.get\("(/health)"\)', "secret_env": {"JWT_SECRET"},
        "configmap": "api-gateway-web-config", "callers": {"reverse-proxy-web"}},
    "game-logic-component": {
        "port": 8082, "replicas": 3, "source": ROOT / "backend" / "GameLogic" / "src" / "main" / "java" / "chess"
                                                / "matches" / "MatchController.java",
        "health_re": r'@GetMapping\(\{"(/health)"', "secret_env": {"MONGO_URL", "RABBITMQ_URL"},
        "configmap": "game-logic-config",
        "callers": {"api-gateway-component", "api-gateway-mobile", "single-player-component",
                    "multiplayer-component", "timeout-worker", "analysis-worker"}},
    "single-player-component": {
        "port": 8083, "replicas": 1, "source": JAVA / "GameController.java",
        "health_re": r'@GetMapping\("(/health)"\)', "secret_env": {"RABBITMQ_URL"},
        "configmap": "single-player-config", "callers": {"api-gateway-component", "api-gateway-mobile"}},
    "multiplayer-component": {
        "port": 8084, "replicas": 1,
        "source": ROOT / "backend" / "multiplayer-component" / "internal" / "httpapi" / "http.go",
        "health_re": r'HandleFunc\("GET (/health)"', "secret_env": {"RABBITMQ_URL"},
        "configmap": "multiplayer-config", "callers": {"api-gateway-component"}},
    "botcito-component": {
        "port": 8086, "replicas": 3, "source": ROOT / "backend" / "botcito-component" / "main.py",
        "health_re": r'@app\.get\("(/health)"\)', "secret_env": set(),
        "configmap": "botcito-config", "callers": {"api-gateway-component"}},
    "botcito-analysis-component": {
        "port": 8091, "replicas": 3, "source": ROOT / "backend" / "botcito-component" / "main.py",
        "health_re": r'@app\.get\("(/health)"\)', "secret_env": set(),
        "configmap": "botcito-analysis-config", "callers": {"analysis-worker"}},
}
CRED_RE = re.compile(r"(mongodb|amqp|mysql|postgres(ql)?)://[^<\s:\"']+:[^<@\s\"']+@")  # usuario:clave@ reales


def load_docs(base=K8S):
    if shutil.which("kubectl"):
        r = subprocess.run(["kubectl", "kustomize", str(base)], capture_output=True, text=True, encoding="utf-8")
        if r.returncode != 0:
            sys.exit(f"kubectl kustomize falló: {r.stderr.strip()}")
        return [d for d in yaml.safe_load_all(r.stdout) if d], "kubectl kustomize"
    kust = yaml.safe_load((base / "kustomization.yaml").read_text(encoding="utf-8"))
    docs = []
    for res in kust["resources"]:
        if (base / res).is_dir():   # sin kubectl: se leen los recursos de los subdirectorios (sin transformaciones)
            docs += load_docs(base / res)[0]
            continue
        docs += [d for d in yaml.safe_load_all((base / res).read_text(encoding="utf-8")) if d]
    for d in docs:
        if d["kind"] != "Namespace":
            d["metadata"]["namespace"] = kust.get("namespace")
    return docs, "archivos de kustomization.yaml"


def compose_env(service):
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8-sig"))
    return {k: str(v) for k, v in (compose["services"][service].get("environment") or {}).items()}


def matches(selector, labels):
    ok = all(labels.get(k) == v for k, v in (selector.get("matchLabels") or {}).items())
    for e in selector.get("matchExpressions") or []:
        if e["operator"] == "In":
            ok = ok and labels.get(e["key"]) in e["values"]
    return ok


def run_checks(docs):
    results = []

    def check(name, ok, detail=""):
        results.append((name, bool(ok), detail))

    by = lambda kind: [d for d in docs if d.get("kind") == kind]
    check("todos los documentos con apiVersion/kind conocidos",
          all((d.get("apiVersion"), d.get("kind")) in KNOWN for d in docs),
          [(d.get("apiVersion"), d.get("kind")) for d in docs if (d.get("apiVersion"), d.get("kind")) not in KNOWN])
    check("sin Ingress/StatefulSet/Route (no se expone nada ni se despliega el Replica Set de MongoDB)",
          not any(d.get("kind") in FORBIDDEN_KINDS for d in docs))
    check("ningún Secret con valores dentro de kustomization (se crean aparte)", not by("Secret"))
    ns = {d["metadata"].get("namespace") for d in docs if d["kind"] != "Namespace"}
    check("todos los objetos en el namespace insightfulgames", ns == {"insightfulgames"}, ns)
    text = yaml.safe_dump_all(docs)
    check("ninguna credencial en los manifiestos (usuario:clave@ en una URL)", not CRED_RE.search(text))
    services = {d["metadata"]["name"]: d for d in by("Service")}
    deployments = {d["metadata"]["name"]: d for d in by("Deployment")}
    configmaps = {d["metadata"]["name"]: d for d in by("ConfigMap")}
    example = [d for d in yaml.safe_load_all((K8S / "secrets.example.yaml").read_text(encoding="utf-8")) if d]
    secret_keys = {(d["metadata"]["name"], k) for d in example for k in (d.get("stringData") or {})}
    check("secrets.example.yaml solo contiene marcadores <...>, sin valores reales",
          all(re.search(r"<[A-Z_]+[^>]*>", str(v)) for d in example for v in (d.get("stringData") or {}).values()))

    for svc_t in services.values():
        check(f"Service {svc_t['metadata']['name']}: tipo ClusterIP (no se expone fuera del clúster)",
              svc_t["spec"].get("type", "ClusterIP") == "ClusterIP" and not any("nodePort" in p for p in svc_t["spec"]["ports"]))

    for name, cfg in SERVICES.items():
        dep, svc_t = deployments.get(name), services.get(name)
        check(f"{name}: Deployment y Service existen", dep and svc_t)
        if not (dep and svc_t):
            continue
        spec, tpl = dep["spec"], dep["spec"]["template"]
        labels = tpl["metadata"]["labels"]
        pod = tpl["spec"]
        c = pod["containers"][0]
        single = cfg["replicas"] == 1
        check(f"{name}: {cfg['replicas']} réplica(s)" + (" (estado en memoria: no se replica todavía)" if single else ""),
              spec.get("replicas") == cfg["replicas"], spec.get("replicas"))
        check(f"{name}: selector del Deployment coincide con las etiquetas del Pod", matches(spec["selector"], labels))
        tsc = pod.get("topologySpreadConstraints") or []
        if single:
            check(f"{name}: estrategia Recreate (nunca dos Pods con sesiones WebSocket a la vez)",
                  spec.get("strategy", {}).get("type") == "Recreate", spec.get("strategy"))
            tol = {t.get("key"): t for t in pod.get("tolerations") or []}
            check(f"{name}: tolerations not-ready/unreachable NoExecute <= 60 s (reprogramación rápida si cae el nodo)",
                  all(k in tol and tol[k].get("effect") == "NoExecute" and 0 < tol[k].get("tolerationSeconds", 300) <= 60
                      for k in ("node.kubernetes.io/not-ready", "node.kubernetes.io/unreachable")), list(tol))
        else:
            check(f"{name}: RollingUpdate sin bajar réplicas listas (maxUnavailable 0)",
                  spec.get("strategy", {}).get("rollingUpdate", {}).get("maxUnavailable") == 0)
            check(f"{name}: topologySpreadConstraints maxSkew 1 / kubernetes.io/hostname / ScheduleAnyway",
                  len(tsc) == 1 and tsc[0].get("maxSkew") == 1 and tsc[0].get("topologyKey") == "kubernetes.io/hostname"
                  and tsc[0].get("whenUnsatisfiable") == "ScheduleAnyway" and matches(tsc[0]["labelSelector"], labels), tsc)
        check(f"{name}: sin hostNetwork ni hostPort", not pod.get("hostNetwork")
              and not any("hostPort" in p for p in c.get("ports", [])))
        ports = {p["name"]: p["containerPort"] for p in c.get("ports", [])}
        check(f"{name}: puerto http = {cfg['port']} (mismo que en Compose)", ports.get("http") == cfg["port"], ports)
        check(f"{name}: Service selecciona los Pods del Deployment y apunta al puerto http",
              matches({"matchLabels": svc_t["spec"]["selector"]}, labels)
              and svc_t["spec"]["ports"][0]["port"] == cfg["port"] and svc_t["spec"]["ports"][0]["targetPort"] == "http")

        src = cfg["source"].read_text(encoding="utf-8")
        real = re.search(cfg["health_re"], src)
        real_path = real.group(1) if real else None
        for probe in ("startupProbe", "readinessProbe", "livenessProbe"):
            p = c.get(probe) or {}
            hg = p.get("httpGet") or {}
            check(f"{name}: {probe} GET {hg.get('path')} en el puerto http (endpoint real en {cfg['source'].name})",
                  real_path and hg.get("path") == real_path and hg.get("port") == "http", real_path)
        lv, rd, st = c.get("livenessProbe", {}), c.get("readinessProbe", {}), c.get("startupProbe", {})
        check(f"{name}: startupProbe da margen de arranque (>= 60 s) antes de que actúe la liveness",
              st.get("periodSeconds", 10) * st.get("failureThreshold", 3) >= 60)
        check(f"{name}: la liveness tolera más que la readiness (no reinicia antes de sacar del Service)",
              lv.get("periodSeconds", 10) * lv.get("failureThreshold", 3)
              > rd.get("periodSeconds", 10) * rd.get("failureThreshold", 3))

        res = c.get("resources") or {}
        req, lim = res.get("requests") or {}, res.get("limits") or {}

        def cpu(v):
            v = str(v)
            return float(v[:-1]) / 1000 if v.endswith("m") else float(v)

        def mem(v):
            v = str(v)
            units = {"Ki": 2**10, "Mi": 2**20, "Gi": 2**30}
            return float(v[:-2]) * units[v[-2:]] if v[-2:] in units else float(v)
        check(f"{name}: requests y limits de CPU y memoria definidos, requests <= limits",
              {"cpu", "memory"} <= set(req) and {"cpu", "memory"} <= set(lim)
              and cpu(req["cpu"]) <= cpu(lim["cpu"]) and mem(req["memory"]) <= mem(lim["memory"]), res)

        # drop ALL solo se exige en imágenes sin root; en las que corren como root (Game Logic, Single Player) se
        # deja para cuando sus responsables añadan USER y se pruebe en el clúster (README, "Pendientes").
        check(f"{name}: allowPrivilegeEscalation false", (c.get("securityContext") or {}).get("allowPrivilegeEscalation") is False)
        refs = [e["configMapRef"]["name"] for e in c.get("envFrom", []) if "configMapRef" in e]
        check(f"{name}: configuración desde el ConfigMap {cfg['configmap']} (existe en kustomization)",
              refs == [cfg["configmap"]] and cfg["configmap"] in configmaps)
        env = {e["name"]: e for e in c.get("env", [])}
        sec = {n: e["valueFrom"]["secretKeyRef"] for n, e in env.items() if "secretKeyRef" in e.get("valueFrom", {})}
        check(f"{name}: {sorted(cfg['secret_env'])} solo desde secretKeyRef (nunca en el ConfigMap ni en claro)",
              set(sec) == cfg["secret_env"] and not any("value" in env[n] for n in cfg["secret_env"])
              and not (cfg["secret_env"] & set(configmaps.get(cfg["configmap"], {}).get("data", {}))))
        check(f"{name}: cada secretKeyRef está documentado en secrets.example.yaml",
              all((r["name"], r["key"]) in secret_keys for r in sec.values()), sec)

        cm = configmaps.get(cfg["configmap"], {}).get("data", {})
        cenv = compose_env(name)
        fixed = {k: v for k, v in cenv.items() if "${" not in v and k in cm}
        check(f"{name}: valores fijos de compose.yaml iguales en el ConfigMap",
              all(str(cm[k]) == v for k, v in fixed.items()),
              {k: (cm[k], v) for k, v in fixed.items() if str(cm[k]) != v})
        missing = sorted(set(cenv) - set(cm) - cfg["secret_env"])
        check(f"{name}: el ConfigMap tiene todas las variables de compose.yaml (salvo las secretas)", not missing, missing)
        urls = {k: v for k, v in cm.items() if k.endswith("_URL")}
        check(f"{name}: URLs de servicios iguales a Compose (mismos nombres de Service y puertos)",
              all(cenv.get(k) == v for k, v in urls.items()), {k: (v, cenv.get(k)) for k, v in urls.items()
                                                                if cenv.get(k) != v})

        pdbs = [d for d in by("PodDisruptionBudget") if matches(d["spec"]["selector"], labels)]
        if single:
            check(f"{name}: sin PodDisruptionBudget (con 1 réplica bloquearía el drenado del nodo)", not pdbs)
        else:
            check(f"{name}: PodDisruptionBudget maxUnavailable 1",
                  len(pdbs) == 1 and pdbs[0]["spec"].get("maxUnavailable") == 1)
        nps = [d for d in by("NetworkPolicy") if matches(d["spec"]["podSelector"], labels)]
        check(f"{name}: NetworkPolicy de entrada limitada a su puerto",
              len(nps) == 1 and "Ingress" in nps[0]["spec"]["policyTypes"] and nps[0]["spec"]["ingress"]
              and all(r.get("from") and r.get("ports") and all(p.get("port") == cfg["port"] for p in r["ports"])
                      for r in nps[0]["spec"]["ingress"]))
        allowed = callers(nps[0]) if len(nps) == 1 else None
        check(f"{name}: solo lo llaman {sorted(cfg['callers'])} (los mismos clientes que en compose.yaml)",
              allowed == cfg["callers"], allowed)
    gl = deployments.get("game-logic-component")
    if gl:
        c = gl["spec"]["template"]["spec"]["containers"]
        mongo = [e for x in c for e in x.get("env", []) if e["name"] == "MONGO_URL"]
        check("Game Logic: un solo contenedor y un solo MONGO_URL (mismo MongoDB lógico para las 3 réplicas)",
              len(c) == 1 and len(mongo) == 1 and "secretKeyRef" in mongo[0].get("valueFrom", {}))
        check("Game Logic: sin volúmenes ni bases por réplica (sin volumeClaimTemplates ni emptyDir de datos)",
              not gl["spec"]["template"]["spec"].get("volumes"))
    return results


def callers(np):
    """Valores de app.kubernetes.io/name autorizados por una NetworkPolicy; None si admite algo más amplio."""
    out = set()
    for r in np["spec"].get("ingress") or []:
        for f in r.get("from") or []:
            ps = f.get("podSelector")
            if ps is None or set(f) - {"podSelector"}:
                return None
            ml, me = ps.get("matchLabels") or {}, ps.get("matchExpressions") or []
            if not ml and not me:
                return None
            if ml:
                if set(ml) != {"app.kubernetes.io/name"}:
                    return None
                out.add(ml["app.kubernetes.io/name"])
            for e in me:
                if e.get("key") != "app.kubernetes.io/name" or e.get("operator") != "In":
                    return None
                out |= set(e["values"])
    return out


ETAPAS = ["1-gateway-game-logic", "2-botcito", "3-hubs-websocket"]
COMPONENT_DIRS = ["comun", "api-gateway-web", "game-logic", "botcito", "single-player", "multiplayer"]
STAGE_DEPLOYMENTS = {
    "1-gateway-game-logic": {"api-gateway-component", "game-logic-component"},
    "2-botcito": {"api-gateway-component", "game-logic-component", "botcito-component", "botcito-analysis-component"},
    "3-hubs-websocket": set(SERVICES),
}


def key(d):
    return (d["kind"], d["metadata"]["name"])


def run_stage_checks(main_docs, rendered):
    """rendered: {'etapas/1-...': docs, 'api-gateway-web': docs, 'pruebas/conectividad': docs} (renderizados)."""
    results = []

    def check(name, ok, detail=""):
        results.append(("Etapas: " + name, bool(ok), detail))

    prev = set()
    main_keys = {key(d) for d in main_docs}
    for e in ETAPAS:
        docs = rendered.get("etapas/" + e)
        check(f"{e}: se renderiza", docs is not None)
        if docs is None:
            continue
        keys = {key(d) for d in docs}
        deps = {d["metadata"]["name"] for d in docs if d["kind"] == "Deployment"}
        check(f"{e}: contiene exactamente los Deployments de su etapa", deps == STAGE_DEPLOYMENTS[e], sorted(deps))
        check(f"{e}: acumulativa (incluye todo lo de la etapa anterior)", prev <= keys, sorted(prev - keys))
        check(f"{e}: incluye el Namespace", ("Namespace", "insightfulgames") in keys)
        for d in docs:
            if d["kind"] != "Namespace" and d["metadata"].get("namespace") != "insightfulgames":
                check(f"{e}: {key(d)} en el namespace insightfulgames", False)
        check(f"{e}: cada Deployment llega con su Service y su NetworkPolicy",
              all(("Service", n) in keys for n in deps)
              and all(any(k[0] == "NetworkPolicy" and k[1].startswith(n) for k in keys) for n in deps))
        check(f"{e}: subconjunto de k8s/ (nada que no esté en la configuración completa)", keys <= main_keys,
              sorted(keys - main_keys))
        prev = keys
    last = rendered.get("etapas/" + ETAPAS[-1])
    check("la etapa 3 es idéntica a k8s/ (mismos objetos y mismo contenido)",
          last is not None and sorted(map(yaml.safe_dump, last)) == sorted(map(yaml.safe_dump, main_docs)))
    for c in COMPONENT_DIRS:
        check(f"k8s/{c} se puede renderizar solo", rendered.get(c) is not None)
    probes = rendered.get("pruebas/conectividad") or []
    check("pruebas/conectividad: 3 Pods de prueba fuera de las etapas",
          len(probes) == 3 and all(d["kind"] == "Pod" for d in probes)
          and not any(key(d) in main_keys for d in probes))
    selectors = [d["spec"]["selector"] for d in main_docs if d["kind"] == "Service"]
    check("pruebas/conectividad: ningún Pod de prueba entra en los Endpoints de un Service",
          not any(matches({"matchLabels": sel}, d["metadata"]["labels"]) for d in probes for sel in selectors))
    check("pruebas/conectividad: Pods sin root, sin escalada y con plazo máximo de vida",
          all(d["spec"]["securityContext"].get("runAsNonRoot") is True and d["spec"].get("activeDeadlineSeconds")
              and all(c["securityContext"].get("allowPrivilegeEscalation") is False for c in d["spec"]["containers"])
              and d["metadata"]["labels"].get("insightfulgames.io/prueba") == "conectividad" for d in probes))
    return results


def run_k3s_checks(docs, label):
    """Compatibilidad con K3s: nada exclusivo de otra distribución ni de un proveedor de nube."""
    results = []

    def check(name, ok, detail=""):
        results.append((f"K3s ({label}): " + name, bool(ok), detail))

    text = yaml.safe_dump_all(docs)
    check("sin APIs de OpenShift, Istio, Gateway API ni CRDs", all(
        d["apiVersion"].split("/")[0] in ("v1", "apps", "policy", "networking.k8s.io") for d in docs),
        sorted({d["apiVersion"] for d in docs}))
    check("sin anotaciones de proveedor de nube (service.beta.kubernetes.io, eks/gke/azure)",
          not re.search(r"service\.beta\.kubernetes\.io|eks\.amazonaws|cloud\.google|azure", text))
    check("sin Services LoadBalancer/NodePort (en K3s los atendería ServiceLB y quedarían expuestos)",
          all(d["spec"].get("type", "ClusterIP") == "ClusterIP" for d in docs if d["kind"] == "Service"))
    pods = [d.get("spec", {}).get("template", {}).get("spec", {"containers": []}) for d in docs
            if d["kind"] in ("Deployment", "StatefulSet")]
    check("sin hostPath, hostNetwork, hostPID ni contenedores privilegiados",
          not any(v.get("hostPath") for p in pods for v in p.get("volumes", []))
          and not any(p.get("hostNetwork") or p.get("hostPID") for p in pods)
          and not any((c.get("securityContext") or {}).get("privileged") for p in pods
                      for c in p["containers"] + p.get("initContainers", [])))
    check("sin storageClassName fija (se usa la StorageClass por defecto: local-path en K3s)",
          not re.search(r"storageClassName", text))
    check("sin nodeSelector ni afinidad a etiquetas de proveedor (topology.kubernetes.io/zone, instance-type)",
          not re.search(r"topology\.kubernetes\.io/zone|instance-type|cloud\.google|eks\.amazonaws", text))
    return results


def run_mongo_checks(docs, main_kust_text):
    results = []

    def check(name, ok, detail=""):
        results.append(("Mongo RS: " + name, bool(ok), detail))

    by = lambda kind: [d for d in docs if d.get("kind") == kind]
    check("apiVersion/kind conocidos", all((d.get("apiVersion"), d.get("kind")) in KNOWN_MONGO for d in docs))
    check("k8s/kustomization.yaml NO incluye la propuesta (no se despliega todavía)",
          not re.search(r"^\s*-\s*propuestas/", main_kust_text, re.M))
    check("sin Secret con valores en la propuesta", not by("Secret"))
    check("sin credenciales en los manifiestos", not CRED_RE.search(yaml.safe_dump_all(docs)))
    sts = by("StatefulSet")
    check("un StatefulSet", len(sts) == 1)
    if len(sts) != 1:
        return results
    st = sts[0]
    spec, pod = st["spec"], st["spec"]["template"]["spec"]
    labels = st["spec"]["template"]["metadata"]["labels"]
    check("3 miembros", spec.get("replicas") == 3, spec.get("replicas"))
    check("selector coincide con las etiquetas del Pod", matches(spec["selector"], labels))
    anti = (pod.get("affinity") or {}).get("podAntiAffinity", {}).get("requiredDuringSchedulingIgnoredDuringExecution") or []
    check("antiafinidad OBLIGATORIA por nodo (un miembro por nodo)",
          any(t.get("topologyKey") == "kubernetes.io/hostname" and matches(t["labelSelector"], labels) for t in anti))
    vct = spec.get("volumeClaimTemplates") or []
    check("almacenamiento persistente independiente por miembro (volumeClaimTemplates RWO con tamaño)",
          len(vct) == 1 and vct[0]["spec"].get("accessModes") == ["ReadWriteOnce"]
          and vct[0]["spec"].get("resources", {}).get("requests", {}).get("storage"))
    mongo = [c for c in pod["containers"] if c["name"] == "mongo"]
    check("contenedor mongo", len(mongo) == 1)
    if not mongo:
        return results
    m = mongo[0]
    args = " ".join(m.get("args") or [])
    check("mongod con --replSet=rs0 y --keyFile", "--replSet=rs0" in args and "--keyFile=" in args, args)
    check("/data/db montado desde el PVC", any(v["name"] == vct[0]["metadata"]["name"] and v["mountPath"] == "/data/db"
                                               for v in m.get("volumeMounts", [])) if vct else False)
    check("sin MONGO_INITDB_ROOT_* en mongod (los usuarios se crean una vez, en el primario)",
          not any(e["name"].startswith("MONGO_INITDB") for e in m.get("env", [])))
    check("keyfile desde el Secret mongo-keyfile", any(v.get("secret", {}).get("secretName") == "mongo-keyfile"
                                                       for v in pod.get("volumes", [])))
    check("startup, readiness y liveness definidas", all(m.get(p) for p in ("startupProbe", "readinessProbe", "livenessProbe")))
    check("se ejecuta sin root", pod.get("securityContext", {}).get("runAsNonRoot") is True)
    svc_h = [d for d in by("Service") if d["metadata"]["name"] == spec.get("serviceName")]
    check("Service headless de serviceName (clusterIP None, publishNotReadyAddresses)",
          len(svc_h) == 1 and svc_h[0]["spec"].get("clusterIP") == "None"
          and svc_h[0]["spec"].get("publishNotReadyAddresses") is True
          and matches({"matchLabels": svc_h[0]["spec"]["selector"]}, labels))
    check("ningún Service con IP virtual delante del Replica Set",
          all(d["spec"].get("clusterIP") == "None" for d in by("Service")))
    pdbs = [d for d in by("PodDisruptionBudget") if matches(d["spec"]["selector"], labels)]
    check("PodDisruptionBudget maxUnavailable 1 (se conserva la mayoría 2/3)",
          len(pdbs) == 1 and pdbs[0]["spec"].get("maxUnavailable") == 1)
    nps = [d for d in by("NetworkPolicy") if matches(d["spec"]["podSelector"], labels)]
    allowed = callers(nps[0]) if len(nps) == 1 else None
    check("NetworkPolicy: solo Game Logic y los propios miembros", allowed == {"game-logic-component", "mongo"}, allowed)
    init = [c for c in pod["containers"] if c["name"] == "rs-init"]
    cms = {d["metadata"]["name"]: d for d in by("ConfigMap")}
    vol_cm = [v["configMap"]["name"] for v in pod.get("volumes", []) if "configMap" in v]
    js = "".join((cms.get(n, {}).get("data") or {}).get("rs-init.js", "") for n in vol_cm)
    check("rs-init con su ConfigMap (rs.initiate idempotente con los 3 miembros del Service headless)",
          len(init) == 1 and js and "replSetInitiate" in js and "mongo-headless" in js and "[0, 1, 2]" in js)
    example = [d for d in yaml.safe_load_all((MONGO / "secrets.example.yaml").read_text(encoding="utf-8")) if d]
    keys = {(d["metadata"]["name"], k) for d in example for k in (d.get("stringData") or {})}
    check("secrets.example.yaml de la propuesta solo con marcadores <...>",
          all(re.search(r"<[A-Z_]+[^>]*>", str(v)) for d in example for v in (d.get("stringData") or {}).values()))
    refs = [e["valueFrom"]["secretKeyRef"] for c in pod["containers"] for e in c.get("env", [])
            if "secretKeyRef" in e.get("valueFrom", {})]
    check("cada secretKeyRef documentado en su secrets.example.yaml",
          refs and all((r["name"], r["key"]) in keys for r in refs), refs)
    return results


NEGATIVES = [
    ("main", "2 réplicas en el gateway", lambda d: dep(d, "api-gateway-component")["spec"].update(replicas=2)),
    ("main", "whenUnsatisfiable DoNotSchedule", lambda d: pod(d, "game-logic-component")["topologySpreadConstraints"][0]
     .update(whenUnsatisfiable="DoNotSchedule")),
    ("main", "topologyKey de zona", lambda d: pod(d, "api-gateway-component")["topologySpreadConstraints"][0]
     .update(topologyKey="topology.kubernetes.io/zone")),
    ("main", "readiness a una ruta inexistente", lambda d: ctr(d, "game-logic-component")["readinessProbe"]["httpGet"]
     .update(path="/actuator/health")),
    ("main", "sin startupProbe en Game Logic", lambda d: ctr(d, "game-logic-component").pop("startupProbe")),
    ("main", "Service NodePort", lambda d: svc(d, "api-gateway-component")["spec"].update(type="NodePort")),
    ("main", "selector del Service que no casa", lambda d: svc(d, "game-logic-component")["spec"]
     .update(selector={"app.kubernetes.io/name": "otro"})),
    ("main", "JWT_SECRET en claro en el ConfigMap", lambda d: cm(d, "api-gateway-web-config")["data"]
     .update(JWT_SECRET="x" * 40)),
    ("main", "credenciales reales en MONGO_URL", lambda d: ctr(d, "game-logic-component")["env"].__setitem__(
        0, {"name": "MONGO_URL", "value": "mongodb://admin:s3cr3t@mongo:27017/games"})),
    ("main", "requests > limits", lambda d: ctr(d, "api-gateway-component")["resources"]["requests"].update(memory="1Gi")),
    ("main", "hostNetwork", lambda d: pod(d, "game-logic-component").update(hostNetwork=True)),
    ("main", "Secret con valores en kustomization", lambda d: d.append(
        {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "x", "namespace": "insightfulgames"}})),
    ("main", "Ingress que expone el gateway", lambda d: d.append(
        {"apiVersion": "networking.k8s.io/v1", "kind": "Ingress", "metadata": {"name": "x", "namespace": "insightfulgames"}})),
    ("main", "gateway abierto a cualquier Pod", lambda d: [x for x in d if x["kind"] == "NetworkPolicy" and
     x["metadata"]["name"] == "api-gateway-component-ingress"][0]["spec"]["ingress"][0]["from"][0]["podSelector"]
     .update(matchLabels={})),
    ("main", "falta una URL de compose en el ConfigMap", lambda d: cm(d, "api-gateway-web-config")["data"].pop("TUTOR_URL")),
    ("main", "sin PodDisruptionBudget de Game Logic", lambda d: d.remove(
        [x for x in d if x["kind"] == "PodDisruptionBudget" and x["metadata"]["name"] == "game-logic-component"][0])),
    ("main", "Multiplayer con 3 réplicas", lambda d: dep(d, "multiplayer-component")["spec"].update(replicas=3)),
    ("main", "Single Player con 3 réplicas", lambda d: dep(d, "single-player-component")["spec"].update(replicas=3)),
    ("main", "Single Player con RollingUpdate", lambda d: dep(d, "single-player-component")["spec"].update(
        strategy={"type": "RollingUpdate"})),
    ("main", "Multiplayer sin tolerations", lambda d: pod(d, "multiplayer-component").pop("tolerations")),
    ("main", "tolerationSeconds por defecto (300 s)", lambda d: pod(d, "single-player-component")["tolerations"][0]
     .update(tolerationSeconds=300)),
    ("main", "PDB sobre Multiplayer (1 réplica)", lambda d: d.append(
        {"apiVersion": "policy/v1", "kind": "PodDisruptionBudget",
         "metadata": {"name": "x", "namespace": "insightfulgames"},
         "spec": {"maxUnavailable": 1, "selector": {"matchLabels": {"app.kubernetes.io/name": "multiplayer-component"}}}})),
    ("main", "Botcito con 1 réplica", lambda d: dep(d, "botcito-component")["spec"].update(replicas=1)),
    ("main", "Botcito análisis abierto al gateway", lambda d: [x for x in d if x["kind"] == "NetworkPolicy" and
     x["metadata"]["name"] == "botcito-analysis-component-ingress"][0]["spec"]["ingress"][0]["from"][0]["podSelector"]
     .update(matchLabels={"app.kubernetes.io/name": "api-gateway-component"})),
    ("main", "puerto de Multiplayer distinto al de compose", lambda d: ctr(d, "multiplayer-component")["ports"][0]
     .update(containerPort=9000)),
    ("main", "health de Botcito a una ruta inexistente", lambda d: ctr(d, "botcito-component")["livenessProbe"]["httpGet"]
     .update(path="/healthz")),
    ("main", "RABBITMQ_URL de Single Player en claro", lambda d: cm(d, "single-player-config")["data"]
     .update(RABBITMQ_URL="amqp://guest:guest@rabbitmq:5672")),
    ("main", "ENGINE_ROLE de análisis cambiado", lambda d: cm(d, "botcito-analysis-config")["data"]
     .update(ENGINE_ROLE="game")),
    ("main", "StatefulSet de Mongo dentro de k8s/", lambda d: d.append(
        {"apiVersion": "apps/v1", "kind": "StatefulSet", "metadata": {"name": "mongo", "namespace": "insightfulgames"}})),
    ("mongo", "2 miembros", lambda d: sts(d)["spec"].update(replicas=2)),
    ("mongo", "antiafinidad preferida en vez de obligatoria", lambda d: sts(d)["spec"]["template"]["spec"]["affinity"]
     ["podAntiAffinity"].update(preferredDuringSchedulingIgnoredDuringExecution=sts(d)["spec"]["template"]["spec"]
     ["affinity"]["podAntiAffinity"].pop("requiredDuringSchedulingIgnoredDuringExecution"))),
    ("mongo", "sin volumeClaimTemplates (datos en el nodo o efímeros)", lambda d: sts(d)["spec"].pop("volumeClaimTemplates")),
    ("mongo", "MONGO_INITDB_ROOT_PASSWORD en mongod", lambda d: sts(d)["spec"]["template"]["spec"]["containers"][0]
     .setdefault("env", []).append({"name": "MONGO_INITDB_ROOT_PASSWORD", "value": "x"})),
    ("mongo", "sin --keyFile", lambda d: sts(d)["spec"]["template"]["spec"]["containers"][0].update(
        args=["--replSet=rs0", "--bind_ip_all"])),
    ("mongo", "Service ClusterIP delante del Replica Set", lambda d: d.append(
        {"apiVersion": "v1", "kind": "Service", "metadata": {"name": "mongo"},
         "spec": {"selector": {"app.kubernetes.io/name": "mongo"}, "ports": [{"port": 27017}]}})),
    ("mongo", "Mongo abierto al gateway", lambda d: [x for x in d if x["kind"] == "NetworkPolicy"][0]["spec"]["ingress"]
     [0]["from"][0]["podSelector"]["matchExpressions"][0]["values"].append("api-gateway-component")),
    ("etapas", "Botcito colado en la etapa 1", lambda r: r["etapas/1-gateway-game-logic"].extend(
        [x for x in r["etapas/2-botcito"] if x["kind"] == "Deployment" and x["metadata"]["name"] == "botcito-component"])),
    ("etapas", "etapa 2 no acumulativa (sin Game Logic)", lambda r: r.__setitem__("etapas/2-botcito", [
        x for x in r["etapas/2-botcito"] if not x["metadata"]["name"].startswith("game-logic")])),
    ("etapas", "etapa 3 distinta de k8s/ (réplicas cambiadas)", lambda r: [
        x for x in r["etapas/3-hubs-websocket"] if x["kind"] == "Deployment"][0]["spec"].update(replicas=7)),
    ("etapas", "un componente que no renderiza solo", lambda r: r.__setitem__("multiplayer", None)),
    ("etapas", "Pod de prueba que imita al gateway", lambda r: r["pruebas/conectividad"][0]["metadata"]["labels"]
     .update({"app.kubernetes.io/name": "api-gateway-component"})),
    ("etapas", "Pod de prueba como root", lambda r: r["pruebas/conectividad"][1]["spec"]["securityContext"]
     .update(runAsNonRoot=False)),
    ("main", "anotación de balanceador de AWS", lambda d: svc(d, "botcito-component")["metadata"].setdefault(
        "annotations", {}).update({"service.beta.kubernetes.io/aws-load-balancer-type": "nlb"})),
    ("main", "volumen hostPath", lambda d: pod(d, "botcito-component").setdefault("volumes", []).append(
        {"name": "h", "hostPath": {"path": "/var/lib"}})),
    ("mongo", "storageClassName fija de un proveedor", lambda d: sts(d)["spec"]["volumeClaimTemplates"][0]["spec"]
     .update(storageClassName="gp3")),
    ("mongo", "credenciales en la propuesta", lambda d: sts(d)["spec"]["template"]["spec"]["containers"][0]
     .setdefault("env", []).append({"name": "U", "value": "mongodb://root:pw@mongo-0:27017/admin"})),
]


def dep(docs, n):
    return [d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == n][0]


def pod(docs, n):
    return dep(docs, n)["spec"]["template"]["spec"]


def ctr(docs, n):
    return pod(docs, n)["containers"][0]


def svc(docs, n):
    return [d for d in docs if d["kind"] == "Service" and d["metadata"]["name"] == n][0]


def cm(docs, n):
    return [d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == n][0]


def sts(docs):
    return [d for d in docs if d["kind"] == "StatefulSet"][0]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--controles-negativos", action="store_true")
    args = ap.parse_args()
    docs, origin = load_docs()
    mdocs, morigin = load_docs(MONGO)
    kust_text = (K8S / "kustomization.yaml").read_text(encoding="utf-8")
    print(f"Manifiestos: {len(docs)} objetos ({origin}); propuesta Mongo RS: {len(mdocs)} objetos ({morigin})")
    rendered = {}
    if shutil.which("kubectl"):
        for sub in [f"etapas/{e}" for e in ETAPAS] + COMPONENT_DIRS + ["pruebas/conectividad"]:
            r = subprocess.run(["kubectl", "kustomize", str(K8S / sub)], capture_output=True, text=True,
                               encoding="utf-8")
            rendered[sub] = [d for d in yaml.safe_load_all(r.stdout) if d] if r.returncode == 0 else None
    else:
        print("AVISO: sin kubectl no se comprueban las etapas (necesitan `kubectl kustomize`).")

    def run_all(d, md, rend=None):
        rend = rendered if rend is None else rend
        out = run_checks(copy.deepcopy(d)) + run_mongo_checks(copy.deepcopy(md), kust_text)
        out += run_k3s_checks(d, "k8s/") + run_k3s_checks(md, "propuesta Mongo")
        if rend:
            out += run_stage_checks(d, rend)
        return out
    results = run_all(docs, mdocs)
    for name, ok, detail in results:
        print(("OK   " if ok else "FAIL ") + name + (f" — {detail}" if detail and not ok else ""))
    passed = sum(ok for _, ok, _ in results)
    print(f"\n{passed}/{len(results)} comprobaciones estáticas superadas")
    all_ok = passed == len(results)
    if args.controles_negativos:
        print("\n== Controles negativos (cada mutación debe hacer fallar al menos una comprobación)")
        detected = 0
        baseline = {n for n, ok, _ in results if not ok}
        for target, label, mutate in NEGATIVES:
            d, md, rend = copy.deepcopy(docs), copy.deepcopy(mdocs), copy.deepcopy(rendered)
            mutate({"main": d, "mongo": md, "etapas": rend}[target])
            failed = [n for n, ok, _ in run_all(d, md, rend) if not ok and n not in baseline]  # solo fallos NUEVOS
            detected += bool(failed)
            print(("DETECTADO    " if failed else "NO DETECTADO ") + label + (f"  ->  {failed[0]}" if failed else ""))
        print(f"\n{detected}/{len(NEGATIVES)} controles negativos detectados")
        all_ok = all_ok and detected == len(NEGATIVES)
    sys.exit(0 if all_ok else 1)


if __name__ == "__main__":
    main()
