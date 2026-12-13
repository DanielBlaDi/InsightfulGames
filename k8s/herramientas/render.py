"""Renderiza una carpeta de Kustomize. Lo usan validar_k8s.py y capacidad.py.

Con `kubectl` instalado ejecuta `kubectl kustomize` (no contacta ningún clúster). Sin él, aplica en Python solo lo que
usan estos manifiestos: resources, components, namespace, labels, images, configMapGenerator (files), patches JSON6902
(add, replace, remove y test, con target por kind y name) y parches de fusión en archivo solo con mapas. Ante cualquier otra cosa
se detiene, para no dar por bueno algo que no entiende.

El modo Python NO sustituye a `kubectl kustomize`: antes de desplegar hay que repetir la validación con kubectl.
"""

import copy
import shutil
import subprocess
from pathlib import Path

import yaml

ADMITIDOS = {"apiVersion", "kind", "resources", "components", "namespace", "labels", "images", "configMapGenerator",
             "generatorOptions", "patches"}
DE_CLUSTER = {"Namespace", "PersistentVolume", "StorageClass", "ClusterRole", "ClusterRoleBinding"}


class RenderError(Exception):
    pass


def con_kubectl():
    return shutil.which("kubectl") is not None


def render(path):
    path = Path(path).resolve()
    if con_kubectl():
        r = subprocess.run(["kubectl", "kustomize", str(path)], capture_output=True, text=True, encoding="utf-8")
        if r.returncode != 0:
            raise RenderError(r.stderr.strip())
        return [d for d in yaml.safe_load_all(r.stdout) if d]
    docs = _kustomize(path, [])
    vistos = set()
    for d in docs:      # kustomize también falla si dos recursos tienen la misma identidad
        k = (d["apiVersion"], d["kind"], d["metadata"].get("namespace"), d["metadata"]["name"])
        if k in vistos:
            raise RenderError(f"{path}: recurso duplicado {k}")
        vistos.add(k)
    return docs


def _kustomize(base, docs):
    archivo = base / "kustomization.yaml"
    if not archivo.is_file():
        raise RenderError(f"falta {archivo}")
    k = yaml.safe_load(archivo.read_text(encoding="utf-8"))
    if set(k) - ADMITIDOS:
        raise RenderError(f"{archivo}: campos no admitidos sin kubectl: {sorted(set(k) - ADMITIDOS)}")
    docs = list(docs)
    for res in k.get("resources") or []:
        p = (base / res).resolve()
        if p.is_dir():
            docs += _kustomize(p, [])
        elif not p.is_relative_to(base):
            raise RenderError(f"{archivo}: {res} está fuera de su carpeta (kustomize lo rechaza)")
        else:
            docs += [d for d in yaml.safe_load_all(p.read_text(encoding="utf-8")) if d]
    for g in k.get("configMapGenerator") or []:
        if not (k.get("generatorOptions") or {}).get("disableNameSuffixHash"):
            raise RenderError(f"{archivo}: sin kubectl, configMapGenerator exige disableNameSuffixHash")
        data = {}
        for f in g["files"]:
            p = (base / f).resolve()
            if not p.is_relative_to(base):
                raise RenderError(f"{archivo}: {f} está fuera de su carpeta (kustomize lo rechaza)")
            data[p.name] = p.read_text(encoding="utf-8")
        docs.append({"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": g["name"]}, "data": data})
    for c in k.get("components") or []:
        docs = _kustomize((base / c).resolve(), docs)
    for p in k.get("patches") or []:
        if set(p) == {"path"}:      # parche de fusión en un archivo (p. ej. desarrollo/k3d/acceso-local.yaml)
            f = (base / p["path"]).resolve()
            if not f.is_relative_to(base):
                raise RenderError(f"{archivo}: {p['path']} está fuera de su carpeta (kustomize lo rechaza)")
            for parche in (x for x in yaml.safe_load_all(f.read_text(encoding="utf-8")) if x):
                _fusionar_en(docs, parche, archivo)
            continue
        t = p.get("target") or {}
        if set(p) != {"target", "patch"} or "kind" not in t or set(t) - {"kind", "name"}:
            raise RenderError(f"{archivo}: sin kubectl, cada patch debe ser 'path' o 'target' (kind y name) con 'patch'")
        for d in docs:      # un target que no coincide con nada no hace nada, como en kustomize
            if d["kind"] == t["kind"] and t.get("name", d["metadata"]["name"]) == d["metadata"]["name"]:
                for op in yaml.safe_load(p["patch"]):
                    _json6902(d, op, archivo)
    for d in docs:
        if k.get("namespace") and d["kind"] not in DE_CLUSTER:
            d["metadata"]["namespace"] = k["namespace"]
        for l in k.get("labels") or []:
            if l.get("includeSelectors") or l.get("includeTemplates"):
                raise RenderError(f"{archivo}: includeSelectors/includeTemplates no admitidos sin kubectl")
            d["metadata"].setdefault("labels", {}).update(l["pairs"])
        for c in _contenedores(d):
            for i in k.get("images") or []:
                if c["image"].split("@")[0].rsplit(":", 1)[0] == i["name"]:
                    c["image"] = f"{i.get('newName', i['name'])}:{i['newTag']}"
    return docs


def _json6902(doc, op, archivo):
    """Operaciones add, replace, remove y test de JSON Patch (RFC 6902), con índices de listas."""
    que = f"{archivo}: {op.get('op')} {op.get('path')} en {doc['kind']}/{doc['metadata']['name']}"
    if op.get("op") not in ("add", "replace", "remove", "test") or not str(op.get("path", "")).startswith("/"):
        raise RenderError(f"{que}: sin kubectl solo se admiten add, replace, remove y test")
    partes = [s.replace("~1", "/").replace("~0", "~") for s in op["path"][1:].split("/")]
    n = doc
    for parte in partes[:-1]:
        n = _hijo(n, parte, que)
    ultima, valor = partes[-1], copy.deepcopy(op.get("value"))
    if op["op"] == "test":
        if _hijo(n, ultima, que) != valor:
            raise RenderError(f"{que}: el valor no coincide (kustomize también falla)")
    elif op["op"] == "remove":
        _hijo(n, ultima, que)       # falla si no existe, como en kustomize
        del n[int(ultima) if isinstance(n, list) else ultima]
    elif isinstance(n, list):
        i = len(n) if (op["op"] == "add" and ultima == "-") else _indice(n, ultima, que, op["op"] == "add")
        if op["op"] == "add":
            n.insert(i, valor)
        else:
            n[i] = valor
    elif isinstance(n, dict):
        if op["op"] == "replace" and ultima not in n:
            raise RenderError(f"{que}: no existe lo que se quiere reemplazar")
        n[ultima] = valor
    else:
        raise RenderError(f"{que}: la ruta no lleva a un objeto ni a una lista")


def _hijo(n, parte, que):
    if isinstance(n, list):
        return n[_indice(n, parte, que, False)]
    if isinstance(n, dict) and parte in n:
        return n[parte]
    raise RenderError(f"{que}: la ruta no existe")


def _indice(lista, parte, que, al_final_vale):
    if not parte.isdigit() or int(parte) > len(lista) or (int(parte) == len(lista) and not al_final_vale):
        raise RenderError(f"{que}: índice {parte} fuera de la lista")
    return int(parte)


def _fusionar_en(docs, parche, archivo):
    """Parche de fusión estratégico, solo con mapas: las listas tienen reglas propias que aquí no se imitan."""
    m = parche.get("metadata") or {}
    dest = [d for d in docs if d["kind"] == parche.get("kind") and d["metadata"]["name"] == m.get("name")]
    if len(dest) != 1:
        raise RenderError(f"{archivo}: el parche {parche.get('kind')}/{m.get('name')} no tiene un único destino")
    _fusionar(dest[0], parche, archivo)


def _fusionar(dest, parche, archivo):
    for clave, valor in parche.items():
        if isinstance(valor, list) or str(clave).startswith("$"):
            raise RenderError(f"{archivo}: sin kubectl, un parche de fusión no puede llevar listas ni directivas ({clave})")
        if valor is None:
            dest.pop(clave, None)
        elif isinstance(valor, dict) and isinstance(dest.get(clave), dict):
            _fusionar(dest[clave], valor, archivo)
        else:
            dest[clave] = copy.deepcopy(valor)


def pod_spec(d):
    """Plantilla del Pod de una carga de trabajo, o None."""
    if d["kind"] == "Pod":
        return d["spec"]
    if d["kind"] in ("Deployment", "StatefulSet", "Job"):
        return d["spec"]["template"]["spec"]
    if d["kind"] == "CronJob":
        return d["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    return None


def _contenedores(d):
    s = pod_spec(d) or {}
    return (s.get("containers") or []) + (s.get("initContainers") or [])
