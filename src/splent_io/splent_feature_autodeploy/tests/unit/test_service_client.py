"""AutodeployService, the web side's client of the agent: the secret goes
in the Authorization header, never through a proxy, and every failure is
typed so the page can explain it."""

import io
import json
import threading
import urllib.error
import urllib.request

import pytest

from splent_io.splent_feature_autodeploy import services
from splent_io.splent_feature_autodeploy.services import (
    AgentBadResponse,
    AgentNotConfigured,
    AgentRefused,
    AgentUnreachable,
    AutodeployService,
)

URL = "http://demo_autodeploy:8080"
SECRET = "shared-secret"


class Answer:
    def __init__(self, body: bytes):
        self._body = io.BytesIO(body)

    def read(self, size=-1):
        return self._body.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def transport(monkeypatch):
    """Replaces the opener; records requests, answers what the test says."""
    sent = []
    plan = {"answer": b"{}", "raise": None}

    def fake_open(request, timeout=None):
        sent.append((request, timeout))
        if plan["raise"] is not None:
            raise plan["raise"]
        return Answer(plan["answer"])

    monkeypatch.setattr(services._opener, "open", fake_open)
    return sent, plan


def client():
    return AutodeployService(url=URL, secret=SECRET)


@pytest.mark.parametrize(
    "url, secret, missing",
    [
        ("", SECRET, ["AUTODEPLOY_URL"]),
        (URL, "", ["AUTODEPLOY_SECRET"]),
        (URL, "<SET>", ["AUTODEPLOY_SECRET"]),
        ("  ", " <SET> ", ["AUTODEPLOY_URL", "AUTODEPLOY_SECRET"]),
    ],
)
def test_missing_settings_mean_not_configured(transport, url, secret, missing):
    service = AutodeployService(url=url, secret=secret)
    assert service.missing_settings() == missing
    assert not service.configured
    with pytest.raises(AgentNotConfigured):
        service.status()
    assert transport[0] == [], "nothing is sent"


def test_only_http_urls(transport):
    with pytest.raises(AgentNotConfigured, match="http"):
        AutodeployService(url="file:///etc/passwd", secret=SECRET).status()
    assert transport[0] == []


def test_the_secret_travels_as_a_bearer_token(transport):
    sent, plan = transport
    plan["answer"] = json.dumps({"status": "idle"}).encode()

    assert client().status() == {"status": "idle"}
    request, timeout = sent[0]
    assert request.full_url == f"{URL}/status"
    assert request.get_method() == "GET"
    assert request.get_header("Authorization") == f"Bearer {SECRET}"
    assert timeout == services.TIMEOUT_SECONDS


def test_the_commands_are_posts(transport):
    sent, _plan = transport
    service = client()
    service.check()
    service.pause()
    service.resume()
    assert [(r.get_method(), r.full_url) for r, _ in sent] == [
        ("POST", f"{URL}/check"),
        ("POST", f"{URL}/pause"),
        ("POST", f"{URL}/resume"),
    ]


def test_history_asks_for_a_limit_and_keeps_only_entries(transport):
    sent, plan = transport
    plan["answer"] = json.dumps({"entries": [{"result": "success"}, "junk"]}).encode()
    assert client().history(5) == [{"result": "success"}]
    assert sent[0][0].full_url == f"{URL}/history?limit=5"


def test_no_proxy_ever_sees_the_secret(monkeypatch):
    """A default opener picks HTTP_PROXY up from the environment; the
    client's has no proxy handler at all."""

    def proxied(opener):
        return any(isinstance(h, urllib.request.ProxyHandler) for h in opener.handlers)

    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:3128")
    assert proxied(urllib.request.build_opener())
    assert not proxied(services._opener)


@pytest.mark.parametrize(
    "failure, expected",
    [
        (urllib.error.HTTPError(URL, 401, "Unauthorized", {}, None), AgentRefused),
        (urllib.error.HTTPError(URL, 500, "Boom", {}, None), AgentBadResponse),
        (urllib.error.URLError("Name or service not known"), AgentUnreachable),
        (TimeoutError("timed out"), AgentUnreachable),
        (ConnectionRefusedError(111, "Connection refused"), AgentUnreachable),
    ],
)
def test_failures_are_typed(transport, failure, expected):
    transport[1]["raise"] = failure
    with pytest.raises(expected):
        client().status()


@pytest.mark.parametrize("body", [b"<html>", b"[1, 2]", b"\xff\xfe"])
def test_an_answer_that_is_not_an_object_is_refused(transport, body):
    transport[1]["answer"] = body
    with pytest.raises(AgentBadResponse):
        client().status()


def test_an_oversized_answer_is_refused(transport, monkeypatch):
    monkeypatch.setattr(services, "MAX_RESPONSE_BYTES", 10)
    transport[1]["answer"] = json.dumps({"x": "y" * 50}).encode()
    with pytest.raises(AgentBadResponse, match="too large"):
        client().status()


def test_overview_never_raises(transport):
    transport[1]["raise"] = urllib.error.URLError("refused")
    overview = client().overview()
    assert overview["connection"] == "unreachable"
    assert overview["status"] is None
    assert "did not answer" in overview["error"]
    assert (
        AutodeployService(url="", secret="").overview()["connection"]
        == "not_configured"
    )


def test_the_settings_come_from_the_app_config():
    from flask import Flask

    app = Flask("config_test")
    app.config.update(AUTODEPLOY_URL=URL, AUTODEPLOY_SECRET="<SET>")
    with app.app_context():
        service = AutodeployService()
    assert service.url == URL
    assert service.missing_settings() == ["AUTODEPLOY_SECRET"]


# ── Against the real agent ───────────────────────────────────────────────


def test_the_client_and_the_agent_agree(tmp_path):
    """The web side's client against the agent's own HTTP server, in this
    process, over a fake Docker Engine."""
    pytest.importorskip("autodeploy_agent")
    from autodeploy_agent.api import Api, make_server
    from autodeploy_agent.config import AgentConfig
    from autodeploy_agent.deployer import Deployer
    from autodeploy_agent.state import StateStore

    from .fake_docker import CHANNEL, DB, WEB, FakeClock, FakeDockerAPI

    world = FakeDockerAPI().standard_world()
    config = AgentConfig.from_env(
        {
            "SPLENT_IMAGE": CHANNEL,
            "AUTODEPLOY_WEB_CONTAINER": WEB,
            "AUTODEPLOY_DB_CONTAINER": DB,
            "AUTODEPLOY_SECRET": SECRET,
        }
    )
    clock = FakeClock()
    deployer = Deployer(
        world,
        config,
        StateStore(tmp_path),
        clock=clock,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
        probe=world.probe,
    )
    triggered = threading.Event()
    server = make_server(
        Api(deployer, SECRET, lambda ignore_window=False: triggered.set()),
        host="127.0.0.1",
        port=0,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        service = AutodeployService(url=url, secret=SECRET)
        assert service.status()["status"] == "idle"
        service.check()
        assert triggered.is_set()
        deployer.check()  # what the loop does when woken

        overview = service.overview()
        assert overview["connection"] == "ok"
        assert overview["status"]["running_versions"]["product_version"] == "1.4.0"
        assert overview["history"][0]["result"] == "success"

        assert service.pause()["paused"] is True
        assert service.resume()["paused"] is False

        with pytest.raises(AgentRefused):
            AutodeployService(url=url, secret="wrong").status()
    finally:
        server.shutdown()
        server.server_close()
