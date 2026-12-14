"""Completa los marcadores <PENDIENTE_...> que bloquean el despliegue, validando cada dato antes de escribir.

    python k8s/herramientas/completar_marcadores.py --simular \\
        --ip-pc-a 100.101.1.1 --ip-pc-b 100.101.1.2 --ip-pc-c 100.101.1.3 \\
        --nombre-pc-a pc-a.tail1234.ts.net --dockerhub miequipo --commit 0123456789ab
    python k8s/herramientas/completar_marcadores.py ...los mismos datos...      # escribe y valida

Datos (k8s/DESPLIEGUE-3-PCS.md dice de dónde sale cada uno):
  --ip-pc-a/b/c   `tailscale ip -4` en cada PC. Deben estar en 100.64.0.0/10 y ser distintas.
  --nombre-pc-a   nombre MagicDNS completo de PC-A (`tailscale status --json`, campo Self.DNSName, sin el punto final).
  --dockerhub     espacio de Docker Hub (organización o usuario) donde se publican las imágenes.
  --commit        12 primeros caracteres del commit construido (lo imprime publicar_imagenes.sh).

Se puede completar por partes: solo cambia los marcadores de los datos que se pasan. Un marcador ya sustituido no se vuelve a
tocar; para cambiar un valor: `git checkout -- <archivo>` y repetir. Solo sustituye en líneas que no son comentarios.
Los marcadores de respaldos (A3, A4) no se tocan: no bloquean el despliegue.

Al escribir, ejecuta `validar_k8s.py --desplegable`. Con --simular solo muestra el diff y no escribe nada.
--raiz permite trabajar sobre una copia de k8s/ (lo usa la verificación).
"""

import argparse
import difflib
import ipaddress
import re
import subprocess
import sys
from pathlib import Path

K8S = Path(__file__).resolve().parents[1]
TAILSCALE = ipaddress.ip_network("100.64.0.0/10")

# marcador -> (dato, archivos relativos a k8s/)
MARCADORES = {
    "<PENDIENTE_IP_TAILSCALE_PC_A>": ("ip_pc_a", ["nodos/pc-a.config.yaml", "nodos/pc-b.config.yaml", "nodos/pc-c.config.yaml"]),
    "<PENDIENTE_IP_TAILSCALE_PC_B>": ("ip_pc_b", ["nodos/pc-b.config.yaml"]),
    "<PENDIENTE_IP_TAILSCALE_PC_C>": ("ip_pc_c", ["nodos/pc-c.config.yaml"]),
    "<PENDIENTE_NOMBRE_MAGICDNS_PC_A>": ("nombre_pc_a", ["comun/acceso-configmap.yaml"]),
    "<PENDIENTE_ORGANIZACION_DOCKER_HUB>": ("dockerhub", ["transformaciones/kustomization.yaml"]),
    "<PENDIENTE_COMMIT>": ("commit", ["transformaciones/kustomization.yaml"]),
}


def ip_tailscale(v):
    try:
        ip = ipaddress.ip_address(v)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{v!r} no es una IP")
    if ip not in TAILSCALE:
        raise argparse.ArgumentTypeError(f"{v} no es de Tailscale (100.64.0.0/10): usa `tailscale ip -4` en el PC")
    return str(ip)


def nombre_magicdns(v):
    v = v.strip().rstrip(".").lower()
    if not re.fullmatch(r"[a-z0-9-]+\.[a-z0-9-]+\.ts\.net", v):
        raise argparse.ArgumentTypeError(f"{v!r} no parece un nombre MagicDNS completo (p. ej. pc-a.tail1234.ts.net)")
    return v


def espacio_dockerhub(v):
    if not re.fullmatch(r"[a-z0-9]+(?:[._-][a-z0-9]+)*", v) or len(v) > 30:
        raise argparse.ArgumentTypeError(f"{v!r} no es un espacio de Docker Hub válido (minúsculas y números)")
    return v


def commit12(v):
    if not re.fullmatch(r"[0-9a-f]{12}", v):
        raise argparse.ArgumentTypeError(f"{v!r} debe tener 12 caracteres hexadecimales (git rev-parse --short=12 HEAD)")
    return v


def sustituir(texto, marcador, valor):
    """Sustituye el marcador solo fuera de los comentarios. Devuelve (texto, número de sustituciones)."""
    n, lineas = 0, []
    for linea in texto.splitlines(keepends=True):
        if not linea.lstrip().startswith("#") and marcador in linea:
            n += linea.count(marcador)
            linea = linea.replace(marcador, valor)
        lineas.append(linea)
    return "".join(lineas), n


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ip-pc-a", type=ip_tailscale)
    ap.add_argument("--ip-pc-b", type=ip_tailscale)
    ap.add_argument("--ip-pc-c", type=ip_tailscale)
    ap.add_argument("--nombre-pc-a", type=nombre_magicdns)
    ap.add_argument("--dockerhub", type=espacio_dockerhub)
    ap.add_argument("--commit", type=commit12)
    ap.add_argument("--simular", action="store_true", help="muestra el diff sin escribir")
    ap.add_argument("--raiz", type=Path, default=K8S, help="carpeta k8s/ sobre la que trabajar (por defecto, esta)")
    a = ap.parse_args()

    datos = {k: v for k, v in vars(a).items() if k not in ("simular", "raiz") and v}
    if not datos:
        ap.error("no se pasó ningún dato")
    ips = [v for k, v in datos.items() if k.startswith("ip_")]
    if len(ips) != len(set(ips)):
        ap.error("dos PCs con la misma IP de Tailscale")
    if "commit" in datos:
        r = subprocess.run(["git", "-C", str(a.raiz), "cat-file", "-e", datos["commit"] + "^{commit}"], capture_output=True)
        if r.returncode != 0:
            print(f"AVISO: el commit {datos['commit']} no está en este repositorio (¿falta un git fetch?)")

    archivos = {}                                   # ruta -> [texto original, texto con las sustituciones]
    for marcador, (dato, rutas) in MARCADORES.items():
        if dato not in datos:
            continue
        for ruta in rutas:
            p = a.raiz / ruta
            if p not in archivos:
                texto = p.read_text(encoding="utf-8")
                archivos[p] = [texto, texto]
            archivos[p][1], n = sustituir(archivos[p][1], marcador, datos[dato])
            print(f"{ruta}: {marcador} -> {datos[dato]} ({n} {'sustitución' if n == 1 else 'sustituciones'})"
                  + ("" if n else "  [ya estaba completado o no aparece]"))

    cambiados = {p: (o, n) for p, (o, n) in archivos.items() if o != n}
    if a.simular:
        for p, (o, n) in cambiados.items():
            sys.stdout.writelines(difflib.unified_diff(o.splitlines(keepends=True), n.splitlines(keepends=True),
                                                       f"a/{p.relative_to(a.raiz).as_posix()}", f"b/{p.relative_to(a.raiz).as_posix()}"))
        print(f"\nSIMULACIÓN: {len(cambiados)} archivo(s) cambiarían; no se escribió nada.")
        return 0
    for p, (_, n) in cambiados.items():
        p.write_bytes(n.encode("utf-8"))
    print(f"\n{len(cambiados)} archivo(s) escritos. Validación:")
    validador = a.raiz / "validar_k8s.py"
    r = subprocess.run([sys.executable, str(validador), "--desplegable"], capture_output=True, text=True, encoding="utf-8")
    resumen = [l for l in r.stdout.splitlines() if l.startswith(("FAIL", "NO DESPLEGABLE", "DESPLEGABLE", "Respaldos", "  <"))
               or "comprobaciones estáticas" in l]
    print("\n".join(resumen) or r.stdout[-2000:] + r.stderr[-2000:])
    return r.returncode


if __name__ == "__main__":
    sys.exit(main())
