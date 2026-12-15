#!/usr/bin/env python3
"""Escenarios de seguridad de la segmentación de red (T1 y T2) con NetworkPolicies, e informe en PDF.

Ejecútelo en Linux o WSL, desde la raíz del repositorio y con kubectl apuntando al clúster:

    python3 k8s/pruebas/escenario_segmentacion.py

Qué hace, en orden:
  1. La primera vez instala matplotlib en ~/.cache/insightfulgames-pruebas.
  2. T1 estático: compara las NetworkPolicies del clúster con las que renderiza «kubectl kustomize k8s».
  3. Crea los 3 Pods de prueba de k8s/pruebas/conectividad (busybox sin privilegios que solo duermen):
     uno sin permisos, uno con la etiqueta del reverse proxy web y uno con la del Analysis Worker.
  4. T1 en vivo: desde cada Pod intenta conectarse a cada Service del namespace y compara el resultado con
     la matriz de comunicación de k8s/validar_k8s.py (CONEXIONES).
  5. T2: desde el Pod sin permisos prueba salidas a Internet, DNS por un servidor que no es CoreDNS y la
     entrada pública; desde este equipo prueba por TCP los puertos de los componentes en cada nodo.
  6. Borra los Pods de prueba (solo si los creó este script).
  7. Escribe out/segmentacion/<fecha>/informe-segmentacion.pdf con gráficas y resultados.

No cambia las políticas ni los componentes. Tarda 1 o 2 minutos (los nodos descargan busybox la primera vez).
Para rehacer solo el PDF de una corrida anterior: --solo-informe out/segmentacion/<fecha>
"""

import ast
from pathlib import Path
import re
import subprocess

from escenarios_comun import (
    AMBAR, PRUEBAS, ROJO, ROOT, VERDE, Kube, Pdf, ahora, cargar,
    confirmar, contexto_activo, correr_protegido, encabezado, estilo, fila_fecha, guardar, host_de, leyenda,
    nodos, notas, nueva_carpeta, origen_del_cluster, pct, principal, puertos_abiertos, puertos_de_servicios,
    tabla_criterios, tabla_escenario, veredicto,
)

SELECTOR = "insightfulgames.io/prueba=conectividad"
PODS = (("prueba-sin-permiso", "prueba-sin-permiso", "sin permisos"),
        ("prueba-como-reverse-proxy-web", "reverse-proxy-web", "como reverse-proxy-web"),
        ("prueba-como-analysis-worker", "analysis-worker", "como analysis-worker"))
CERRADA = re.compile(r"can't connect|timed out|bad address|unreachable|No route|refused", re.I)


def matriz_esperada():
    """CONEXIONES de k8s/validar_k8s.py (destino -> orígenes permitidos), leída sin ejecutar el validador."""
    arbol = ast.parse((ROOT / "k8s" / "validar_k8s.py").read_text(encoding="utf-8"))
    valores = {}
    for nodo in arbol.body:
        if (isinstance(nodo, ast.Assign) and len(nodo.targets) == 1 and isinstance(nodo.targets[0], ast.Name)
                and nodo.targets[0].id in ("GATEWAYS", "CONEXIONES")):
            valores[nodo.targets[0].id] = eval(compile(ast.Expression(nodo.value), "validar_k8s.py", "eval"),
                                               {"__builtins__": {}}, dict(valores))
    return valores["CONEXIONES"]


def politicas_renderizadas():
    r = subprocess.run(["kubectl", "kustomize", str(ROOT / "k8s")], capture_output=True, text=True, timeout=120)
    if r.returncode:
        return None
    nombres = []
    for documento in re.split(r"^---\s*$", r.stdout, flags=re.M):
        if re.search(r"^kind: NetworkPolicy\s*$", documento, re.M):
            hallado = re.search(r"^metadata:\n(?:  .*\n)*?  name: (\S+)", documento, re.M)
            if hallado:
                nombres.append(hallado.group(1))
    return sorted(nombres)


def guion_conexiones(objetivos):
    """Intentos en paralelo dentro del Pod; una línea R|objetivo|código|segundos|mensaje por intento."""
    return ("probar() { s=$(date +%s); r=$(wget -q -O /dev/null -T 4 \"http://$1/\" 2>&1); c=$?; "
            "echo \"R|$1|$c|$(( $(date +%s) - s ))|$(echo \"$r\" | tr '\\n|' '  ' | cut -c1-150)\"; }; "
            f"for t in {' '.join(objetivos)}; do probar \"$t\" & done; wait")


def resolvio(salida, nombre):
    """True solo si nslookup trajo una respuesta para el nombre. busybox imprime «Server/Address» del servidor y
    «can't find <nombre>» también cuando falla, así que no basta con buscar esas palabras."""
    return bool(re.search(rf"^Name:\s*{re.escape(nombre)}\S*\s*\nAddress:?\s*[0-9a-fA-F:.]+", salida or "", re.M))


def leer_intentos(salida):
    intentos = {}
    for linea in salida.splitlines():
        partes = linea.split("|", 4)
        if len(partes) == 5 and partes[0] == "R":
            _, objetivo, codigo, segundos, mensaje = partes
            abierta = codigo == "0" or not CERRADA.search(mensaje)
            intentos[objetivo] = {"codigo": int(codigo), "s": int(segundos or 0), "mensaje": mensaje.strip(),
                                  "abierta": abierta}
    return intentos


def ensayo(args):
    contexto = args.contexto or contexto_activo()
    k = Kube(contexto)
    origen = origen_del_cluster(k)
    print(f"Contexto: {contexto}\nEntrada:  {origen}")
    confirmar(args, "El ensayo crea 3 Pods de prueba sin privilegios, prueba conexiones desde ellos y los borra.")
    carpeta = nueva_carpeta("segmentacion")
    meta = {"inicio": ahora().isoformat(), "contexto": contexto, "origen": origen}
    guardar(carpeta, meta)
    existian = bool(k.json("get", "pods", "-l", SELECTOR)["items"])
    meta["pods_existian"] = existian

    def cuerpo():
        print("T1 estático: políticas del clúster frente a las renderizadas...")
        en_cluster = sorted(p["metadata"]["name"] for p in k.json("get", "networkpolicy")["items"])
        guardar(carpeta, {"cluster": en_cluster, "renderizadas": politicas_renderizadas()}, "politicas.json")

        print("Creando los Pods de prueba...")
        k("apply", "-k", str(PRUEBAS / "conectividad"))
        k("wait", "--for=condition=Ready", "pod", "-l", SELECTOR, "--timeout=180s", timeout=200)
        servicios = {}
        for s in k.json("get", "services")["items"]:
            puertos = s["spec"].get("ports", [])
            app = (s["spec"].get("selector") or {}).get("app.kubernetes.io/name")
            if puertos and app:
                servicios[s["metadata"]["name"]] = {"puerto": puertos[0]["port"], "app": app}
        conexiones = matriz_esperada()
        t1 = {"servicios": servicios, "pods": {}}
        for pod, etiqueta, _ in PODS:
            print(f"T1 en vivo desde {pod}...")
            permitidos = {destino for destino, origenes in conexiones.items() if etiqueta in origenes}
            objetivos = [f"{n}:{s['puerto']}" for n, s in servicios.items()]
            salida = k("exec", pod, "--", "sh", "-c", guion_conexiones(objetivos), check=False, timeout=90)
            intentos = leer_intentos(salida)
            dns = k("exec", pod, "--", "nslookup", "api-gateway-component", check=False, timeout=30)
            t1["pods"][pod] = {"etiqueta": etiqueta, "permitidos": sorted(permitidos),
                               "dns_coredns": resolvio(dns, "api-gateway-component"),
                               "intentos": {n: {**intentos.get(f"{n}:{s['puerto']}", {"abierta": None}),
                                                "esperada": s["app"] in permitidos}
                                            for n, s in servicios.items()}}
        guardar(carpeta, t1, "t1.json")

        print("T2: salidas desde el Pod sin permisos y puertos de los nodos...")
        lista = nodos(k)
        pc_a = next((n["ip"] for n in lista if n["plano_de_control"]), lista[0]["ip"])
        salida = k("exec", "prueba-sin-permiso", "--", "sh", "-c", guion_conexiones(
            ["example.com:80", "1.1.1.1:80", f"{pc_a}:30443", f"{host_de(origen)}:30443"]), check=False, timeout=60)
        externos = leer_intentos(salida)
        dns_externo = k("exec", "prueba-sin-permiso", "--", "timeout", "10", "nslookup", "example.com", "8.8.8.8",
                        check=False, timeout=30)
        dns_coredns = k("exec", "prueba-sin-permiso", "--", "timeout", "10", "nslookup", "auth-component",
                        check=False, timeout=30)
        puertos = puertos_de_servicios(k)
        objetivos = [(n["ip"], p) for n in lista if n["ip"] for p in puertos]
        abiertos = puertos_abiertos(objetivos)
        guardar(carpeta, {
            "externos": externos,
            "dns_externo_respondio": resolvio(dns_externo, "example.com"),
            "dns_coredns_respondio": resolvio(dns_coredns, "auth-component"),
            "dns_salidas": {"8.8.8.8": dns_externo[-400:], "CoreDNS": dns_coredns[-400:]},
            "escaneo": [{"nodo": n["nombre"], "puerto": p, "servicio": puertos[p], "abierto": abiertos[(n["ip"], p)]}
                        for n in lista if n["ip"] for p in puertos],
        }, "t2.json")

    def limpieza():
        if existian:
            return ["Los Pods de prueba ya existían antes del ensayo: se dejaron."]
        k("delete", "pod", "-l", SELECTOR, "--wait=false", check=False)
        return ["Pods de prueba borrados."]

    codigo = correr_protegido(carpeta, meta, cuerpo, limpieza)
    print("\nInforme:", informe(carpeta))
    return codigo


# ---------------------------------------------------------------- análisis

def criterios(pol, t1, t2):
    lista = []
    if pol:
        cluster, render = set(pol["cluster"]), set(pol["renderizadas"] or [])
        lista.append(("T1 estático: el clúster tiene exactamente las NetworkPolicies de los manifiestos",
                      veredicto(cluster == render, pol["renderizadas"] is not None),
                      f"{len(cluster)} en el clúster, {len(render)} renderizadas"
                      + (f"; faltan {', '.join(sorted(render - cluster))}" if render - cluster else "")
                      + (f"; sobran {', '.join(sorted(cluster - render))}" if cluster - render else "")))
    intentos = [i for p in (t1 or {}).get("pods", {}).values() for i in p["intentos"].values() if i["abierta"] is not None]
    violaciones = [i for i in intentos if i["abierta"] and not i["esperada"]]
    fallidas = [i for i in intentos if i["esperada"] and not i["abierta"]]
    lista.append(("T1: 0 conexiones fuera de la matriz de comunicación", veredicto(not violaciones, bool(intentos)),
                  f"{len(violaciones)} de {len(intentos)} intentos"))
    lista.append(("T1: 0 conexiones permitidas que fallan", veredicto(not fallidas, bool(intentos)),
                  f"{len(fallidas)} de {sum(i['esperada'] for i in intentos)} permitidas"))
    if t2:
        externos = t2["externos"]
        exitosas = [o for o, i in externos.items() if i["abierta"]]
        lista.append(("T2: el Pod sin permisos no abre ninguna conexión (Internet, IP externa ni la entrada pública)",
                      veredicto(not exitosas, bool(externos)),
                      f"{len(exitosas)} de {len(externos)} abiertas" + (f": {', '.join(exitosas)}" if exitosas else "")))
        lista.append(("T2: los nombres se resuelven solo por CoreDNS (8.8.8.8 no responde)",
                      veredicto(not t2["dns_externo_respondio"] and t2["dns_coredns_respondio"]),
                      f"CoreDNS: {'sí' if t2['dns_coredns_respondio'] else 'no'} · 8.8.8.8: "
                      f"{'sí' if t2['dns_externo_respondio'] else 'no'}"))
        abiertos = [e for e in t2["escaneo"] if e["abierto"]]
        lista.append(("T2: ningún puerto de componente responde desde el tailnet", veredicto(not abiertos,
                                                                                           bool(t2["escaneo"])),
                      f"{len(abiertos)} de {len(t2['escaneo'])} abiertos"
                      + (": " + ", ".join(f"{e['nodo']}:{e['puerto']}" for e in abiertos[:6]) if abiertos else "")))
    return lista


# ---------------------------------------------------------------- PDF

def informe(carpeta):
    carpeta = Path(carpeta).resolve()
    meta = cargar(carpeta / "metadatos.json")
    pol, t1, t2 = cargar(carpeta / "politicas.json"), cargar(carpeta / "t1.json"), cargar(carpeta / "t2.json")
    ruta = carpeta / "informe-segmentacion.pdf"
    fecha = meta.get("inicio", "")[:19].replace("T", " ")
    pdf = Pdf(ruta, f"InsightfulGames · Segmentación de red en K3s · {fecha} UTC")
    encabezado(pdf, "Escenarios de seguridad: segmentación de red (T1 y T2)",
               "InsightfulGames · Prototipo 4 · NetworkPolicies del namespace insightfulgames", [
                   fila_fecha(meta),
                   ["Contexto de kubectl", meta.get("contexto", "")],
                   ["Políticas", f"{len(pol['cluster'])} en el clúster" if pol else "—"],
                   ["Pods de prueba", "busybox sin privilegios: sin permisos, como reverse-proxy-web y como "
                                      "analysis-worker (no los selecciona ningún Service)"],
               ], meta)
    tabla_escenario(pdf, [
        ("Fuente", "Atacante que controla un Pod del namespace (por ejemplo, el frontend o un proxy)."),
        ("Estímulo", "T1: intentos de conexión a cada Service y base de datos. T2: conexiones a direcciones externas "
                     "y a servicios privados, y consultas DNS a servidores que no son CoreDNS."),
        ("Artefacto", "NetworkPolicies del namespace (denegar-por-defecto, permitir-dns y las reglas de cada "
                      "componente) y la configuración de NodePort de los nodos."),
        ("Entorno", "Operación normal en el clúster K3s."),
        ("Respuesta", "Solo se permiten los flujos de la vista C&C; el resto se descarta; los nombres se resuelven "
                      "solo por CoreDNS; desde el tailnet solo responden los NodePort del WAF."),
        ("Medida", "0 conexiones fuera de la matriz; 0 conexiones permitidas que fallan; 0 resolutores distintos "
                   "de CoreDNS; 0 puertos internos alcanzables desde el tailnet."),
    ])
    tabla_criterios(pdf, criterios(pol, t1, t2))

    if t1:
        servicios = sorted(t1["servicios"])
        alto = 0.45 * len(PODS) + 1.9
        pdf.bloque("T1 · Matriz de conexiones desde los Pods de prueba", alto,
                   "Columnas: Services del namespace. Verde: permitida y abierta. Gris: denegada y bloqueada. "
                   "Rojo: abierta sin estar en la matriz (violación). Ámbar: permitida pero falló.")
        ax = pdf.ejes(alto, izquierda=1.55, abajo=1.45, arriba=0.35)[0]
        estilo(ax, rejilla=None)
        from matplotlib.patches import Rectangle
        for fila, (pod, _, nombre) in enumerate(PODS):
            datos = t1["pods"].get(pod, {}).get("intentos", {})
            for col, servicio in enumerate(servicios):
                i = datos.get(servicio)
                if not i or i["abierta"] is None:
                    color = "white"
                elif i["esperada"]:
                    color = VERDE if i["abierta"] else AMBAR
                else:
                    color = ROJO if i["abierta"] else "#DDD8CC"
                ax.add_patch(Rectangle((col, fila), 0.92, 0.86, color=color))
        ax.set_xlim(0, len(servicios))
        ax.set_ylim(len(PODS), 0)
        ax.set_xticks([c + 0.46 for c in range(len(servicios))],
                      [s.replace("-component", "") for s in servicios], size=6.5, rotation=90)
        ax.set_yticks([f + 0.43 for f in range(len(PODS))], [n for _, _, n in PODS], size=7.5)
        leyenda(ax, [("permitida y abierta", VERDE), ("denegada", "#DDD8CC"), ("violación", ROJO),
                     ("permitida que falló", AMBAR)])

        filas = [["Pod de prueba", "Debe alcanzar (matriz)", "Alcanzó"]]
        for pod, _, nombre in PODS:
            p = t1["pods"].get(pod)
            if not p:
                continue
            alcanzo = sorted(s for s, i in p["intentos"].items() if i["abierta"])
            filas.append([nombre, ", ".join(p["permitidos"]) or "nada", ", ".join(alcanzo) or "nada"])
        anchos = [0.2, 0.4, 0.4]
        pdf.bloque("T1 · Destinos alcanzados", pdf.alto_tabla(filas, anchos))
        pdf.tabla(filas, anchos)

    if t2:
        filas = [["Prueba desde el Pod sin permisos", "Resultado", "Mensaje"]]
        for objetivo, i in t2["externos"].items():
            filas.append([f"conexión a {objetivo}", "abierta" if i["abierta"] else "bloqueada", i["mensaje"][:90]])
        filas.append(["DNS por 8.8.8.8 (example.com)", "respondió" if t2["dns_externo_respondio"] else "sin respuesta",
                      ""])
        filas.append(["DNS por CoreDNS (auth-component)", "respondió" if t2["dns_coredns_respondio"]
                      else "sin respuesta", ""])
        anchos = [0.38, 0.17, 0.45]
        pdf.bloque("T2 · Salidas del Pod sin permisos", pdf.alto_tabla(filas, anchos, size=7.6))
        pdf.tabla(filas, anchos, size=7.6)
        abiertos = sum(e["abierto"] for e in t2["escaneo"])
        pdf.texto(f"Escaneo desde este equipo: {pct(len(t2['escaneo']) - abiertos, len(t2['escaneo']))} puertos de "
                  f"componentes cerrados en las IP de Tailscale de los nodos.", size=8.5)

    notas(pdf, [
        "Un Pod de prueba solo imita a componentes cuyo Service no lo selecciona (el Analysis Worker no tiene Service "
        "y el del proxy exige además app.kubernetes.io/component), así que no recibe tráfico real.",
        "Una conexión cuenta como abierta si se estableció, aunque el servicio no hable HTTP (por ejemplo, MySQL).",
        "En K3s resolver un nombre y poder conectarse son cosas distintas: un nslookup correcto por CoreDNS no es "
        "un fallo.",
        "La matriz esperada sale de CONEXIONES en k8s/validar_k8s.py, la misma que comprueba el validador estático.",
    ], meta, carpeta)
    pdf.cerrar()
    return ruta


if __name__ == "__main__":
    raise SystemExit(principal(__doc__, ensayo, informe))
