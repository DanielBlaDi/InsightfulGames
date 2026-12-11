"""Interoperabilidad con PGN (P4): exportar una partida e interpretar un PGN para importarlo.

PGN (Portable Game Notation) es el formato estándar de partidas de ajedrez que usan Lichess, Chess.com,
ChessBase, etc. Este módulo es el adaptador del gateway web:

- export_pgn(game): GameState de Game Logic -> texto PGN (Seven Tag Roster + SetUp/FEN + Termination).
- parse_import(text): texto PGN -> {initialFen, moves (UCI), result, tags}. Rechaza (PgnError -> 400)
  lo que no se puede importar con fidelidad. Game Logic vuelve a validar cada jugada al guardar.
"""

import io
import os
import re
from typing import Any

import chess
import chess.pgn

PGN_MAX_BYTES = int(os.getenv("PGN_MAX_BYTES", "65536"))
MAX_PLIES = 600

SITE = "Insightful Games"

# Resultado del contrato <-> resultado PGN
RESULT_TO_PGN = {"white": "1-0", "black": "0-1", "draw": "1/2-1/2"}
PGN_TO_RESULT = {v: k for k, v in RESULT_TO_PGN.items()}

# endReason del contrato -> Termination de PGN (valores habituales de la especificación)
TERMINATION = {
    "checkmate": "normal",
    "stalemate": "normal",
    "surrender": "normal",
    "draw": "normal",
    "timeout": "time forfeit",
    "abandonment": "abandoned",
    "expired": "abandoned",
    "account_deleted": "abandoned",
}

MODE_EVENT = {
    "local": "Partida local",
    "vs_bot": "Partida contra Botcito",
    "multiplayer": "Partida multijugador",
    "imported": "Partida importada",
}

# Tags que se conservan al importar (el resto se descarta). Result y FEN los fija el gateway.
KEPT_TAGS = (
    "Event", "Site", "Date", "Round", "White", "Black", "WhiteElo", "BlackElo",
    "ECO", "Opening", "TimeControl", "Termination", "Annotator",
)
TAG_MAX_LEN = 100
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
_STANDARD_VARIANTS = {"standard", "chess", "from position", ""}


class PgnError(ValueError):
    """El PGN no se puede importar; el mensaje va al usuario (400 VALIDATION_ERROR)."""


# ------------------------------------------------------------------------------------- exportar


def export_pgn(game: dict[str, Any]) -> str:
    """Texto PGN de un GameState. Reproduce las jugadas con python-chess: si alguna no es legal en la
    posición, la partida guardada es incoherente y se lanza ValueError."""
    initial_fen = game.get("initialFen") or chess.STARTING_FEN
    board = chess.Board(initial_fen)
    pgn_game = chess.pgn.Game()
    if initial_fen != chess.STARTING_FEN:
        pgn_game.setup(board)  # escribe SetUp "1" y FEN

    node: chess.pgn.GameNode = pgn_game
    moves = sorted(game.get("moves") or [], key=lambda m: m.get("ply", 0))
    for entry in moves:
        move = chess.Move.from_uci(str(entry.get("uci", "")))
        if move not in board.legal_moves:
            raise ValueError(f"Jugada ilegal guardada en la partida: {entry.get('uci')}")
        node = node.add_variation(move)
        board.push(move)

    headers = pgn_game.headers
    status = game.get("status")
    headers["Event"] = MODE_EVENT.get(game.get("mode"), "Partida")
    headers["Site"] = SITE
    headers["Date"] = _pgn_date(game.get("createdAt"))
    headers["Round"] = "-"
    white, black = _player_names(game)
    headers["White"], headers["Black"] = white, black
    headers["Result"] = RESULT_TO_PGN.get(game.get("result"), "*") if status == "finished" else "*"
    if status == "finished":
        termination = TERMINATION.get(game.get("endReason"))
        if termination:
            headers["Termination"] = termination
    else:
        headers["Termination"] = "unterminated"

    # Partida importada: se conservan los datos originales (jugadores, evento, fecha, Elo, apertura...)
    original = game.get("pgnTags")
    if isinstance(original, dict):
        for tag in KEPT_TAGS:
            value = original.get(tag)
            if isinstance(value, str) and value:
                headers[tag] = _clean_tag(value)

    exporter = chess.pgn.StringExporter(headers=True, variations=False, comments=False)
    return pgn_game.accept(exporter) + "\n"


def _pgn_date(created_at: Any) -> str:
    """'2026-12-08T10:00:00Z' -> '2026.12.08' ('????.??.??' si no hay fecha)."""
    if isinstance(created_at, str) and re.match(r"^\d{4}-\d{2}-\d{2}", created_at):
        return created_at[:10].replace("-", ".")
    return "????.??.??"


def _player_names(game: dict[str, Any]) -> tuple[str, str]:
    """Nombres para White/Black. Los usuarios no se identifican (la partida puede ser compartida):
    "?" es el valor de la especificación para un jugador desconocido. Botcito sí se nombra."""
    names = {"white": "?", "black": "?"}
    if game.get("mode") == "vs_bot":
        human = {
            p.get("color") for p in game.get("participants") or [] if isinstance(p, dict)
        }
        level = game.get("botLevel")
        bot = f"Botcito (nivel {level})" if level else "Botcito"
        for color in ("white", "black"):
            if color not in human:
                names[color] = bot
    return names["white"], names["black"]


def _clean_tag(value: str) -> str:
    return _CONTROL_CHARS.sub(" ", value).strip()[:TAG_MAX_LEN]


# ------------------------------------------------------------------------------------- importar


def parse_import(text: Any) -> dict[str, Any]:
    """Valida un PGN y devuelve lo que necesita Game Logic para guardarlo.

    Se rechaza: texto vacío o demasiado grande, sin partida, con errores de lectura o jugadas ilegales,
    más de una partida, variantes distintas del ajedrez estándar (incluido Chess960), resultado "*"
    (partida sin terminar), sin jugadas o con más de MAX_PLIES medias jugadas, y un resultado que
    contradice un jaque mate o un ahogado en la posición final.
    """
    if not isinstance(text, str) or not text.strip():
        raise PgnError("Falta el texto PGN")
    if len(text.encode("utf-8")) > PGN_MAX_BYTES:
        raise PgnError(f"El PGN supera el máximo de {PGN_MAX_BYTES // 1024} KB")

    stream = io.StringIO(text)
    try:
        game = chess.pgn.read_game(stream)
        extra = chess.pgn.read_game(stream) if game is not None else None
    except (ValueError, KeyError) as exc:
        raise PgnError(f"PGN inválido: {exc}") from exc

    if game is None:
        raise PgnError("No se encontró ninguna partida en el texto")
    if extra is not None:
        raise PgnError("El texto tiene más de una partida o texto sobrante; importa una sola partida")

    variant = game.headers.get("Variant", "").strip().lower()
    if variant not in _STANDARD_VARIANTS:
        raise PgnError(f"Solo se admite ajedrez estándar (variante recibida: {_clean_tag(game.headers['Variant'])})")
    if "FEN" in game.headers:
        try:
            chess.Board(game.headers["FEN"])
        except ValueError as exc:
            raise PgnError("La posición inicial (FEN) no es válida") from exc
    if game.errors:
        raise PgnError(f"PGN inválido: {_first_error(game.errors)}")

    try:
        board = game.board()
    except ValueError as exc:
        raise PgnError("La posición inicial (FEN) no es válida") from exc
    if board.chess960 or board.uci_variant != "chess":
        raise PgnError("Solo se admite ajedrez estándar (no Chess960)")
    if not board.is_valid():
        raise PgnError("La posición inicial (FEN) no es válida")
    initial_fen = board.fen()

    moves: list[str] = []
    for move in game.mainline_moves():
        if move not in board.legal_moves:  # read_game ya lo comprueba; doble seguro
            raise PgnError(f"Jugada ilegal: {move.uci()}")
        moves.append(move.uci())
        board.push(move)
        if len(moves) > MAX_PLIES:
            raise PgnError(f"La partida tiene más de {MAX_PLIES} medias jugadas")
    if not moves:
        raise PgnError("No se encontró ninguna jugada en el texto")

    pgn_result = game.headers.get("Result", "*").strip()
    if pgn_result not in PGN_TO_RESULT:
        raise PgnError("La partida no está terminada (Result debe ser 1-0, 0-1 o 1/2-1/2)")
    result = PGN_TO_RESULT[pgn_result]
    _check_movetext(text, len(moves), pgn_result)

    if board.is_checkmate():
        winner = "black" if board.turn == chess.WHITE else "white"
        if result != winner:
            raise PgnError("El resultado no coincide con el jaque mate de la posición final")
    elif board.is_stalemate() and result != "draw":
        raise PgnError("El resultado no coincide con el ahogado de la posición final")

    tags = {
        tag: _clean_tag(game.headers[tag])
        for tag in KEPT_TAGS
        if tag in game.headers and _clean_tag(game.headers[tag]) not in ("", "?", "????.??.??")
    }
    return {"initialFen": initial_fen, "moves": moves, "result": result, "tags": tags}


_HEADER_LINE = re.compile(r"^\s*\[.*\]\s*$", re.MULTILINE)
_ESCAPE_LINE = re.compile(r"^%[^\n]*$", re.MULTILINE)
_COMMENT = re.compile(r"\{[^}]*\}|;[^\n]*")  # {...} y ; hasta fin de línea
_NOISE = re.compile(
    r"\$\d+"                            # NAG ($1, $14...)
    r"|\d+\.(?:\.\.)?"                     # números de jugada (1. / 1...)
    r"|(?<!\S)(?:1-0|0-1|1/2-1/2|\*)(?!\S)"  # resultado
    r"|[!?]+"                              # anotaciones (!, ?, !?, ...)
)
_RESULT = re.compile(r"(?<!\S)(1-0|0-1|1/2-1/2|\*)(?!\S)")
_VARIATION = re.compile(r"\([^()]*\)")
_SAN = re.compile(r"^(?:[NBRQK]?[a-h]?[1-8]?x?[a-h][1-8](?:=?[NBRQ])?|O-O(?:-O)?|0-0(?:-0)?)[+#]?$")


def _check_movetext(text: str, mainline_plies: int, header_result: str) -> None:
    """python-chess salta en silencio los tokens que no reconoce (p. ej. "Zz9"), lo que cortaría la
    partida sin avisar. Se cuentan las jugadas del texto (sin cabeceras, comentarios, variantes, NAG,
    números ni resultado) y deben coincidir con las de la línea principal. Si el texto termina con un
    resultado, debe ser el mismo de la cabecera Result."""
    body = _ESCAPE_LINE.sub(" ", _HEADER_LINE.sub(" ", text))
    body = _COMMENT.sub(" ", body)  # comentarios antes que variantes: pueden tener paréntesis
    previous = None
    while previous != body:  # variantes anidadas, de dentro hacia fuera
        previous, body = body, _VARIATION.sub(" ", body)
    results = _RESULT.findall(body)
    if results and results[-1] != header_result:
        raise PgnError("El resultado al final de las jugadas no coincide con la cabecera Result")
    tokens = _NOISE.sub(" ", body).split()
    for token in tokens:
        if not _SAN.match(token):
            raise PgnError(f"Texto no reconocido en las jugadas: {_clean_tag(token)[:20]}")
    if len(tokens) != mainline_plies:
        raise PgnError("El PGN tiene jugadas que no se pudieron interpretar")


def _first_error(errors: list[Exception]) -> str:
    message = str(errors[0]) or type(errors[0]).__name__
    return message[:200]
