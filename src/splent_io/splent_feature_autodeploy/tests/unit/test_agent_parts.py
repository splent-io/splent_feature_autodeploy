"""The agent's smaller parts: its settings, the update window, how a
container is described again on a new image, its state files, and reading
versions."""

from datetime import datetime, timezone

import pytest

pytest.importorskip("autodeploy_agent")

from autodeploy_agent import dockerops  # noqa: E402
from autodeploy_agent.config import AgentConfig, parse_window  # noqa: E402
from autodeploy_agent.state import StateStore  # noqa: E402
from autodeploy_agent.versions import feature_changes, read_versions  # noqa: E402

from .fake_docker import (  # noqa: E402
    CHANNEL,
    NEW_IMAGE,
    OLD_IMAGE,
    WEB,
    FakeDockerAPI,
    image_doc,
    web_container_doc,
)


def at(hour, minute=0):
    return datetime(2026, 10, 10, hour, minute, tzinfo=timezone.utc)


# ── Settings ────────────────────────────────────────────────────────────


def test_defaults_and_the_image_fallback():
    config = AgentConfig.from_env(
        {
            "SPLENT_IMAGE": CHANNEL,
            "AUTODEPLOY_WEB_CONTAINER": "demo_web_deploy",
            "AUTODEPLOY_DB_CONTAINER": "demo_db_deploy",
            "AUTODEPLOY_SECRET": "s",
        }
    )
    assert config.configured
    assert config.image == CHANNEL
    assert (config.interval, config.health_timeout, config.keep_backups) == (
        300,
        600,
        5,
    )
    assert config.window is None
    assert config.registry_auth is None
    assert "secret='s'" not in repr(config)


def test_autodeploy_image_wins_over_splent_image():
    config = AgentConfig.from_env(
        {"SPLENT_IMAGE": "a:stable", "AUTODEPLOY_IMAGE": "b:stable"}
    )
    assert config.image == "b:stable"


def test_placeholders_count_as_unset_and_are_reported():
    config = AgentConfig.from_env(
        {
            "AUTODEPLOY_SECRET": "<SET>",
            "AUTODEPLOY_IMAGE": " <SET> ",
            "AUTODEPLOY_INTERVAL": "soon",
        }
    )
    assert not config.configured
    text = " ".join(config.problems)
    for name in (
        "SPLENT_IMAGE",
        "AUTODEPLOY_WEB_CONTAINER",
        "AUTODEPLOY_DB_CONTAINER",
        "AUTODEPLOY_SECRET",
        "AUTODEPLOY_INTERVAL",
    ):
        assert name in text
    assert config.interval == 300


def test_too_small_numbers_are_refused():
    config = AgentConfig.from_env(
        {"AUTODEPLOY_INTERVAL": "5", "AUTODEPLOY_KEEP_BACKUPS": "0"}
    )
    assert any("AUTODEPLOY_INTERVAL must be at least 30" in p for p in config.problems)
    assert any(
        "AUTODEPLOY_KEEP_BACKUPS must be at least 1" in p for p in config.problems
    )


@pytest.mark.parametrize(
    "text, inside, outside",
    [
        ("02:00-05:00", [at(2), at(4, 59)], [at(5), at(1, 59), at(12)]),
        (
            "22:00-04:00",
            [at(22), at(23, 30), at(0), at(3, 59)],
            [at(4), at(21, 59), at(12)],
        ),
        (" 9:30 - 10:00 ", [at(9, 30)], [at(10), at(9, 29)]),
    ],
)
def test_the_window(text, inside, outside):
    window = parse_window(text)
    assert all(window.contains(moment) for moment in inside)
    assert not any(window.contains(moment) for moment in outside)


@pytest.mark.parametrize(
    "text", ["2-5", "02:00", "25:00-03:00", "02:61-03:00", "03:00-03:00"]
)
def test_a_bad_window_is_a_configuration_problem(text):
    with pytest.raises(ValueError):
        parse_window(text)
    assert not AgentConfig.from_env({"AUTODEPLOY_WINDOW": text}).window


@pytest.mark.parametrize("text", ["", "  ", "<SET>", None])
def test_an_empty_window_means_any_time(text):
    assert parse_window(text) is None


# ── Recreating a container ──────────────────────────────────────────────


def _images():
    old = image_doc(OLD_IMAGE, ["PATH=/bin", "LANG=C"], "1.0", cmd=("python3",))
    new = image_doc(
        NEW_IMAGE, ["PATH=/usr/bin", "LANG=C.UTF-8"], "2.0", cmd=("gunicorn",)
    )
    return old, new


def test_inherited_cmd_entrypoint_and_workdir_follow_the_new_image():
    old, new = _images()
    container = web_container_doc()
    container["Config"].update(
        Cmd=["python3"], Entrypoint=None, WorkingDir="/workspace"
    )

    spec, _extra = dockerops.creation_spec(container, old, new, CHANNEL, NEW_IMAGE)
    assert spec["Cmd"] is None
    assert spec["Entrypoint"] is None
    assert spec["WorkingDir"] == ""


def test_chosen_cmd_entrypoint_and_workdir_are_kept():
    old, new = _images()
    container = web_container_doc()
    container["Config"].update(
        Cmd=["serve"], Entrypoint=["/entry.sh"], WorkingDir="/srv", User="app"
    )

    spec, _extra = dockerops.creation_spec(container, old, new, CHANNEL, NEW_IMAGE)
    assert spec["Entrypoint"] == ["/entry.sh"]
    assert spec["Cmd"] == ["serve"]
    assert spec["WorkingDir"] == "/srv"
    assert spec["User"] == "app"


def test_an_overridden_image_variable_stays_overridden():
    old, new = _images()
    container = web_container_doc()
    container["Config"]["Env"] = ["PATH=/bin", "LANG=es_ES.UTF-8", "SECRET_KEY=x"]

    spec, _extra = dockerops.creation_spec(container, old, new, CHANNEL)
    assert spec["Env"] == ["PATH=/usr/bin", "LANG=es_ES.UTF-8", "SECRET_KEY=x"]


def test_a_healthcheck_inherited_from_the_image_is_left_to_the_new_one():
    old, new = _images()
    probe = {"Test": ["CMD", "true"], "Interval": 1}
    old["Config"]["Healthcheck"] = dict(probe)
    container = web_container_doc()
    container["Config"]["Healthcheck"] = dict(probe)

    spec, _extra = dockerops.creation_spec(container, old, new, CHANNEL)
    assert "Healthcheck" not in spec


def test_host_and_container_network_modes_get_no_endpoints():
    old, new = _images()
    for mode in ("host", "container:abc"):
        container = web_container_doc()
        container["HostConfig"]["NetworkMode"] = mode
        spec, extra = dockerops.creation_spec(container, old, new, CHANNEL)
        assert "NetworkingConfig" not in spec
        assert extra == []


def test_legacy_links_are_rewritten_by_name():
    old, new = _images()
    container = web_container_doc()
    container["HostConfig"]["Links"] = ["/demo_db_deploy:/demo_web_deploy/db"]
    spec, _extra = dockerops.creation_spec(container, old, new, CHANNEL)
    assert spec["HostConfig"]["Links"] == ["/demo_db_deploy:db"]


def test_the_original_is_not_modified():
    old, new = _images()
    container = web_container_doc()
    before = repr(container)
    dockerops.creation_spec(container, old, new, CHANNEL, NEW_IMAGE)
    assert repr(container) == before


def test_pull_errors_inside_the_stream_are_errors():
    class StreamingError(FakeDockerAPI):
        def pull(self, ref, **kwargs):
            return iter([{"status": "Pulling"}, {"error": "manifest unknown"}])

    api = StreamingError().standard_world()
    with pytest.raises(dockerops.PullError, match="manifest unknown"):
        dockerops.pull(api, CHANNEL)


def test_json_is_found_after_log_noise():
    raw = b'INFO starting\n{"cli": "1.0", "features": []}\ntrailing'
    assert dockerops.parse_json_output(raw) == {"cli": "1.0", "features": []}
    assert dockerops.parse_json_output(b"no json here") is None


# ── Versions ────────────────────────────────────────────────────────────


def test_read_versions_from_the_web_container():
    api = FakeDockerAPI().standard_world()
    versions = read_versions(api, WEB)
    assert versions["product"] == "demo"
    assert versions["product_version"] == "1.3.0"
    assert versions["features"]["splent_feature_auth"] == "v1.19.0"


def test_a_container_without_the_cli_has_no_versions():
    api = FakeDockerAPI().standard_world()
    api.versions.clear()
    assert read_versions(api, WEB) is None


def test_feature_changes():
    before = {"features": {"a": "v1", "b": "v1", "gone": "v3"}}
    after = {"features": {"a": "v2", "b": "v1", "new": "v1"}}
    assert feature_changes(before, after) == [
        {"name": "a", "from": "v1", "to": "v2"},
        {"name": "gone", "from": "v3", "to": None},
        {"name": "new", "from": None, "to": "v1"},
    ]
    assert feature_changes(None, None) == []


# ── State ───────────────────────────────────────────────────────────────


def test_state_survives_a_restart(tmp_path):
    store = StateStore(tmp_path)
    store.update(paused=True, last_check="2026-10-10T03:00:00Z")
    store.mark_bad("sha256:bad")

    again = StateStore(tmp_path)
    assert again.get("paused") is True
    assert again.is_bad("sha256:bad")
    assert not (tmp_path / "state.json.tmp").exists()


def test_the_image_it_replaces_is_known_after_a_restart(tmp_path):
    """The agent forgot it when it restarted, so the next deploy kept the
    variables and labels the old image had."""
    kept = {"Id": "sha256:old", "Config": {"Env": ["PYTHON_VERSION=3.13.0"]}}
    StateStore(tmp_path).update(running_image_config=kept)
    assert StateStore(tmp_path).get("running_image_config") == kept


def test_history_skips_a_line_cut_short(tmp_path):
    store = StateStore(tmp_path)
    store.append_history({"result": "success", "n": 1})
    with open(store.history_path, "a") as handle:
        handle.write('{"result": "succ')
    store.append_history({"result": "success", "n": 2})
    assert [e["n"] for e in store.history(10)] == [2, 1]


def test_losing_state_json_does_not_forget_bad_images(tmp_path):
    store = StateStore(tmp_path)
    store.append_history({"result": "rolled_back", "to_image": "sha256:bad"})
    store.append_history({"result": "success", "to_image": "sha256:good"})
    store.state_path.unlink(missing_ok=True)
    (tmp_path / "state.json").write_text("{not json")

    again = StateStore(tmp_path)
    assert again.is_bad("sha256:bad")
    assert not again.is_bad("sha256:good")
    assert (tmp_path / "state.json.unreadable").exists()


def test_an_image_taken_off_the_list_by_hand_stays_off(tmp_path):
    store = StateStore(tmp_path)
    store.append_history({"result": "rolled_back", "to_image": "sha256:bad"})
    store.update(bad_images=[])
    assert not StateStore(tmp_path).is_bad("sha256:bad")


def test_the_fake_holds_calls_to_docker_py_signatures():
    pytest.importorskip("docker")
    api = FakeDockerAPI().standard_world()
    with pytest.raises(TypeError):
        api.stop(WEB, wait=30)
    with pytest.raises(TypeError):
        api.pull(CHANNEL, credentials={"username": "x"})


def test_an_unknown_start_mode_is_a_problem():
    config = AgentConfig.from_env({"AUTODEPLOY_WEB_MIGRATE_ON_START": "sometimes"})
    assert any("AUTODEPLOY_WEB_MIGRATE_ON_START" in p for p in config.problems)
    assert config.web_migrate_on_start == "off"
