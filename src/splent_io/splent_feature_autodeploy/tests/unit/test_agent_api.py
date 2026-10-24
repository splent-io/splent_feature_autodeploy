"""The agent's HTTP API: the shared secret guards every path, in constant
time, and the five endpoints do what they say."""

import json
import threading
import urllib.error
import urllib.request

import pytest

pytest.importorskip("autodeploy_agent")

from autodeploy_agent import api as agent_api  # noqa: E402
from autodeploy_agent import deployer as agent  # noqa: E402
from autodeploy_agent.config import AgentConfig  # noqa: E402
from autodeploy_agent.state import StateStore  # noqa: E402

from .fake_docker import CHANNEL, DB, WEB, FakeClock, FakeDockerAPI  # noqa: E402

SECRET = "correct horse battery staple"
GOOD = f"Bearer {SECRET}"


@pytest.fixture
def deployer(tmp_path):
    config = AgentConfig.from_env(
        {
            "SPLENT_IMAGE": CHANNEL,
            "AUTODEPLOY_WEB_CONTAINER": WEB,
            "AUTODEPLOY_DB_CONTAINER": DB,
            "AUTODEPLOY_SECRET": SECRET,
        }
    )
    world = FakeDockerAPI().standard_world()
    return agent.Deployer(
        world,
        config,
        StateStore(tmp_path),
        clock=FakeClock(),
        probe=world.probe,
    )


@pytest.fixture
def triggered():
    return []


@pytest.fixture
def api(deployer, triggered):
    return agent_api.Api(
        deployer,
        SECRET,
        lambda ignore_window=False: triggered.append(ignore_window),
    )


@pytest.mark.parametrize(
    "header",
    [
        None,
        "",
        "Bearer",
        "Bearer ",
        "Bearer wrong",
        f"Bearer {SECRET}x",
        f"Basic {SECRET}",
        SECRET,
    ],
)
@pytest.mark.parametrize(
    "method, path",
    [
        ("GET", "/status"),
        ("GET", "/history"),
        ("POST", "/check"),
        ("POST", "/pause"),
        ("POST", "/resume"),
        ("GET", "/does-not-exist"),
    ],
)
def test_every_path_needs_the_secret(api, triggered, header, method, path):
    status, payload = api.handle(method, path, header)
    assert (status, payload) == (401, {"error": "unauthorized"})
    assert triggered == []


def test_the_secret_is_compared_in_constant_time(api, monkeypatch):
    seen = []

    def spy(left, right):
        seen.append((left, right))
        return left == right

    monkeypatch.setattr(agent_api.hmac, "compare_digest", spy)
    assert api.handle("GET", "/status", GOOD)[0] == 200
    assert seen == [(SECRET.encode(), SECRET.encode())]


def test_the_scheme_is_case_insensitive(api):
    assert api.handle("GET", "/status", f"bearer {SECRET}")[0] == 200


def test_an_agent_without_a_secret_refuses_everything(deployer):
    api = agent_api.Api(deployer, "", lambda: None)
    assert api.handle("GET", "/status", "Bearer ")[0] == 401
    assert api.handle("GET", "/status", "Bearer anything")[0] == 401


def test_status(api):
    status, payload = api.handle("GET", "/status", GOOD)
    assert status == 200
    assert payload["status"] == "idle"
    assert payload["image"] == CHANNEL
    assert SECRET not in json.dumps(payload)


def test_history_is_newest_first_and_limited(api, deployer):
    for n in range(5):
        deployer.store.append_history({"result": "success", "n": n})

    status, payload = api.handle("GET", "/history?limit=2", GOOD)
    assert status == 200
    assert [e["n"] for e in payload["entries"]] == [4, 3]

    assert api.handle("GET", "/history?limit=0", GOOD)[1]["limit"] == 1
    assert api.handle("GET", "/history?limit=9999", GOOD)[1]["limit"] == 200
    assert api.handle("GET", "/history", GOOD)[1]["limit"] == 20
    assert api.handle("GET", "/history?limit=lots", GOOD)[0] == 400


def test_check_wakes_the_loop(api, triggered):
    status, payload = api.handle("POST", "/check", GOOD)
    assert status == 202
    assert payload["accepted"] is True
    assert triggered == [True], "Check now ignores the update window"


def test_pause_and_resume(api, deployer, triggered):
    status, payload = api.handle("POST", "/pause", GOOD)
    assert status == 200 and payload["paused"] is True and payload["status"] == "paused"
    assert deployer.store.get("paused") is True
    assert triggered == []

    status, payload = api.handle("POST", "/resume", GOOD)
    assert status == 200 and payload["paused"] is False
    assert triggered == [False], "resuming checks right away, within the window"


def test_wrong_method_and_unknown_path(api):
    assert api.handle("POST", "/status", GOOD)[0] == 405
    assert api.handle("GET", "/check", GOOD)[0] == 405
    assert api.handle("GET", "/rollback", GOOD)[0] == 404
    assert api.handle("POST", "/rollback", GOOD)[0] == 404


def test_over_http(api):
    """The same answers through the real server, on a loopback port."""
    server = agent_api.make_server(api, host="127.0.0.1", port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with pytest.raises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(f"{base}/status", timeout=5)
        assert refused.value.code == 401
        assert refused.value.headers["WWW-Authenticate"].startswith("Bearer")

        request = urllib.request.Request(
            f"{base}/status", headers={"Authorization": GOOD}
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            assert response.status == 200
            assert response.headers["Cache-Control"] == "no-store"
            assert json.loads(response.read())["image"] == CHANNEL

        request = urllib.request.Request(
            f"{base}/pause", method="POST", data=b"", headers={"Authorization": GOOD}
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            assert json.loads(response.read())["paused"] is True
    finally:
        server.shutdown()
        server.server_close()
