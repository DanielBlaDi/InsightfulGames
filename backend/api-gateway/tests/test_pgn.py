"""Interoperabilidad PGN (P4): exportar GET /games/{id}/pgn e importar POST /games/import."""

import io
import json
from pathlib import Path
import os
import time

os.environ.update(JWT_SECRET="x" * 40, WS_ALLOWED_ORIGINS="http://localhost")

import chess
import chess.pgn
import httpx
import jwt
import pytest
from fastapi.testclient import TestClient

import pgn
from main import app

UID = "11111111-1111-4111-8111-111111111111"
OTHER = "99999999-9999-4999-8999-999999999999"
GID = "22222222-2222-4222-8222-222222222222"
TOKEN = jwt.encode({"sub": UID, "exp": int(time.time()) + 3600}, "x" * 40, algorithm="HS256")

SCHOLAR = '[Event "Club"]\n[White "Ana"]\n[Black "Beto"]\n[Result "1-0"]\n\n1. e4 e5 2. Qh5 Nc6 3. Bc4 Nf6 4. Qxf7# 1-0\n'
SCHOLAR_UCI = ["e2e4", "e7e5", "d1h5", "b8c6", "f1c4", "g8f6", "h5f7"]


def moves_of(ucis, start=chess.STARTING_FEN):
    board = chess.Board(start)
    out = []
    for i, uci in enumerate(ucis, 1):
        move = chess.Move.from_uci(uci)
        san = board.san(move)
        color = "white" if board.turn == chess.WHITE else "black"
        board.push(move)
        out.append({"ply": i, "san": san, "uci": uci, "fenAfter": board.fen(), "color": color,
                    "timestamp": "2026-12-08T10:00:00Z"})
    return out, board.fen()


def game_state(**over):
    moves, fen = moves_of(SCHOLAR_UCI)
    state = {
        "gameId": GID, "mode": "local", "visibility": "private",
        "participants": [{"userId": UID, "color": "white"}, {"userId": UID, "color": "black"}],
        "botLevel": None, "status": "finished", "turn": "black", "fen": fen,
        "initialFen": chess.STARTING_FEN, "moves": moves, "version": 7, "result": "white",
        "endReason": "checkmate", "createdAt": "2026-12-08T10:00:00Z", "finishedAt": "2026-12-08T10:05:00Z",
    }
    state.update(over)
    return state


class Logic:
    def __init__(self):
        self.calls: list[httpx.Request] = []
        self.game = game_state()
        self.import_status = 201

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.calls.append(req)
        if req.method == "GET" and req.url.path == f"/internal/logic/games/{GID}":
            if self.game is None:
                return httpx.Response(404, json={"error": {"code": "GAME_NOT_FOUND", "message": "no"}})
            return httpx.Response(200, json=self.game)
        if req.method == "POST" and req.url.path == "/internal/logic/games/import":
            if self.import_status != 201:
                return httpx.Response(self.import_status, json={"error": {"code": "ILLEGAL_MOVE", "message": "m"}})
            body = json.loads(req.content)
            return httpx.Response(201, json=game_state(mode="imported", endReason="checkmate",
                                                       visibility=body["visibility"], pgnTags=body["tags"]))
        if req.method == "PATCH" and req.url.path == f"/internal/logic/games/{GID}/visibility":
            body = json.loads(req.content)
            self.game.update(visibility=body["visibility"], version=body["expectedVersion"] + 1)
            return httpx.Response(200, json=self.game)
        return httpx.Response(500, json={"oops": "ruta no simulada"})


@pytest.fixture
def env():
    logic = Logic()
    with TestClient(app) as c:
        app.state.client = httpx.AsyncClient(transport=httpx.MockTransport(logic.handler))
        c.cookies.set("session", TOKEN)
        yield c, logic


def read_pgn(text):
    return chess.pgn.read_game(io.StringIO(text))


# ------------------------------------------------------------------------------- exportar


def test_export_returns_pgn_file(env):
    client, _ = env
    r = client.get(f"/games/{GID}/pgn")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/x-chess-pgn")
    assert f'filename="partida-{GID}.pgn"' in r.headers["content-disposition"]
    game = read_pgn(r.text)
    assert [m.uci() for m in game.mainline_moves()] == SCHOLAR_UCI
    h = game.headers
    assert (h["Result"], h["Termination"], h["Date"], h["Site"]) == ("1-0", "normal", "2026.12.08", "Insightful Games")
    assert (h["White"], h["Black"]) == ("?", "?")  # no se identifica a los usuarios
    assert "FEN" not in h and "SetUp" not in h


@pytest.mark.parametrize(
    "over, result, termination",
    [
        ({"result": "black", "endReason": "surrender"}, "0-1", "normal"),
        ({"result": "draw", "endReason": "draw"}, "1/2-1/2", "normal"),
        ({"result": "black", "endReason": "timeout"}, "0-1", "time forfeit"),
        ({"status": "in_progress", "result": None, "endReason": None}, "*", "unterminated"),
    ],
)
def test_export_result_and_termination(env, over, result, termination):
    client, logic = env
    logic.game = game_state(**over)
    h = read_pgn(client.get(f"/games/{GID}/pgn").text).headers
    assert (h["Result"], h["Termination"]) == (result, termination)


def test_export_vs_bot_names_the_bot(env):
    client, logic = env
    logic.game = game_state(mode="vs_bot", botLevel=7, participants=[{"userId": UID, "color": "black"}])
    h = read_pgn(client.get(f"/games/{GID}/pgn").text).headers
    assert (h["White"], h["Black"], h["Event"]) == ("Botcito (nivel 7)", "?", "Partida contra Botcito")


def test_export_custom_start_position_writes_fen(env):
    client, logic = env
    start = "4k3/8/8/8/8/8/4P3/4K3 w - - 0 1"
    moves, fen = moves_of(["e2e4", "e8d7"], start)
    logic.game = game_state(initialFen=start, moves=moves, fen=fen, result="draw", endReason="draw")
    game = read_pgn(client.get(f"/games/{GID}/pgn").text)
    assert (game.headers["SetUp"], game.headers["FEN"]) == ("1", start)
    assert game.end().board().fen() == fen


def test_export_imported_keeps_original_tags(env):
    client, logic = env
    logic.game = game_state(mode="imported", pgnTags={"White": "Carlsen", "Black": "Nakamura", "Event": "Blitz",
                                                      "WhiteElo": "2850", "Bogus": "x"})
    h = read_pgn(client.get(f"/games/{GID}/pgn").text).headers
    assert (h["White"], h["Black"], h["Event"], h["WhiteElo"]) == ("Carlsen", "Nakamura", "Blitz", "2850")
    assert "Bogus" not in h


def test_export_shared_game_of_other_user_is_allowed(env):
    client, logic = env
    logic.game = game_state(visibility="shared",
                            participants=[{"userId": OTHER, "color": "white"}, {"userId": OTHER, "color": "black"}])
    assert client.get(f"/games/{GID}/pgn").status_code == 200


def test_export_private_game_of_other_user_is_404(env):
    client, logic = env
    logic.game = game_state(participants=[{"userId": OTHER, "color": "white"}])
    r = client.get(f"/games/{GID}/pgn")
    assert r.status_code == 404 and r.json()["error"]["code"] == "GAME_NOT_FOUND"


def test_export_missing_game_and_bad_id(env):
    client, logic = env
    logic.game = None
    assert client.get(f"/games/{GID}/pgn").json()["error"]["code"] == "GAME_NOT_FOUND"
    logic.calls.clear()
    assert client.get("/games/nope/pgn").status_code == 404 and not logic.calls


def test_export_incoherent_game_is_502(env):
    client, logic = env
    bad = game_state()
    bad["moves"][1]["uci"] = "e2e4"  # ilegal tras 1. e4
    logic.game = bad
    r = client.get(f"/games/{GID}/pgn")
    assert r.status_code == 502 and r.json()["error"]["code"] == "UPSTREAM_ERROR"


def test_export_requires_session(env):
    client, _ = env
    client.cookies.clear()
    assert client.get(f"/games/{GID}/pgn").status_code == 401


# ------------------------------------------------------------------------------- importar


def test_import_sends_uci_moves_and_sanitized_tags(env):
    client, logic = env
    r = client.post("/games/import", json={"pgn": SCHOLAR, "visibility": "shared"})
    assert r.status_code == 201
    assert r.json()["mode"] == "imported"
    sent = json.loads(logic.calls[-1].content)
    assert logic.calls[-1].url.path == "/internal/logic/games/import"
    assert sent["userId"] == UID and sent["visibility"] == "shared"
    assert sent["moves"] == SCHOLAR_UCI
    assert sent["result"] == "white"
    assert sent["initialFen"] == chess.STARTING_FEN
    assert sent["tags"] == {"Event": "Club", "White": "Ana", "Black": "Beto"}
    assert "x-user-id" not in logic.calls[-1].headers  # la identidad va en el cuerpo, fijada por el gateway


def test_import_defaults_to_private(env):
    client, logic = env
    client.post("/games/import", json={"pgn": SCHOLAR})
    assert json.loads(logic.calls[-1].content)["visibility"] == "private"


def test_import_scopes_and_hashes_idempotency_key(env):
    client, logic = env
    header = {"Idempotency-Key": "retry", "X-User-Id": "una-identidad-no-confiable"}
    for visibility in ("private", "private", "shared"):
        assert client.post("/games/import", headers=header,
                           json={"pgn": SCHOLAR, "visibility": visibility, "userId": "otro"}).status_code == 201
    first, repeated, different = [json.loads(call.content) for call in logic.calls]
    assert first == repeated and first["userId"] == UID
    assert first["creationKey"] == different["creationKey"] and first["creationKey"].startswith("pgn:")
    assert first["requestFingerprint"] != different["requestFingerprint"]


@pytest.mark.parametrize("suffix", ["", "1-0 1-0", "1-0 5. d4", "texto. 1-0", "(4... Qe7 1-0"])
def test_requires_one_terminal_marker_at_end(suffix):
    with pytest.raises(pgn.PgnError):
        pgn.parse_import(SCHOLAR.strip().removesuffix("1-0") + suffix)


@pytest.mark.parametrize("file", sorted((Path(__file__).resolve().parents[1] / "escenarios/pgn/validos").glob("*.pgn")),
                         ids=lambda file: file.stem)
def test_original_corpus_round_trip(file):
    original = file.read_text(encoding="utf-8-sig")
    parsed = pgn.parse_import(original)
    moves, fen = moves_of(parsed["moves"], parsed["initialFen"])
    exported = pgn.export_pgn(game_state(mode="imported", initialFen=parsed["initialFen"], moves=moves, fen=fen,
                                        pgnTags=parsed["tags"], result=parsed["result"]))
    assert list(read_pgn(exported).mainline_moves()) == list(read_pgn(original).mainline_moves())
    assert pgn.parse_import(exported)["result"] == parsed["result"]


def test_strict_header_escaping_and_result_agreement():
    text = SCHOLAR.replace('[Event "Club"]', r'[Event "Club \"A\" \\ zona"]')
    parsed = pgn.parse_import(text)
    assert parsed["tags"]["Event"] == 'Club "A" \\ zona'
    game = game_state(mode="imported", pgnTags=parsed["tags"])
    assert pgn.parse_import(pgn.export_pgn(game))["tags"]["Event"] == parsed["tags"]["Event"]
    with pytest.raises(pgn.PgnError):
        pgn.parse_import(SCHOLAR.replace('[Result "1-0"]', '[Result "*"]'))


def test_import_round_trip_keeps_final_position(env):
    client, logic = env
    client.post("/games/import", json={"pgn": SCHOLAR})
    sent = json.loads(logic.calls[-1].content)
    moves, fen = moves_of(sent["moves"])
    logic.game = game_state(mode="imported", moves=moves, fen=fen, pgnTags=sent["tags"])
    exported = read_pgn(client.get(f"/games/{GID}/pgn").text)
    assert exported.end().board().fen() == read_pgn(SCHOLAR).end().board().fen()
    assert exported.headers["White"] == "Ana"


LONG = "[Result \"1/2-1/2\"]\n\n" + " ".join(["Nf3 Nf6 Ng1 Ng8"] * 151) + " 1/2-1/2"


@pytest.mark.parametrize(
    "body, fragment",
    [
        ({"pgn": "hola, esto no es un PGN"}, "ninguna jugada"),
        ({"pgn": '[Result "1-0"]\n\n1. e4 e5 2. Ke3 1-0'}, "PGN inválido"),
        ({"pgn": '[Result "1-0"]\n\n1. e4 e5 2. Zz9 1-0'}, "Texto no reconocido"),
        ({"pgn": '[Result "*"]\n\n1. e4 e5 *'}, "no está terminada"),
        ({"pgn": SCHOLAR + "\n" + SCHOLAR}, "más de una partida"),
        ({"pgn": '[Variant "Atomic"]\n[Result "1-0"]\n\n1. e4 1-0'}, "estándar"),
        ({"pgn": '[Variant "Chess960"]\n[Result "1-0"]\n\n1. e4 1-0'}, "estándar"),
        ({"pgn": SCHOLAR.replace('"1-0"', '"0-1"')}, "no coincide"),
        ({"pgn": '[SetUp "1"]\n[FEN "basura"]\n[Result "1-0"]\n\n1. e4 1-0'}, "FEN"),
        ({"pgn": LONG}, "600"),
        ({"pgn": "[Event \"x\"]\n" * 6000 + SCHOLAR}, "KB"),
        ({"pgn": ""}, "Falta"),
        ({"pgn": 42}, "Falta"),
        ({"pgn": SCHOLAR, "visibility": "public"}, "visibility"),
    ],
)
def test_import_rejects_invalid_pgn_without_calling_logic(env, body, fragment):
    client, logic = env
    r = client.post("/games/import", json=body)
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "VALIDATION_ERROR"
    assert fragment in r.json()["error"]["message"]
    assert not logic.calls


def test_import_rejects_non_json_body(env):
    client, logic = env
    r = client.post("/games/import", content=SCHOLAR, headers={"Content-Type": "text/plain"})
    assert r.status_code == 400 and not logic.calls


def test_import_relays_game_logic_rejection(env):
    client, logic = env
    logic.import_status = 400
    r = client.post("/games/import", json={"pgn": SCHOLAR})
    assert r.status_code == 400 and r.json()["error"]["code"] == "ILLEGAL_MOVE"


def test_import_requires_session(env):
    client, logic = env
    client.cookies.clear()
    assert client.post("/games/import", json={"pgn": SCHOLAR}).status_code == 401 and not logic.calls


def test_imported_game_readable_but_not_playable(env):
    client, logic = env
    logic.game = game_state(mode="imported")
    assert client.get(f"/games/{GID}").status_code == 200
    r = client.post(f"/games/{GID}/resign", json={"side": "white"})
    assert r.status_code == 404


def test_imported_visibility_keeps_the_version_check_and_skips_the_live_hub(env):
    client, logic = env
    logic.game = game_state(mode="imported")
    path = f"/games/{GID}/visibility"
    r = client.patch(path, json={"visibility": "shared", "expectedVersion": 7})
    assert r.status_code == 200 and r.json()["version"] == 8
    assert [call.method for call in logic.calls] == ["GET", "PATCH"]
    client.cookies.set("session", jwt.encode({"sub": OTHER, "exp": int(time.time()) + 60}, "x" * 40, algorithm="HS256"))
    assert client.patch(path, json={"visibility": "private", "expectedVersion": 8}).status_code == 404
    assert [call.method for call in logic.calls] == ["GET", "PATCH", "GET"]


def test_parse_import_accepts_lichess_style_comments():
    text = ('[Event "Rated Blitz game"]\n[Site "https://lichess.org/abc"]\n[Result "1-0"]\n\n'
            "1. e4 { [%eval 0.17] [%clk 0:03:00] } 1... e5 { [%clk 0:03:00] } 2. Qh5?! (2. Nf3 Nc6 (2... d6)) "
            "2... Nc6 $2 3. Bc4 Nf6?? 4. Qxf7# 1-0\n")
    parsed = pgn.parse_import(text)
    assert parsed["moves"] == SCHOLAR_UCI and parsed["result"] == "white"
    assert parsed["tags"]["Site"] == "https://lichess.org/abc"


def test_parse_import_cleans_tag_values():
    text = '[White "Ana\\u0001' + "x" * 300 + '"]\n[Result "1-0"]\n\n1. e4 e5 2. Qh5 Nc6 3. Bc4 Nf6 4. Qxf7# 1-0'
    tags = pgn.parse_import(text)["tags"]
    assert len(tags["White"]) == pgn.TAG_MAX_LEN
