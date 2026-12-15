#!/usr/bin/env python3
"""Escenario de seguridad: Rate Limiting (cuota por usuario compartida entre gateways), e informe en PDF.

Ejecútelo en Linux o WSL, desde la raíz del repositorio y con kubectl apuntando al clúster:

    python3 k8s/pruebas/escenario_cuota.py

Qué hace, en orden:
  1. La primera vez instala matplotlib, httpx y python-chess en ~/.cache/insightfulgames-pruebas.
  2. Comprueba que Auth y los gateways no usen las imágenes anteriores a la cuota compartida y que haya
     3 réplicas web listas.
  3. Pide el usuario y la clave de dos cuentas de prueba distintas (los tokens quedan en una carpeta temporal).
  4. Abre un port-forward a cada una de las 3 réplicas del gateway web y marca el namespace como laboratorio
     (testing.insightfulgames/security). Corre k8s/pruebas/cuota_seguridad.py: cinco creaciones repartidas
     entre la entrada web, cada réplica y la entrada móvil; la sexta (web) y otra móvil deben recibir 429;
     otra cuenta conserva su cupo; PGN y Tutor tienen cupos propios; tras Retry-After el cupo se renueva.
  5. Cierra los port-forward y quita la marca si la puso este script.
  6. Escribe out/cuota/<fecha>/informe-cuota.pdf con gráficas y resultados.

Usa el cupo de creación de partidas y de análisis de la primera cuenta durante un minuto. Tarda unos 2 minutos.
Para rehacer solo el PDF de una corrida anterior: --solo-informe out/cuota/<fecha>
"""

from pathlib import Path
import sys

from escenarios_comun import (
    AMBAR, PRUEBAS, ROJO, VERDE, EtiquetaTemporal, Kube, Pdf, ahora, cargar, carpeta_privada,
    confirmar, contexto_activo, correr_protegido, crear_sesion, encabezado, estilo, exigir_imagenes_nuevas,
    fila_fecha, fila_imagenes, guardar, imagenes_de, leer_token, leyenda, notas, nueva_carpeta, origen_del_cluster,
    pod_listo, principal, reenvios, seguir_proceso, sin_datos, tabla_criterios, tabla_escenario, veredicto,
)

WEB, MOVIL, AUTH = "api-gateway-component", "api-gateway-mobile", "auth-component"
ETIQUETA = "testing.insightfulgames/security"
PAQUETES = ["matplotlib>=3.8", "httpx==0.27.0", "chess==1.11.2"]


def ensayo(args):
    contexto = args.contexto or contexto_activo()
    k = Kube(contexto)
    origen = origen_del_cluster(k)
    imagenes = imagenes_de(k, [AUTH, WEB, MOVIL])
    exigir_imagenes_nuevas(imagenes, [AUTH, WEB, MOVIL], "la cuota compartida")
    pods = sorted(p["metadata"]["name"] for p in k.json("get", "pods", "-l", f"app.kubernetes.io/name={WEB}")["items"]
                  if pod_listo(p))
    if len(pods) != 3:
        raise SystemExit(f"El gateway web debe tener 3 réplicas listas (tiene {len(pods)}).")
    print(f"Contexto: {contexto}\nEntrada:  {origen}\nRéplicas web: {', '.join(pods)}")
    confirmar(args, "El ensayo agota durante un minuto el cupo de creación de partidas y de análisis de la "
                    "primera cuenta.")

    carpeta = nueva_carpeta("cuota")
    meta = {"inicio": ahora().isoformat(), "contexto": contexto, "origen": origen, "imagenes": imagenes,
            "replicas": pods}
    guardar(carpeta, meta)
    marca = EtiquetaTemporal(k, ETIQUETA)

    def cuerpo():
        with carpeta_privada("ig-cuota-") as privado:
            s1, s2 = privado / "cuenta1.json", privado / "cuenta2.json"
            crear_sesion(origen, s1, "Cuenta 1 (agota su cupo)")
            crear_sesion(origen, s2, "Cuenta 2 (otro usuario; debe ser distinta de la primera)")
            if leer_token(s1) == leer_token(s2):
                raise RuntimeError("Las dos cuentas deben ser distintas")
            marca.poner()
            with reenvios(contexto, [(f"pod/{pod}", 8080) for pod in pods]) as puertos:
                meta["puertos"] = dict(zip(pods, puertos))
                guardar(carpeta, meta)
                print("\nCorriendo cuota_seguridad.py (unos 2 minutos)...")
                orden = [sys.executable, "-B", str(PRUEBAS / "cuota_seguridad.py"), "--execute", "--test-context",
                         contexto, "--origin", origen, "--session", str(s1), "--other-session", str(s2),
                         "--output", str(carpeta / "resultados.json")]
                for puerto in puertos:
                    orden += ["--replica-port", str(puerto)]
                codigo = seguir_proceso(orden, carpeta / "salida-cuota_seguridad.txt")
        meta["codigo_cuota"] = codigo
        texto = (carpeta / "salida-cuota_seguridad.txt").read_text(encoding="utf-8")
        if "Traceback" in texto:
            raise RuntimeError("cuota_seguridad.py falló con " + [l for l in texto.splitlines() if l.strip()][-1])
        return codigo

    def limpieza():
        return [marca.quitar(), "Port-forward a las réplicas cerrados."]

    codigo = correr_protegido(carpeta, meta, cuerpo, limpieza)
    print("\nInforme:", informe(carpeta))
    return codigo


# ---------------------------------------------------------------- análisis

def canales(meta, n):
    """Por dónde salió cada creación: con 3 reenvíos, entrada web, réplica 1, 2, 3 y entrada móvil."""
    replicas = [f"réplica {p.rsplit('-', 1)[-1]} (directa)" for p in meta.get("replicas", [])]
    if n == 3:
        return ["entrada web (WAF)", *replicas, "entrada móvil (WAF)"]
    return ["entrada web", "entrada móvil", "entrada web", "entrada móvil", "entrada web"]


def criterios(pruebas):
    def ok(*nombres):
        presentes = [pruebas[n] for n in nombres if n in pruebas]
        return veredicto(presentes and all(p["ok"] for p in presentes), bool(presentes))

    def estados(*nombres):
        return " · ".join(f"{n.split('/')[-1]}: {pruebas[n].get('status', '—')}" for n in nombres if n in pruebas) or "—"

    creaciones = [f"creacion/{i}" for i in range(1, 6)]
    tutor = [f"tutor/{i}" for i in range(1, 6)]
    sexta = pruebas.get("sexta_creacion_web", {})
    renov = pruebas.get("renovacion", {})
    return [
        ("Se admiten exactamente cinco creaciones en 60 s, repartidas entre las 3 réplicas web y ambas entradas",
         ok(*creaciones), estados(*creaciones)),
        ("La sexta, por la entrada web, recibe 429 RATE_LIMIT_EXCEEDED con Retry-After, sin llegar a Game Logic",
         ok("sexta_creacion_web"), f"HTTP {sexta.get('status', '—')} · Retry-After {sexta.get('retry_after_s', '—')} s"),
        ("La entrada móvil comparte el mismo cupo (429)", ok("mismo_cupo_movil"), estados("mismo_cupo_movil")),
        ("Otra cuenta conserva su cupo independiente", ok("otro_usuario"), estados("otro_usuario")),
        ("Cada operación tiene su cupo: PGN admitido y 5 análisis antes del 429 del sexto",
         ok("pgn_cupo_independiente", *tutor, "sexto_analisis"),
         estados("pgn_cupo_independiente", "sexto_analisis")),
        ("El cupo vuelve a admitir después de la ventana", ok("renovacion"),
         f"HTTP {renov.get('status', '—')} a los {renov.get('elapsed_s', '—')} s del inicio"),
        ("La ruta interna de la cuota no es alcanzable desde fuera", ok("ruta_interna/web", "ruta_interna/movil"),
         estados("ruta_interna/web", "ruta_interna/movil")),
    ]


# ---------------------------------------------------------------- PDF

def informe(carpeta):
    carpeta = Path(carpeta).resolve()
    meta = cargar(carpeta / "metadatos.json")
    datos = cargar(carpeta / "resultados.json") or {}
    pruebas = {p["prueba"]: p for p in datos.get("pruebas", [])}
    ruta = carpeta / "informe-cuota.pdf"
    fecha = meta.get("inicio", "")[:19].replace("T", " ")
    pdf = Pdf(ruta, f"InsightfulGames · Rate Limiting en K3s · {fecha} UTC")
    encabezado(pdf, "Escenario de seguridad: Rate Limiting",
               "InsightfulGames · Prototipo 4 · cuota por usuario compartida entre réplicas y canales", [
                   fila_fecha(meta),
                   ["Contexto de kubectl", meta.get("contexto", "")],
                   ["Entradas probadas", f"{meta.get('origen', '')} (web), puerto 30444 (móvil) y un port-forward a "
                                         "cada réplica web"],
                   fila_imagenes(meta),
                   ["Réplicas web", ", ".join(meta.get("replicas", [])) or "—"],
               ], meta)
    tabla_escenario(pdf, [
        ("Fuente", "Usuario autenticado, malicioso o mal configurado."),
        ("Estímulo", "Más de cinco solicitudes a la misma operación protegida en 60 s, repartidas entre la entrada "
                     "web, cada réplica del gateway web y la entrada móvil."),
        ("Artefacto", "Comprobación de cuota de ambos gateways, Auth y su base de datos."),
        ("Entorno", "Operación normal en K3s con 3 réplicas del gateway web y 1 móvil."),
        ("Respuesta", "Las cinco primeras se admiten; la sexta recibe 429 RATE_LIMIT_EXCEEDED con Retry-After y no "
                      "llega a Game Logic ni al Tutor."),
        ("Medida", "Exactamente 5 admitidas por usuario y operación en la ventana, sin importar la réplica ni el "
                   "canal."),
    ])
    tabla_criterios(pdf, criterios(pruebas))

    pdf.bloque("Creaciones de partidas de la cuenta 1, en orden", 2.9,
               "Cada barra es una solicitud POST /games; la etiqueta dice por dónde entró. Verde: 201 admitida; "
               "ámbar: 429 por cuota; rojo: otra respuesta.")
    ax = pdf.ejes(2.9, izquierda=2.0, arriba=0.4)[0]
    estilo(ax, rejilla=None)
    secuencia = [(f"creacion/{i}", nombre) for i, nombre in
                 enumerate(canales(meta, datos.get("replicas_directas", 0)), 1)]
    secuencia += [("sexta_creacion_web", "sexta, entrada web"), ("mismo_cupo_movil", "séptima, entrada móvil"),
                  ("renovacion", "tras Retry-After, entrada móvil")]
    presentes = [(n, t) for n, t in secuencia if n in pruebas]
    if not presentes:
        sin_datos(ax)
    else:
        for fila, (nombre, texto) in enumerate(presentes):
            estado = pruebas[nombre].get("status")
            color = VERDE if estado == 201 else AMBAR if estado == 429 else ROJO
            ax.barh(fila, 1, color=color, height=0.65)
            ax.text(0.5, fila, str(estado), ha="center", va="center", color="white", size=8, weight="bold")
        ax.set_yticks(range(len(presentes)), [t for _, t in presentes], size=7.5)
        ax.invert_yaxis()
        ax.set_xticks([])
        leyenda(ax, [("201 admitida", VERDE), ("429 cuota", AMBAR), ("otra", ROJO)])

    filas = [["Prueba", "HTTP", "Resultado", "Detalle"]]
    for p in datos.get("pruebas", []):
        extra = []
        if p.get("retry_after_s") is not None:
            extra.append(f"Retry-After {p['retry_after_s']} s")
        if p.get("elapsed_s") is not None:
            extra.append(f"a los {p['elapsed_s']} s")
        filas.append([p["prueba"], str(p.get("status", "—")), "correcto" if p["ok"] else "incorrecto",
                      " · ".join(extra)])
    anchos = [0.36, 0.1, 0.16, 0.38]
    pdf.bloque("Todas las solicitudes", pdf.alto_tabla(filas, anchos))
    pdf.tabla(filas, anchos, fondos={(i + 1, 2): "#DCEFD9" if p["ok"] else "#F6D5D2"
                                     for i, p in enumerate(datos.get("pruebas", []))})

    notas(pdf, [
        "Antes, cada réplica contaba en memoria: 3 réplicas web habrían admitido el triple. Ahora ambos gateways "
        "consultan a Auth, que guarda una fila por usuario y operación en MySQL.",
        "Los port-forward llegan directo a cada Pod del gateway (con el token Bearer): así se fuerza que cada "
        "creación caiga en una réplica distinta.",
        "Si Auth no puede comprobar la cuota, el gateway responde 503 (falla cerrado).",
    ], meta, carpeta)
    pdf.cerrar()
    return ruta


if __name__ == "__main__":
    raise SystemExit(principal(__doc__, ensayo, informe, modulos=("matplotlib", "httpx", "chess"),
                               paquetes=PAQUETES))
