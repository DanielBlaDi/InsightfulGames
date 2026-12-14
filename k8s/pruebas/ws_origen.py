"""Comprueba que el gateway web aplica WS_ALLOWED_ORIGINS (ConfigMap insightfulgames-acceso, comun/acceso-configmap.yaml) dentro del clúster.

Requiere un port-forward al gateway y la librería websockets (pip install websockets):

    kubectl -n insightfulgames port-forward svc/api-gateway-component 18080:8080
    python k8s/pruebas/ws_origen.py --url ws://127.0.0.1:18080 --permitido https://localhost:8443

El gateway acepta la conexión y la cierra enseguida (backend/api-gateway/main.py, _proxy_websocket):
  - 4403 si el Origin no está en WS_ALLOWED_ORIGINS;
  - 4401 si el Origin es válido pero no hay sesión (esta prueba no envía cookie).
Así se distingue un origen permitido de uno rechazado sin necesitar Auth ni una partida real. No crea nada.
"""

import argparse
import asyncio
import sys
import uuid

import websockets


async def close_code(url, origin):
    try:
        async with websockets.connect(url, origin=origin, open_timeout=10) as ws:
            try:
                await asyncio.wait_for(ws.recv(), timeout=10)
            except websockets.ConnectionClosed:
                pass
            return ws.close_code
    except websockets.ConnectionClosed as e:
        return e.rcvd.code if e.rcvd else None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default="ws://127.0.0.1:18080")
    ap.add_argument("--permitido", default="https://localhost:8443")
    ap.add_argument("--ajeno", default="https://ajeno.invalid")
    a = ap.parse_args()
    target = f"{a.url}/ws/games/{uuid.uuid4()}"
    casos = [(a.permitido, 4401, "origen permitido, sin sesión"), (a.ajeno, 4403, "origen ajeno")]
    ok = True
    for origin, esperado, desc in casos:
        code = asyncio.run(close_code(target, origin))
        res = "OK  " if code == esperado else "FAIL"
        ok = ok and code == esperado
        print(f"{res} Origin {origin} ({desc}): cierre {code}, esperado {esperado}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
