"""splent feature:autodeploy status | history | check | pause | resume."""

import json
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from splent_io.splent_feature_autodeploy import commands
from splent_io.splent_feature_autodeploy.services import AgentRefused, AgentUnreachable

STATUS = {
    "status": "held",
    "detail": "cccccccccccc failed and was rolled back",
    "problems": [],
    "image": "git.splent.io/splent-io/demo:stable",
    "running_image": "sha256:" + "b" * 64,
    "running_versions": {"product_version": "1.4.0"},
    "pending_image": "sha256:" + "c" * 64,
    "last_check": "2026-10-10T09:15:00Z",
    "window": "02:00-05:00",
    "paused": False,
    "bad_images": ["sha256:" + "c" * 64],
    "last_deploy": {
        "result": "rolled_back",
        "finished_at": "2026-10-11T03:11:00Z",
        "from_image": "sha256:" + "b" * 64,
        "to_image": "sha256:" + "c" * 64,
    },
}

ENTRY = {
    "finished_at": "2026-10-11T03:11:00Z",
    "result": "rolled_back",
    "from_image": "sha256:" + "b" * 64,
    "to_image": "sha256:" + "c" * 64,
    "duration_seconds": 640.2,
    "product_version_from": "1.4.0",
    "product_version_to": None,
    "features_changed": [
        {"name": "splent_feature_events", "from": "v0.3.0", "to": "v0.4.0"}
    ],
    "reason": "the healthcheck reports it unhealthy",
    "problems": [],
}


@pytest.fixture
def fake():
    service = MagicMock()
    service.status.return_value = STATUS
    service.history.return_value = [ENTRY]
    with patch.object(commands, "_service", return_value=service):
        yield service


def run(command, *args):
    return CliRunner().invoke(command, list(args))


def test_status(fake):
    result = run(commands.status)
    assert result.exit_code == 0, result.output
    assert "held" in result.output
    assert "bbbbbbbbbbbb" in result.output
    assert "cccccccccccc" in result.output
    assert "1.4.0" in result.output
    assert "02:00-05:00 UTC" in result.output
    assert "rolled_back" in result.output


def test_status_as_json(fake):
    result = run(commands.status, "--json")
    assert json.loads(result.output) == STATUS


def test_history(fake):
    result = run(commands.history, "--limit", "3")
    assert result.exit_code == 0, result.output
    fake.history.assert_called_once_with(3)
    assert "rolled_back" in result.output
    assert "splent_feature_events v0.3.0 -> v0.4.0" in result.output
    assert "the healthcheck reports it unhealthy" in result.output


def test_history_limit_is_bounded(fake):
    assert run(commands.history, "--limit", "0").exit_code == 2


@pytest.mark.parametrize("name", ["check", "pause", "resume"])
def test_actions(fake, name):
    result = run(getattr(commands, name))
    assert result.exit_code == 0, result.output
    getattr(fake, name).assert_called_once_with()


@pytest.mark.parametrize(
    "error, hint",
    [
        (
            AgentUnreachable("http://demo_autodeploy:8080 did not answer"),
            "product network",
        ),
        (
            AgentRefused("the agent refused the shared secret"),
            "AUTODEPLOY_SECRET differs",
        ),
    ],
)
def test_failures_explain_themselves(fake, error, hint):
    fake.status.side_effect = error
    result = run(commands.status)
    assert result.exit_code == 1
    assert str(error) in result.output
    assert hint in result.output


def test_every_command_is_registered():
    assert [c.name for c in commands.cli_commands] == [
        "status",
        "history",
        "check",
        "pause",
        "resume",
    ]
