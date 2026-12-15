#!/usr/bin/env python3
"""Plan B (Azure): renderiza las seis etapas del perfil reducido para las 3 VMs de Azure.

Parte de preparar_perfil.preparar_etapa (mismo origen, mismas comprobaciones, 3 miembros por MongoDB) y aplica tres
ajustes que solo valen para Azure:

  1. Requests de CPU multiplicados por --factor-cpu (0.5 por defecto). Las VMs B2as_v2 tienen 2 vCPU y la cuota de la
     suscripción es de 6 vCPU por región; el perfil reducido pide 6,4. Los limits no cambian.
  2. NetworkPolicy de entrada de los WAF: el origen 100.64.0.0/10 (Tailscale) pasa a 0.0.0.0/0 salvo las redes de Pods
     y Services. El NSG de Azure decide quién llega a la VM; los Pods siguen sin poder llamar al WAF.
  3. Imágenes de la revisión: las cinco que cambió la integración (integration-release.md) se fijan por digest.

    python3 -B k8s/azure/preparar_azure.py --nombre insightfulgames-p4.chilecentral.cloudapp.azure.com \
        --imagenes out/azure/images.tsv --salida out/azure
"""

import argparse
import math
import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "herramientas"))
from preparar_perfil import ETAPAS, K8S, preparar_etapa  # noqa: E402

WAF_NP = {"waf-web-ingress", "waf-mobile-ingress"}
ORIGEN_INTERNET = {"ipBlock": {"cidr": "0.0.0.0/0", "except": ["10.42.0.0/16", "10.43.0.0/16"]}}


def milicores(valor):
    valor = str(valor)
    return int(valor[:-1]) if valor.endswith("m") else int(float(valor) * 1000)


def plantillas(doc):
    spec = doc.get("spec", {})
    if doc["kind"] == "CronJob":
        yield spec["jobTemplate"]["spec"]["template"]["spec"]
    elif "template" in spec:
        yield spec["template"]["spec"]
    elif doc["kind"] == "Pod":
        yield spec


def ajustar(texto, factor, imagenes):
    docs = [d for d in yaml.safe_load_all(texto) if d]
    for doc in docs:
        for pod in plantillas(doc):
            for c in pod.get("containers", []) + pod.get("initContainers", []):
                req = c.get("resources", {}).get("requests", {})
                if "cpu" in req:
                    req["cpu"] = f"{max(10, math.floor(milicores(req['cpu']) * factor))}m"
                base = c["image"].split("@")[0].rsplit(":", 1)[0]
                if base in imagenes:
                    c["image"] = imagenes[base]
        if doc["kind"] == "NetworkPolicy" and doc["metadata"]["name"] in WAF_NP:
            for regla in doc["spec"]["ingress"]:
                if regla["from"] != [{"ipBlock": {"cidr": "100.64.0.0/10"}}]:
                    raise ValueError(f"cambió el origen de {doc['metadata']['name']}")
                regla["from"] = [ORIGEN_INTERNET]
    return yaml.safe_dump_all(docs, sort_keys=False, allow_unicode=True)


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("--nombre", required=True, help="FQDN público de pc-a (etiqueta DNS de su IP pública)")
    cli.add_argument("--imagenes", type=Path, help="TSV nombre<TAB>repositorio@sha256:... de la revisión")
    cli.add_argument("--factor-cpu", type=float, default=0.5)
    cli.add_argument("--salida", type=Path, required=True)
    args = cli.parse_args()
    if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", args.nombre):
        cli.error(f"nombre no válido: {args.nombre}")
    imagenes = {}
    if args.imagenes:
        for linea in args.imagenes.read_text().splitlines():
            nombre, ref = linea.split("\t")
            if not re.fullmatch(r"[^\s@]+@sha256:[0-9a-f]{64}", ref):
                cli.error(f"{nombre}: la referencia debe llevar digest")
            imagenes[ref.split("@")[0]] = ref
    carpeta = K8S / "perfiles/reducido/etapas"
    origen = f"https://{args.nombre}:30443"
    args.salida.mkdir(mode=0o700, parents=True, exist_ok=True)
    for etapa in ETAPAS:
        texto = ajustar(preparar_etapa(carpeta, etapa, origen, 3, None), args.factor_cpu, imagenes)
        (args.salida / f"{etapa}.yaml").write_text(texto, encoding="utf-8")
    print(f"Preparadas {len(ETAPAS)} etapas para Azure (origen {origen}, CPU x{args.factor_cpu}, "
          f"{len(imagenes)} imágenes por digest)")


if __name__ == "__main__":
    main()
