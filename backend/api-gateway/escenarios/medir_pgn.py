"""Escenario de interoperabilidad I1 (importar y exportar PGN) contra el stack en Docker Compose.

    python medir_pgn.py

Necesita el stack levantado, httpx y python-chess (chess==1.11.2). Entra por el WAF de la entrada web
(https://127.0.0.1:FRONTEND_HTTPS_PORT/api), validando el certificado con TLS_CA_FILE (por defecto
certs/ca-desarrollo.crt). Así cada PGN pasa por ModSecurity CRS, el reverse proxy, el gateway y Game Logic.

  1. Importa los PGN válidos de pgn/validos/: deben dar 201 y la posición final debe coincidir con la que
     calcula python-chess.
  2. Envía PGN corruptos: deben dar 400 y el número de partidas del usuario no debe cambiar.
  3. Ida y vuelta: exporta cada partida importada y compara la posición final con la del PGN original.
  4. Estadísticas: GET /stats/me antes y después debe ser igual (las importadas no publican game.finished).
  5. Pide el análisis del Tutor de una partida importada y espera el resultado.
  6. Cuenta las respuestas 403 (bloqueos del WAF) para detectar falsos positivos con PGN válidos.

Resultados en docs/evidencias/resultados-pgn.json.
"""

import io
import json
import os
import ssl
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import chess
import chess.pgn
import httpx

HOST = os.getenv("PROXY_HOST", "127.0.0.1")
WEB_PORT = int(os.getenv("FRONTEND_HTTPS_PORT", "8443"))
HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
CA_FILE = os.getenv("TLS_CA_FILE") or str(ROOT / "certs" / "ca-desarrollo.crt")
OUT_FILE = Path(os.getenv("PGN_RESULTS_FILE") or ROOT / "docs" / "evidencias" / "resultados-pgn.json")
ANALYSIS_WAIT_S = float(os.getenv("PGN_ANALYSIS_WAIT_S", "180"))
PASSWORD = "Clave-Segura-123"

if not Path(CA_FILE).is_file():
    raise SystemExit(f"No existe {CA_FILE}: ejecuta iniciar.cmd / bash iniciar.sh, o define TLS_CA_FILE.")
SSL_CTX = ssl.create_default_context(cafile=CA_FILE)

SCHOLAR = '[Result "1-0"]\n\n1. e4 e5 2. Qh5 Nc6 3. Bc4 Nf6 4. Qxf7# 1-0\n'
CORRUPT = {
    "jugada_ilegal": '[Result "1-0"]\n\n1. e4 e5 2. Ke3 Nc6 1-0',
    "token_desconocido": '[Result "1-0"]\n\n1. e4 e5 2. Zz9 Nc6 1-0',
    "sin_terminar": '[Result "*"]\n\n1. e4 e5 2. Nf3 *',
    "texto_basura": "esto no es una partida de ajedrez, solo texto",
    "dos_partidas": SCHOLAR + "\n" + SCHOLAR,
    "demasiado_grande": '[Event "x"]\n' * 6000 + SCHOLAR,
    "variante_atomic": '[Variant "Atomic"]\n[Result "1-0"]\n\n1. e4 e5 1-0',
    "chess960": '[Variant "Chess960"]\n[Result "1-0"]\n\n1. e4 e5 1-0',
    "resultado_contra_mate": SCHOLAR.replace('"1-0"', '"0-1"').replace("# 1-0", "# 0-1"),
    "fen_invalido": '[SetUp "1"]\n[FEN "no es un fen"]\n[Result "1-0"]\n\n1. e4 1-0',
}


def board_key(fen: str) -> str:
    """Piezas, turno y enroques. La casilla al paso y los contadores se omiten: python-chess y chesslib
    escriben la casilla al paso con criterios distintos."""
    return " ".join(fen.split()[:3])


def final_fen(pgn_text: str) -> str:
    game = chess.pgn.read_game(io.StringIO(pgn_text))
    return game.end().board().fen()


def make_client() -> httpx.Client:
    client = httpx.Client(base_url=f"https://{HOST}:{WEB_PORT}/api", timeout=30, verify=SSL_CTX)
    username = "pgn" + uuid.uuid4().hex[:10]
    client.post("/auth/register", json={"username": username, "password": PASSWORD}).raise_for_status()
    client.post("/auth/login", json={"username": username, "password": PASSWORD}).raise_for_status()
    return client


def count_games(client: httpx.Client) -> int:
    total, cursor = 0, None
    while True:
        params = {"limit": 20, **({"cursor": cursor} if cursor else {})}
        page = client.get("/games", params=params).json()
        total += len(page["items"])
        cursor = page.get("nextCursor")
        if not cursor:
            return total


def timed(fn):
    t = time.perf_counter()
    r = fn()
    return r, round((time.perf_counter() - t) * 1000, 1)


def main() -> None:
    client = make_client()
    stats_before = client.get("/stats/me").json()
    waf_blocks = 0

    # 1. válidos
    valid = []
    for path in sorted((HERE / "pgn" / "validos").glob("*.pgn")):
        text = path.read_text(encoding="utf-8")
        r, ms = timed(lambda: client.post("/games/import", json={"pgn": text, "visibility": "private"}))
        waf_blocks += r.status_code == 403
        entry = {"archivo": path.name, "estado": r.status_code, "ms": ms}
        if r.status_code == 201:
            state = r.json()
            entry.update(gameId=state["gameId"], jugadas=len(state["moves"]), resultado=state["result"],
                         endReason=state["endReason"],
                         fen_coincide=board_key(state["fen"]) == board_key(final_fen(text)))
        else:
            entry["error"] = r.text[:300]
        valid.append(entry)
        print(f"  válido {path.name}: {entry['estado']} {entry.get('endReason', '')} fen_ok={entry.get('fen_coincide')}")

    # 2. corruptos
    games_before_corrupt = count_games(client)
    corrupt = []
    for name, text in CORRUPT.items():
        r, ms = timed(lambda: client.post("/games/import", json={"pgn": text}))
        waf_blocks += r.status_code == 403
        try:
            error = r.json().get("error", {})
        except ValueError:
            error = {"code": None, "message": r.text[:120]}
        corrupt.append({"caso": name, "estado": r.status_code, "codigo": error.get("code"),
                        "mensaje": error.get("message"), "ms": ms})
        print(f"  corrupto {name}: {r.status_code} {error.get('message')}")
    games_after_corrupt = count_games(client)

    # 3. ida y vuelta
    round_trip = []
    for entry in valid:
        if "gameId" not in entry:
            continue
        r = client.get(f"/games/{entry['gameId']}/pgn")
        original = (HERE / "pgn" / "validos" / entry["archivo"]).read_text(encoding="utf-8")
        ok = r.status_code == 200 and board_key(final_fen(r.text)) == board_key(final_fen(original))
        exported = chess.pgn.read_game(io.StringIO(r.text)) if r.status_code == 200 else None
        round_trip.append({
            "archivo": entry["archivo"], "estado": r.status_code, "fen_final_igual": ok,
            "content_type": r.headers.get("content-type"),
            "White": exported.headers.get("White") if exported else None,
            "Result": exported.headers.get("Result") if exported else None,
        })

    # 4. estadísticas
    stats_after = client.get("/stats/me").json()

    # 5. análisis del Tutor de una importada
    analysis = {"pedido": False}
    target = next((e for e in valid if "gameId" in e), None)
    if target:
        r = client.post("/tutor/analyses", json={"gameId": target["gameId"], "language": "es", "detailLevel": "standard"})
        analysis = {"pedido": r.status_code in (200, 201, 202), "estado_pedido": r.status_code}
        analysis_id = r.json().get("analysisId") if analysis["pedido"] else None
        started = time.perf_counter()
        while analysis_id and time.perf_counter() - started < ANALYSIS_WAIT_S:
            status = client.get(f"/tutor/analyses/{analysis_id}").json().get("status")
            if status in ("completed", "failed"):
                break
            time.sleep(3)
        else:
            status = None if not analysis_id else "sin terminar"
        analysis.update(archivo=target["archivo"], estado_final=status,
                        segundos=round(time.perf_counter() - started, 1))
        print(f"  análisis: {analysis}")
    client.close()

    result = {
        "fecha": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "entrada": f"https://{HOST}:{WEB_PORT}/api (WAF -> reverse proxy -> gateway web -> Game Logic)",
        "validos": {
            "total": len(valid),
            "importados_201": sum(e["estado"] == 201 for e in valid),
            "fen_final_coincide": sum(bool(e.get("fen_coincide")) for e in valid),
            "detalle": valid,
        },
        "corruptos": {
            "total": len(corrupt),
            "rechazados_400": sum(e["estado"] == 400 for e in corrupt),
            "partidas_antes": games_before_corrupt,
            "partidas_despues": games_after_corrupt,
            "detalle": corrupt,
        },
        "ida_y_vuelta": {
            "total": len(round_trip),
            "fen_final_igual": sum(e["fen_final_igual"] for e in round_trip),
            "detalle": round_trip,
        },
        "estadisticas_sin_cambios": stats_before == stats_after,
        "estadisticas": {"antes": stats_before, "despues": stats_after},
        "analisis_tutor": analysis,
        "bloqueos_waf_403": waf_blocks,
    }
    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    OUT_FILE.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"\nválidos {result['validos']['importados_201']}/{len(valid)}, "
          f"corruptos rechazados {result['corruptos']['rechazados_400']}/{len(corrupt)}, "
          f"ida y vuelta {result['ida_y_vuelta']['fen_final_igual']}/{len(round_trip)}, "
          f"estadísticas sin cambios: {result['estadisticas_sin_cambios']}, bloqueos WAF: {waf_blocks}")
    print(f"Resultados en {OUT_FILE}")


if __name__ == "__main__":
    main()
