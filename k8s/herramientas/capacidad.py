"""Comprueba si los requests de los manifiestos caben en el clúster K3s con 3 nodos y con 2 nodos supervivientes.

Solo lee: renderiza los manifiestos (render.py, sin contactar el clúster) y, opcionalmente, un archivo JSON con los nodos
reales obtenido antes con un comando de lectura.

    python k8s/herramientas/capacidad.py --nodo 4,8Gi --nodo 4,8Gi --nodo 4,8Gi
    python k8s/herramientas/capacidad.py --nodo 4,16Gi --nodo 4,8Gi --nodo 4,8Gi --etapa 1-datos
    python k8s/herramientas/capacidad.py --nodo 4,6Gi --nodo 4,6Gi --nodo 4,6Gi --carpeta perfiles/reducido/etapas/5-borde
    kubectl get nodes -o json > nodos.json        # lectura; fuera del repositorio
    python k8s/herramientas/capacidad.py --nodos-json nodos.json

Modelo (aproximado, no sustituye a la prueba real):
  - Cuenta los requests de todos los contenedores de cada Pod (el scheduler solo mira requests; los limits se
    informan para ver la sobreasignación).
  - A la capacidad de cada nodo se le resta una reserva para K3s y los Pods de kube-system (--reserva). Por
    defecto 400m de CPU y 900Mi de memoria por nodo: estimación para un nodo K3s con CoreDNS, metrics-server y
    local-path-provisioner. Con --nodos-json se usa "allocatable" (K3s no reserva nada por defecto, así
    que allocatable ≈ capacidad) y también se resta la reserva.
  - Coloca los Pods de mayor a menor en el nodo con más hueco. La antiafinidad obligatoria de las bases y RabbitMQ impide dos
    copias en el mismo nodo; las demás réplicas pueden compartir nodo (topologySpread con ScheduleAnyway).
  - Escenario de fallo: se quita cada nodo por turnos y se recolocan TODOS los Pods en los dos restantes.
  - No modela los volúmenes locales ni las etiquetas de PC-A: con local-path una base no cambia de nodo, y si cae PC-A
    los WAF no pueden moverse.
"""

import argparse
import json
import sys
from pathlib import Path

from render import RenderError, render

K8S = Path(__file__).resolve().parents[1]
ETAPAS = sorted(p.name for p in (K8S / "etapas").iterdir() if p.is_dir())


def cpu(v):
    v = str(v)
    return float(v[:-1]) / 1000 if v.endswith("m") else float(v)


def mem(v):
    v = str(v)
    units = {"Ki": 2**10, "Mi": 2**20, "Gi": 2**30, "K": 1e3, "M": 1e6, "G": 1e9}
    for u in ("Ki", "Mi", "Gi", "K", "M", "G"):
        if v.endswith(u):
            return float(v[: -len(u)]) * units[u]
    return float(v)


def mib(b):
    return f"{b / 2**20:,.0f}Mi"


def pods_of(docs):
    """[(nombre_pod, componente, cpu_req, mem_req, cpu_lim, mem_lim, antiafinidad_obligatoria)]"""
    out = []
    for d in docs:
        if d["kind"] not in ("Deployment", "StatefulSet"):
            continue
        spec = d["spec"]["template"]["spec"]
        res = [c.get("resources") or {} for c in spec["containers"]]
        req = [r.get("requests") or {} for r in res]
        lim = [r.get("limits") or {} for r in res]
        # initContainers: el request efectivo es el máximo entre ellos y la suma de los normales
        init = [(c.get("resources") or {}).get("requests") or {} for c in spec.get("initContainers") or []]
        rc = max([sum(cpu(x.get("cpu", 0)) for x in req)] + [cpu(x.get("cpu", 0)) for x in init])
        rm = max([sum(mem(x.get("memory", 0)) for x in req)] + [mem(x.get("memory", 0)) for x in init])
        lc = sum(cpu(x.get("cpu", 0)) for x in lim)
        lm = sum(mem(x.get("memory", 0)) for x in lim)
        anti = bool((spec.get("affinity") or {}).get("podAntiAffinity", {})
                    .get("requiredDuringSchedulingIgnoredDuringExecution"))
        name = d["metadata"]["name"]
        for i in range(d["spec"].get("replicas", 1)):
            out.append((f"{name}-{i}", name, rc, rm, lc, lm, anti))
    return out


def place(pods, nodes):
    """Coloca los Pods (mayor memoria primero) en el nodo con más memoria libre. Devuelve (colocación, pendientes)."""
    free = {n: [c, m] for n, (c, m) in nodes.items()}
    where, pending = {n: [] for n in nodes}, []
    for p in sorted(pods, key=lambda p: (p[3], p[2]), reverse=True):
        cands = [n for n in free if free[n][0] >= p[2] - 1e-9 and free[n][1] >= p[3]
                 and not (p[6] and any(q[1] == p[1] for q in where[n]))]
        if not cands:
            pending.append(p)
            continue
        n = max(cands, key=lambda n: (free[n][1], free[n][0]))
        free[n][0] -= p[2]
        free[n][1] -= p[3]
        where[n].append(p)
    return where, pending, free


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--etapa", default=None, choices=ETAPAS, help="por defecto, k8s/ completo")
    ap.add_argument("--carpeta", default=None,
                    help="otra carpeta de Kustomize, relativa a k8s/ (p. ej. perfiles/reducido/etapas/5-borde)")
    ap.add_argument("--nodo", action="append", default=[], help="CPU,MEMORIA de un nodo, p. ej. 4,8Gi (repetir por nodo)")
    ap.add_argument("--nodos-json", help="salida de `kubectl get nodes -o json` (usa status.allocatable)")
    ap.add_argument("--reserva", default="400m,900Mi", help="reserva por nodo para K3s y kube-system (CPU,MEMORIA)")
    a = ap.parse_args()

    if a.etapa and a.carpeta:
        sys.exit("--etapa y --carpeta no se combinan")
    path = K8S / "etapas" / a.etapa if a.etapa else K8S / a.carpeta if a.carpeta else K8S
    if not (path / "kustomization.yaml").is_file():
        sys.exit(f"{path} no tiene kustomization.yaml")
    try:
        pods = pods_of(render(path))
    except RenderError as e:
        sys.exit(str(e))

    print(f"Manifiestos: {path.relative_to(K8S.parent)}")
    print(f"\n{'Componente':32} {'Pods':>4} {'req CPU':>8} {'req mem':>9} {'lim CPU':>8} {'lim mem':>9}")
    comps = {}
    for p in pods:
        c = comps.setdefault(p[1], [0, 0.0, 0.0, 0.0, 0.0])
        c[0] += 1
        for i in range(4):
            c[i + 1] += p[i + 2]
    for n, (k, rc, rm, lc, lm) in comps.items():
        print(f"{n:32} {k:>4} {rc:>8.2f} {mib(rm):>9} {lc:>8.2f} {mib(lm):>9}")
    tot = [sum(c[i] for c in comps.values()) for i in range(5)]
    print(f"{'TOTAL':32} {tot[0]:>4} {tot[1]:>8.2f} {mib(tot[2]):>9} {tot[3]:>8.2f} {mib(tot[4]):>9}")
    big = max(pods, key=lambda p: p[3])
    print(f"Pod con más memoria pedida: {big[1]} ({mib(big[3])}, {big[2]:.2f} CPU)")

    rc_, rm_ = a.reserva.split(",")
    reserve = (cpu(rc_), mem(rm_))
    nodes = {}
    if a.nodos_json:
        data = json.loads(Path(a.nodos_json).read_text(encoding="utf-8-sig"))
        for n in data["items"]:
            al = n["status"]["allocatable"]
            nodes[n["metadata"]["name"]] = (cpu(al["cpu"]), mem(al["memory"]))
    for i, spec in enumerate(a.nodo, 1):
        c, m = spec.split(",")
        nodes[f"nodo-{i}"] = (cpu(c), mem(m))
    if not nodes:
        print("\nSin nodos (--nodo o --nodos-json): solo se muestran los totales.")
        print("Para que quepa con un nodo caído, los 2 supervivientes deben sumar, ADEMÁS de su reserva, al menos "
              f"{tot[1]:.2f} CPU y {mib(tot[2])} de requests.")
        return 0
    usable = {n: (c - reserve[0], m - reserve[1]) for n, (c, m) in nodes.items()}
    print(f"\nNodos (capacidad - reserva {a.reserva}):")
    for n, (c, m) in usable.items():
        print(f"  {n:24} {c:5.2f} CPU  {mib(m):>9}")

    ok = True

    def scenario(title, ns):
        nonlocal ok
        where, pending, free = place(pods, ns)
        print(f"\n== {title}")
        for n in ns:
            used_c = ns[n][0] - free[n][0]
            used_m = ns[n][1] - free[n][1]
            print(f"  {n:24} {len(where[n]):>2} Pods  CPU {used_c:5.2f}/{ns[n][0]:.2f}  mem {mib(used_m):>8}/{mib(ns[n][1])}")
        bases = [p for p in pending if p[6]]
        other = [p for p in pending if not p[6]]
        if bases and len(ns) < 3:
            print(f"  ESPERADO: {len(bases)} copia(s) de bases y RabbitMQ Pending (antiafinidad: una por nodo).")
        if other or (bases and len(ns) >= 3):
            ok = False
            print("  NO CABE: Pending -> " + ", ".join(p[0] for p in other + (bases if len(ns) >= 3 else [])))
        else:
            print("  Cabe (según requests).")

    scenario(f"{len(usable)} nodos", usable)
    if len(usable) >= 2:
        for lost in usable:
            scenario(f"cae {lost}: quedan {len(usable) - 1}", {n: v for n, v in usable.items() if n != lost})
    lim_ratio = tot[4] / max(sum(m for _, m in usable.values()), 1)
    print(f"\nSuma de limits de memoria / memoria utilizable de todos los nodos: {lim_ratio:.0%} "
          "(por encima de 100 %, si todos los Pods llegan a su límite a la vez el kernel mata procesos por OOM).")
    print("\nResultado:", "cabe en todos los escenarios" if ok else "NO cabe en algún escenario (ver arriba)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
