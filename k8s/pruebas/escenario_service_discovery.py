#!/usr/bin/env python3
"""Escenario de confiabilidad RS2: descubrimiento de las réplicas de Game Logic, e informe en PDF.

Ejecútelo en Linux o WSL, desde la raíz del repositorio y con kubectl apuntando al clúster:

    python3 k8s/pruebas/escenario_service_discovery.py

Qué hace, en orden:
  1. La primera vez instala matplotlib en ~/.cache/insightfulgames-pruebas.
  2. Comprueba que Game Logic y los dos gateways no usen las imágenes anteriores al descubrimiento nativo.
  3. Pide el usuario y la clave de una cuenta de prueba (el token queda en una carpeta temporal privada).
  4. Marca el namespace como laboratorio (testing.insightfulgames/discovery) y corre
     k8s/pruebas/service_discovery.py: escala Game Logic 3 → 1 → 2 → 1 → 2 → 0 → 3 mientras consulta una
     partida por los gateways web y móvil y lee los EndpointSlices cada 0,25 s.
  5. Ese ejecutor siempre devuelve Game Logic a 3 réplicas; al final se quita la marca si la puso este script.
  6. Escribe out/service-discovery/<fecha>/informe-service-discovery.pdf con gráficas y resultados.

Durante unos segundos Game Logic queda sin réplicas (se espera 503). Tarda entre 5 y 8 minutos.
Para rehacer solo el PDF de una corrida anterior: --solo-informe out/service-discovery/<fecha>
"""

from pathlib import Path
import shutil
import sys

from escenarios_comun import (
    AMBAR, AZUL, NARANJA, PRUEBAS, ROJO, SUAVE, VERDE, EtiquetaTemporal, Kube, Pdf, ahora, cargar,
    carpeta_privada, confirmar, contexto_activo, correr_protegido, crear_sesion, encabezado, estilo,
    exigir_imagenes_nuevas, fila_fecha, fila_imagenes, guardar, imagenes_de, leyenda, notas, nueva_carpeta,
    origen_del_cluster, principal, seg, seguir_proceso, sin_datos, tabla_criterios, tabla_escenario, veredicto,
)

LOGICA = "game-logic-component"
GATEWAYS = ["api-gateway-component", "api-gateway-mobile"]
ETIQUETA = "testing.insightfulgames/discovery"
LIMITE = 5


def ensayo(args):
    contexto = args.contexto or contexto_activo()
    k = Kube(contexto)
    origen = origen_del_cluster(k)
    imagenes = imagenes_de(k, [LOGICA, *GATEWAYS])
    exigir_imagenes_nuevas(imagenes, [LOGICA, *GATEWAYS], "el descubrimiento nativo de Game Logic")
    print(f"Contexto: {contexto}\nEntrada:  {origen}")
    confirmar(args, "El ensayo escala Game Logic varias veces y lo deja unos segundos sin réplicas.")

    carpeta = nueva_carpeta("service-discovery")
    meta = {"inicio": ahora().isoformat(), "contexto": contexto, "origen": origen, "imagenes": imagenes}
    guardar(carpeta, meta)
    marca = EtiquetaTemporal(k, ETIQUETA)

    def cuerpo():
        with carpeta_privada("ig-sd-") as privado:
            sesion = privado / "sesion.json"
            crear_sesion(origen, sesion, "Cuenta de prueba")
            marca.poner()
            print("\nCorriendo service_discovery.py (entre 5 y 8 minutos)...")
            salida = carpeta / "salida-service_discovery.txt"
            codigo = seguir_proceso([sys.executable, "-B", str(PRUEBAS / "service_discovery.py"), "--execute",
                                     "--test-context", contexto, "--origin", origen, "--session", str(sesion)],
                                    salida)
        meta["codigo_service_discovery"] = codigo
        lineas = salida.read_text(encoding="utf-8").splitlines()
        origen_json = next((Path(l.strip()) for l in lineas if l.strip().endswith("resultado.json")), None)
        if origen_json and origen_json.exists():
            shutil.copy(origen_json, carpeta / "resultado.json")
            meta["evidencia_original"] = str(origen_json)
        else:
            raise RuntimeError("service_discovery.py no dejó resultado.json; revise salida-service_discovery.txt")
        if codigo and len(lineas) > 1:
            meta["aviso"] = " ".join(lineas[1:])[:300]
        return codigo

    def limpieza():
        notas = [marca.quitar()]
        despliegue = k.json("get", "deployment", LOGICA)
        listas = despliegue["status"].get("readyReplicas", 0)
        notas.append(f"Game Logic quedó con {listas} réplica(s) lista(s) de {despliegue['spec'].get('replicas')}."
                     + ("" if listas == 3 else " Use: kubectl -n insightfulgames scale deployment/"
                        f"{LOGICA} --replicas=3"))
        return notas

    codigo = correr_protegido(carpeta, meta, cuerpo, limpieza)
    print("\nInforme:", informe(carpeta))
    return codigo


# ---------------------------------------------------------------- análisis

def criterios(r):
    def tiempo(clave, texto):
        dato = (r or {}).get(clave)
        if not dato:
            return (texto, "Sin datos", "—")
        resultado = {"cumple": "Cumple", "excede": "No cumple"}.get(dato["criterio"], "Incompleta")
        return (texto, resultado, f"entre {dato['min_s']:.2f} y {dato['max_s']:.2f} s (límite {LIMITE} s)")

    alta_http = (r or {}).get("alta_http", {})
    primer = (r or {}).get("primer_200_solo_superviviente_s", {})
    return [
        tiempo("alta", "Una réplica nueva y sana queda publicada en el Service en 5 s o menos"),
        tiempo("baja", "Una réplica detenida sale del Service en 5 s o menos"),
        tiempo("reincorporacion", "Un Pod sustituto vuelve a quedar publicado en 5 s o menos"),
        ("Sin fallos por los gateways mientras se agregaba la réplica",
         veredicto(alta_http and all(v["muestras"] > 0 and v["fallos"] == 0 for v in alta_http.values()),
                   bool(alta_http)),
         " · ".join(f"{lado}: {v['fallos']} fallos de {v['muestras']}" for lado, v in alta_http.items()) or "—"),
        ("El acceso siguió por la réplica restante tras la baja",
         veredicto(bool(primer), r is not None),
         " · ".join(f"{lado}: primer 200 a {s:.1f} s de la baja" for lado, s in primer.items()) or "—"),
        ("Con cero réplicas ambos gateways responden 503 SERVICES_UNAVAILABLE",
         veredicto((r or {}).get("sin_endpoints_503"), r is not None), "sí" if (r or {}).get("sin_endpoints_503") else "—"),
        ("Al restaurar 3 réplicas, ambos gateways vuelven a acceder sin cambiar el nombre del Service",
         veredicto((r or {}).get("acceso_restaurado"), r is not None),
         f"ClusterIP {r['dns']['cluster_ip']} estable" if r and r.get("dns") else "—"),
    ]


# ---------------------------------------------------------------- PDF

def informe(carpeta):
    carpeta = Path(carpeta).resolve()
    meta = cargar(carpeta / "metadatos.json")
    r = cargar(carpeta / "resultado.json")
    ruta = carpeta / "informe-service-discovery.pdf"
    fecha = meta.get("inicio", "")[:19].replace("T", " ")
    pdf = Pdf(ruta, f"InsightfulGames · Service Discovery en K3s · {fecha} UTC")
    encabezado(pdf, "Escenario de confiabilidad RS2: Service Discovery",
               "InsightfulGames · Prototipo 4 · réplicas de Game Logic descubiertas y retiradas solas", [
                   fila_fecha(meta),
                   ["Contexto de kubectl", meta.get("contexto", "")],
                   ["Entrada probada", f"{meta.get('origen', '')} (web) y puerto 30444 (móvil): GET de una partida"],
                   fila_imagenes(meta),
                   ["Service", f"{LOGICA} · ClusterIP {r['dns']['cluster_ip'] if r and r.get('dns') else '—'}"],
               ], meta)
    if meta.get("aviso"):
        pdf.texto(f"Aviso del ejecutor: {meta['aviso']}", size=8.5, color=SUAVE)
    tabla_escenario(pdf, [
        ("Fuente", "Una acción de escalado o la falla de una instancia de Game Logic."),
        ("Estímulo", "Game Logic pasa por 3 → 1 → 2 → 1 → 2 → 0 → 3 réplicas mientras los dos gateways consultan "
                     "una partida cada segundo."),
        ("Artefacto", "Service de Game Logic, CoreDNS, EndpointSlices, sonda de readiness y ambos gateways."),
        ("Entorno", "Operación normal en K3s; los gateways siempre usan el mismo nombre de Service."),
        ("Respuesta", "La réplica sana se agrega y recibe conexiones; la detenida se retira; con cero réplicas "
                      "ambos gateways responden 503 SERVICES_UNAVAILABLE."),
        ("Medida", "Publicación de una réplica sana en ≤ 5 s; retiro de una réplica caída en ≤ 5 s; el acceso "
                   "continúa por las réplicas restantes."),
    ])
    tabla_criterios(pdf, criterios(r), nota="Cada tiempo se acota entre dos lecturas (cada 0,25 s): «entre a y b "
                                            "s». Cumple si la cota superior es de 5 s o menos.")

    pdf.bloque("Endpoints listos y respuestas de los gateways", 5.2,
               "Arriba, endpoints listos del Service de Game Logic. Abajo, cada consulta de la partida por gateway: "
               "verde, 200; ámbar, 503; rojo, otro error. Las líneas marcan cuándo la réplica nueva quedó sana "
               "(alta), cuándo se pidió la baja y cuándo quedó sano el sustituto.")
    arriba, abajo = pdf.ejes(5.2, filas=2, separacion=0.45, arriba=0.45)
    for ax in (arriba, abajo):
        estilo(ax)
    if not r or not r.get("endpoints"):
        sin_datos(arriba)
        sin_datos(abajo)
    else:
        t0 = min([e["start"] for e in r["endpoints"]]
                 + [m["start"] for lado in r["http"].values() for m in lado])
        puntos = [(e["start"] - t0, len(e["ready"])) for e in r["endpoints"]]
        arriba.step([x for x, _ in puntos], [y for _, y in puntos], where="post", color=AZUL, linewidth=1.4)
        arriba.set_ylim(-0.2, 3.5)
        arriba.set_yticks(range(4))
        arriba.set_ylabel("Endpoints listos", size=8, color=SUAVE)
        for fila, (lado, nombre) in enumerate((("web", "Gateway web"), ("movil", "Gateway móvil"))):
            for estado, color in ((200, VERDE), (503, AMBAR), (None, ROJO)):
                xs = [m["start"] - t0 for m in r["http"].get(lado, [])
                      if (m["status"] == estado if estado else m["status"] not in (200, 503))]
                abajo.scatter(xs, [fila] * len(xs), s=9, color=color, marker="|" if estado == 200 else "o",
                              linewidths=0.9)
        abajo.set_yticks([0, 1], ["Gateway web", "Gateway móvil"], size=8)
        abajo.set_ylim(-0.6, 1.6)
        abajo.set_xlabel("Segundos desde el inicio del ensayo", size=8, color=SUAVE)
        marcas = [("alta", "alta", VERDE), ("baja", "baja", ROJO), ("reincorporacion", "sustituto", NARANJA)]
        for clave, texto, color in marcas:
            dato = r.get(clave)
            if dato:
                x = dato["estimulo"][0] - t0
                for ax in (arriba, abajo):
                    ax.axvline(x, color=color, linestyle="--", linewidth=0.9)
                arriba.text(x, 3.3, f" {texto}", size=7, color=color)
        leyenda(arriba, [("endpoints listos", AZUL), ("200", VERDE), ("503", AMBAR), ("otro error", ROJO)])

    filas = [["Paso", "Estímulo", "Cota inferior", "Cota superior", "Resultado"]]
    for clave, nombre, estimulo in (("alta", "Alta de una réplica", "la réplica nueva queda sana"),
                                    ("baja", "Baja de una réplica", "kubectl scale a 1"),
                                    ("reincorporacion", "Reincorporación", "el sustituto queda sano")):
        dato = (r or {}).get(clave)
        filas.append([nombre, estimulo, seg(dato and dato["min_s"], 2), seg(dato and dato["max_s"], 2),
                      dato["criterio"] if dato else "—"])
    anchos = [0.22, 0.3, 0.16, 0.16, 0.16]
    pdf.bloque("Tiempos de publicación y retiro", pdf.alto_tabla(filas, anchos))
    pdf.tabla(filas, anchos)

    notas(pdf, [
        "La réplica que se retira en la baja es la original (se le baja el pod-deletion-cost), así que el acceso "
        "solo sigue si la réplica agregada ya atiende.",
        "Los gateways nunca cambian de nombre de destino: siempre llaman a game-logic-component:8082.",
        "Game Logic se considera sana cuando su /ready responde (comprueba MongoDB cada 2 s).",
    ], meta, carpeta)
    pdf.cerrar()
    return ruta


if __name__ == "__main__":
    raise SystemExit(principal(__doc__, ensayo, informe))
