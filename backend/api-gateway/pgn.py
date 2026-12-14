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
SEVEN_TAG_ROSTER = ("Event", "Site", "Date", "Round", "White", "Black", "Result")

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
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f]")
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
        pgn_game.headers["FEN"] = board.fen(en_passant="fen")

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

    names = (*SEVEN_TAG_ROSTER, *sorted(set(headers) - set(SEVEN_TAG_ROSTER)))
    head = "\n".join(f'[{key} "{_escape_tag(headers[key])}"]' for key in names)
    exporter = chess.pgn.StringExporter(headers=False, variations=False, comments=False, columns=79)
    return head + "\n\n" + pgn_game.accept(exporter) + "\n"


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


def _escape_tag(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


class _GameBuilder(chess.pgn.GameBuilder):
    def begin_game(self) -> None:
        super().begin_game()
        self.seen_headers = set()

    def visit_header(self, tagname: str, tagvalue: str) -> None:
        if tagname in self.seen_headers:
            self.game.errors.append(ValueError("Cabecera duplicada"))
        self.seen_headers.add(tagname)
        super().visit_header(tagname, tagvalue)

    def visit_result(self, result: str) -> None:
        if "Result" not in self.seen_headers:
            super().visit_result(result)

    def handle_error(self, error: Exception) -> None:
        # El parser por defecto registra el contenido del PGN, incluidas cabeceras de usuarios.
        self.game.errors.append(error)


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
    try:
        size = len(text.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise PgnError("El PGN debe ser texto Unicode válido") from exc
    if size > PGN_MAX_BYTES:
        raise PgnError(f"El PGN supera el máximo de {PGN_MAX_BYTES // 1024} KB")

    text = text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    stream = io.StringIO(text)
    try:
        game = chess.pgn.read_game(stream, Visitor=_GameBuilder)
        extra = chess.pgn.read_game(stream, Visitor=_GameBuilder) if game is not None else None
    except (ValueError, KeyError) as exc:
        raise PgnError("PGN inválido") from exc

    if game is None:
        raise PgnError("No se encontró ninguna partida en el texto")
    if extra is not None:
        raise PgnError("El texto tiene más de una partida o texto sobrante; importa una sola partida")

    variant = game.headers.get("Variant", "").strip().lower()
    if variant not in _STANDARD_VARIANTS:
        raise PgnError("Solo se admite ajedrez estándar")
    setup = game.headers.get("SetUp")
    if setup not in (None, "0", "1") or (setup == "1") != ("FEN" in game.headers):
        raise PgnError('La posición FEN alternativa requiere SetUp "1"')
    if "FEN" in game.headers:
        try:
            chess.Board(game.headers["FEN"])
        except ValueError as exc:
            raise PgnError("La posición inicial (FEN) no es válida") from exc
    if game.errors:
        raise PgnError("PGN inválido: revise las jugadas y la posición inicial")

    try:
        board = game.board()
    except ValueError as exc:
        raise PgnError("La posición inicial (FEN) no es válida") from exc
    if board.chess960 or board.uci_variant != "chess":
        raise PgnError("Solo se admite ajedrez estándar (no Chess960)")
    if not board.is_valid():
        raise PgnError("La posición inicial (FEN) no es válida")
    initial_fen = board.fen(en_passant="fen")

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

    tags = {}
    for tag in KEPT_TAGS:
        value = _clean_tag(re.sub(r'\\(["\\])', r'\1', game.headers.get(tag, "")))
        if value not in ("", "?", "????.??.??"):
            tags[tag] = value
    return {"initialFen": initial_fen, "moves": moves, "result": result, "tags": tags}


_HEADER_LINE = re.compile(r"^\s*\[.*\]\s*$", re.MULTILINE)
_TOKEN = re.compile(r"^%[^\n]*|\{[^}]*\}|;[^\n]*|[()]|\$\d+|\d+\.(?:\.\.)?|[!?]+|[^\s{}();$!?]+",
                    re.MULTILINE)
_RESULTS = frozenset({*PGN_TO_RESULT, "*"})
_SAN = re.compile(r"^(?:[NBRQK]?[a-h]?[1-8]?x?[a-h][1-8](?:=?[NBRQ])?|O-O(?:-O)?|0-0(?:-0)?)[+#]?$")


def _check_movetext(text: str, mainline_plies: int, header_result: str) -> None:
    """python-chess salta en silencio los tokens que no reconoce (p. ej. "Zz9"), lo que cortaría la
    partida sin avisar. Se cuentan las jugadas del texto (sin cabeceras, comentarios, variantes, NAG,
    números ni resultado) y deben coincidir con las de la línea principal. Si el texto termina con un
    resultado, debe ser el mismo de la cabecera Result."""
    body = _HEADER_LINE.sub(" ", text)
    depth = end = plies = 0
    result = None
    for part in _TOKEN.finditer(body):
        if body[end:part.start()].strip():
            raise PgnError("Texto no reconocido en las jugadas")
        end = part.end()
        token = part[0]
        if token.startswith(("{", ";", "%")):
            continue
        if result is not None:
            raise PgnError("Hay texto después del marcador final del PGN")
        if token == "(":
            depth += 1
        elif token == ")":
            depth -= 1
            if depth < 0:
                raise PgnError("Variación PGN inválida")
        elif not depth:
            if token in _RESULTS:
                result = token
            elif token.startswith(("$", "!", "?")) or re.fullmatch(r"\d+\.{1,3}", token):
                continue
            elif _SAN.fullmatch(token):
                plies += 1
            else:
                raise PgnError("Texto no reconocido en las jugadas")
    if depth or body[end:].strip():
        raise PgnError("PGN inválido: comentario o variación incompletos")
    if result is None:
        raise PgnError("Falta el marcador de resultado al final del PGN")
    if result != header_result:
        raise PgnError("El resultado al final de las jugadas no coincide con la cabecera Result")
    if plies != mainline_plies:
        raise PgnError("El PGN tiene jugadas que no se pudieron interpretar")
