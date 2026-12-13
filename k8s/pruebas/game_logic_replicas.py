"""Game Logic con varias réplicas sobre el mismo MongoDB.

Se ejecuta DENTRO de un Pod del gateway web, el origen que la NetworkPolicy de Game Logic admite. Solo usa la biblioteca
estándar, porque la imagen del gateway no trae más:

    kubectl -n insightfulgames exec -i deploy/api-gateway-component -- python - <IP-pod-1> <IP-pod-2> <IP-pod-3> \
        < k8s/pruebas/game_logic_replicas.py

Habla con cada réplica por la IP de su Pod para saber cuál atiende cada petición, y al final también por el Service.
Crea una partida local de prueba y no toca ninguna otra. Comprueba:
  1. La misma petición de creación enviada a la vez a las 3 réplicas crea UNA partida (índice único en MongoDB).
  2. Una jugada aplicada en una réplica se ve igual desde las otras (misma versión, posición y jugadas).
  3. La misma jugada con la misma versión esperada enviada a la vez a las 3 réplicas la aplica UNA; las otras reciben
     409 (control de versión en MongoDB). Se repite en 10 rondas.
  4. El estado final es idéntico desde las 3 réplicas y por el Service.
"""
import json
import sys
import threading
import urllib.error
import urllib.request
import uuid

PUERTO = 8082
SERVICE = f"http://game-logic-component:{PUERTO}"
JUGADAS_SECUENCIA = ["e2e4", "e7e5", "g1f3"]
JUGADAS_CONCURRENTES = ["b8c6", "f1b5", "a7a6", "b5a4", "g8f6", "e1g1", "f8e7", "f1e1", "b7b5", "a4b3"]

fallos = []


def llamar(base, metodo, ruta, cuerpo=None):
    datos = json.dumps(cuerpo).encode() if cuerpo is not None else None
    req = urllib.request.Request(base + ruta, data=datos, method=metodo, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        cuerpo = e.read()
        try:
            return e.code, json.loads(cuerpo or b"{}")
        except ValueError:
            return e.code, {}
    except Exception as e:  # sin conexión, tiempo agotado
        return 0, {"error": f"{type(e).__name__}: {e}"}


def a_la_vez(peticiones):
    """Lanza todas las peticiones a la vez; devuelve los resultados en el mismo orden."""
    res = [None] * len(peticiones)
    barrera = threading.Barrier(len(peticiones))

    def una(i, args):
        barrera.wait()
        res[i] = llamar(*args)

    hilos = [threading.Thread(target=una, args=(i, p)) for i, p in enumerate(peticiones)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()
    return res


def resumen(estado):
    return estado.get("version"), estado.get("fen"), len(estado.get("moves") or []), estado.get("status")


def comprobar(nombre, ok, detalle=""):
    print(("OK    " if ok else "FALLO ") + nombre + (f"  [{detalle}]" if detalle else ""))
    if not ok:
        fallos.append(nombre)


def lecturas_iguales(bases, game_id, etiqueta):
    vistos = {b: resumen(llamar(b, "GET", f"/internal/logic/games/{game_id}")[1]) for b in bases}
    distintos = set(vistos.values())
    comprobar(f"{etiqueta}: las {len(bases)} réplicas devuelven el mismo estado", len(distintos) == 1,
              "; ".join(f"{b.split('//')[1].split(':')[0]} v{v[0]} jugadas={v[2]}" for b, v in vistos.items()))
    return next(iter(distintos))


def main():
    ips = sys.argv[1:]
    if len(ips) < 2:
        sys.exit("Uso: python - <IP-pod-1> <IP-pod-2> [<IP-pod-3>]")
    bases = [f"http://{ip}:{PUERTO}" for ip in ips]
    print(f"Réplicas: {', '.join(ips)}")

    # 1. Creación simultánea con la misma clave
    clave = f"prueba-replicas-{uuid.uuid4()}"
    pedido = {"mode": "LOCAL", "timeControl": {"minutes": 30}, "visibility": "PRIVATE", "botLevel": None,
              "matchId": None, "creationKey": clave, "requestFingerprint": clave,
              "participants": [{"userId": "prueba-replicas", "color": "WHITE"},
                               {"userId": "prueba-replicas", "color": "BLACK"}]}
    res = a_la_vez([(b, "POST", "/internal/logic/games", pedido) for b in bases])
    ids = {r[1].get("gameId") for r in res}
    comprobar("Creación simultánea en todas las réplicas: una sola partida", len(ids) == 1 and None not in ids,
              ", ".join(str(r[0]) for r in res))
    game_id = next(iter(ids))
    print(f"gameId={game_id}")
    lecturas_iguales(bases, game_id, "Tras crear")

    # 2. Jugadas en réplicas distintas
    version = 0
    for i, uci in enumerate(JUGADAS_SECUENCIA):
        b = bases[(i + 1) % len(bases)]
        st, cuerpo = llamar(b, "POST", f"/internal/logic/games/{game_id}/moves", {"uci": uci, "expectedVersion": version})
        comprobar(f"Jugada {uci} en {b.split('//')[1]}", st == 200, f"HTTP {st}")
        version = cuerpo.get("version", version)
        lecturas_iguales(bases, game_id, f"Tras {uci}")

    # 3. La misma jugada a la vez en todas las réplicas
    for uci in JUGADAS_CONCURRENTES:
        res = a_la_vez([(b, "POST", f"/internal/logic/games/{game_id}/moves", {"uci": uci, "expectedVersion": version})
                        for b in bases])
        codigos = [r[0] for r in res]
        comprobar(f"Jugada {uci} enviada a la vez a {len(bases)} réplicas: la aplica una y las demás reciben 409",
                  codigos.count(200) == 1 and codigos.count(409) == len(bases) - 1, str(codigos))
        version = next((r[1].get("version") for r in res if r[0] == 200), version)

    # 4. Estado final
    v, fen, n, estado = lecturas_iguales(bases, game_id, "Estado final")
    esperado = len(JUGADAS_SECUENCIA) + len(JUGADAS_CONCURRENTES)
    comprobar(f"Estado final: {esperado} jugadas y versión {esperado}, sin duplicadas ni perdidas",
              n == esperado and v == esperado, f"versión {v}, jugadas {n}, {estado}")
    por_service = {resumen(llamar(SERVICE, "GET", f"/internal/logic/games/{game_id}")[1]) for _ in range(30)}
    comprobar("30 lecturas por el Service devuelven el mismo estado", por_service == {(v, fen, n, estado)},
              f"{len(por_service)} estado(s) distinto(s)")

    print(f"\nRESULTADO: {'APROBADA' if not fallos else 'FALLA'} ({len(fallos)} comprobaciones fallidas)")
    return 1 if fallos else 0


if __name__ == "__main__":
    sys.exit(main())
