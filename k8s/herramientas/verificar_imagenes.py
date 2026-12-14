#!/usr/bin/env python3
"""Comprueba las referencias linux/amd64 del perfil sin descargar imágenes."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import shutil
import subprocess

import yaml

from render import RenderError, pod_spec, render

K8S = Path(__file__).resolve().parents[1]


def referencia(image):
    if "@" in image:
        name, digest = image.split("@", 1)
        if ":" in name.rsplit("/", 1)[-1]:
            name = name.rsplit(":", 1)[0]
        image = f"{name}@{digest}"
    if "/" not in image:
        return f"docker.io/library/{image}"
    if not any(c in image.split("/", 1)[0] for c in ".:"):
        return f"docker.io/{image}"
    return image


def verificar(image):
    try:
        result = subprocess.run(
            ["skopeo", "--command-timeout", "20s", "inspect", "--no-tags",
             "--override-os", "linux", "--override-arch", "amd64",
             "--format", "{{.Os}}/{{.Architecture}}", f"docker://{image}"],
            capture_output=True, text=True, timeout=23, check=False,
        )
    except subprocess.TimeoutExpired:
        return "tiempo de espera agotado"
    if result.returncode == 0:
        return "" if result.stdout.strip() == "linux/amd64" else "plataforma distinta de linux/amd64"
    error = result.stderr.lower()
    if "toomanyrequests" in error:
        return "límite de solicitudes del registro"
    if "unauthorized" in error or "denied" in error:
        return "registro no accesible con las credenciales disponibles"
    if "manifest unknown" in error:
        return "manifiesto no encontrado"
    return "fallo al consultar el registro o la plataforma"


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("manifest", type=Path, help="archivo 5-borde.yaml del perfil renderizado")
    cli.add_argument("--listar", action="store_true", help="enumera las referencias sin consultar el registro")
    args = cli.parse_args()
    if not args.listar and not shutil.which("skopeo"):
        cli.error("se requiere skopeo para comprobar el registro")
    try:
        docs = [doc for doc in yaml.safe_load_all(args.manifest.read_text(encoding="utf-8")) if doc]
        specs = [pod_spec(doc) for doc in docs]
        if not any(specs):
            cli.error("el manifiesto no contiene cargas de trabajo")
        specs.extend(pod_spec(doc) for doc in render(K8S / "pruebas/conectividad"))
        images = sorted({
            referencia(container["image"])
            for spec in specs if spec
            for container in spec.get("containers", []) + spec.get("initContainers", [])
        })
    except (RenderError, OSError, KeyError, yaml.YAMLError) as exc:
        cli.exit(1, f"Error al leer los manifiestos: {exc}\n")
    if args.listar:
        print("\n".join(images))
        return 0
    with ThreadPoolExecutor(max_workers=4) as workers:
        results = list(workers.map(verificar, images))
    for image, error in zip(images, results):
        print(f"{image}: {error or 'linux/amd64 disponible'}")
    bien = results.count("")
    print(f"{bien}/{len(images)} referencias verificadas")
    return int(bien != len(images))


if __name__ == "__main__":
    raise SystemExit(main())
