"""Renderiza una carpeta de Kustomize. Lo usan validar_k8s.py y capacidad.py.

Con `kubectl` instalado ejecuta `kubectl kustomize` (no contacta ningún clúster). Sin él, aplica en Python solo lo que
usan estos manifiestos: resources, components, namespace, labels, images, configMapGenerator (files) y patches JSON6902
de tipo "add". Ante cualquier otro campo se detiene, para no dar por bueno algo que no entiende.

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
        for d in docs:
            if d["kind"] == p["target"]["kind"]:
                for op in yaml.safe_load(p["patch"]):
                    _add(d, op, archivo)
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


def _add(doc, op, archivo):
    if op["op"] != "add":
        raise RenderError(f"{archivo}: solo se admite op: add sin kubectl")
    partes = op["path"].strip("/").split("/")
    n = doc
    for parte in partes[:-1]:
        n = n[parte]
    n[partes[-1]] = copy.deepcopy(op["value"])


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
