import pytest

from test_gateway import OTHER, USER, auth, env  # noqa: F401 (fixture)
from test_local_games import LOGIC_GAMES, local_state


@pytest.fixture
def stub_security_quota():
    """Usa el conector real, con Auth simulado en el transporte."""


def test_mobile_delegates_the_same_game_operation_and_preserves_rejection(env):
    client, internal = env
    path = "/internal/auth/quota/create-game"
    internal.on("POST", path, 204)
    internal.on("POST", LOGIC_GAMES, 201, local_state())
    headers = auth(sub=USER)
    r = client.post("/games", json={"mode": "local"}, headers={**headers, "X-User-Id": OTHER})
    assert r.status_code == 201
    assert [c.url.path for c in internal.calls] == [path, LOGIC_GAMES]
    assert internal.calls[0].headers["Authorization"] == headers["Authorization"]
    assert "X-User-Id" not in internal.calls[0].headers
    assert "Authorization" not in internal.calls[1].headers

    internal.calls.clear()
    internal.on("POST", path, 503)
    assert client.post("/games", json={"mode": "local"}, headers=headers).status_code == 503
    assert [c.url.path for c in internal.calls] == [path]
