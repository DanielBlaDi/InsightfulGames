#!/usr/bin/env python3
"""Renderiza las seis etapas con el origen y el número de nodos del despliegue."""

import argparse
from pathlib import Path
import re

import yaml

from completar_marcadores import nombre_magicdns
from render import RenderError, con_kubectl, render

K8S = Path(__file__).resolve().parents[1]
ETAPAS = ("0-base", "1-datos", "2-dominio", "3-hubs-workers", "4-gateways-frontend", "5-borde")
MONGODB = ("mongo", "mongo-analysis")
MIEMBROS = "const hosts = [0, 1, 2].map("


def preparar_etapa(carpeta, etapa, origen, nodos, particion):
    objetos = render(carpeta / etapa)
    indice = {(d["kind"], d["metadata"]["name"]): d for d in objetos}
    indice["ConfigMap", "insightfulgames-acceso"]["data"].update(
        WS_ALLOWED_ORIGINS=origen, CORS_ORIGINS=origen,
    )
    if etapa != "0-base":
        for nombre in MONGODB:
            replicas = indice["StatefulSet", nombre]["spec"]
            datos = indice["ConfigMap", f"{nombre}-rs-init"]["data"]
            if replicas["replicas"] != 3 or datos["rs-init.js"].count(MIEMBROS) != 1:
                raise ValueError(f"{etapa}: cambió la topología base de {nombre}")
            if nodos == 2:
                replicas["replicas"] = 2
                datos["rs-init.js"] = datos["rs-init.js"].replace(MIEMBROS, "const hosts = [0, 1].map(", 1)
        if particion is not None:
            mysql = indice["StatefulSet", "mysql"]["spec"]
            mysql["updateStrategy"].setdefault("rollingUpdate", {})["partition"] = particion
    texto = yaml.safe_dump_all(objetos, sort_keys=False, allow_unicode=True)
    if any(d["kind"] == "Secret" for d in objetos) or re.search(r"<PENDIENTE_[A-Z0-9_]+>", texto):
        raise ValueError(f"{etapa}: contiene Secrets o marcadores sin resolver")
    return texto


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--nombre-pc-a", type=nombre_magicdns, required=True, help="nombre MagicDNS completo de PC-A")
    cli.add_argument("--nodos", type=int, choices=(2, 3), default=2)
    cli.add_argument("--perfil", choices=("reducido", "normal"), default="reducido")
    cli.add_argument("--particion-mysql", type=int, choices=(1,), help="conserva la revisión de mysql-0")
    cli.add_argument("--salida", type=Path, help="directorio de YAML renderizados")
    cli.add_argument("--comprobar", action="store_true", help="valida el renderizado sin escribir")
    args = cli.parse_args()
    if args.nodos == 2 and args.perfil == "normal":
        cli.error("el perfil normal requiere tres nodos")
    if not args.comprobar and args.salida is None:
        cli.error("indique --salida o --comprobar")
    if not con_kubectl():
        cli.error("se requiere kubectl para renderizar los manifiestos de despliegue")
    carpeta = (K8S / "perfiles/reducido" if args.perfil == "reducido" else K8S) / "etapas"
    try:
        etapas = {
            etapa: preparar_etapa(carpeta, etapa, f"https://{args.nombre_pc_a}:30443", args.nodos, args.particion_mysql)
            for etapa in ETAPAS
        }
        if not args.comprobar:
            args.salida.mkdir(mode=0o700, parents=True, exist_ok=True)
            for etapa, texto in etapas.items():
                (args.salida / f"{etapa}.yaml").write_text(texto, encoding="utf-8")
    except (RenderError, OSError, KeyError, ValueError) as exc:
        cli.exit(1, f"Error al preparar el perfil: {exc}\n")
    accion = "Verificadas" if args.comprobar else "Preparadas"
    print(f"{accion} {len(etapas)} etapas para {args.nodos} nodos (perfil {args.perfil})")


if __name__ == "__main__":
    main()
