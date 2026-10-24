"""The agent's check, deploy and rollback, against a fake Docker Engine.

No real Docker: FakeDockerAPI keeps the images, containers and execs in
memory and scripts what the new container's healthcheck reports, what its
/readyz answers and how the migration job ends.
"""

import gzip
import io
import tarfile

import pytest

pytest.importorskip("autodeploy_agent")

from autodeploy_agent import deployer as agent  # noqa: E402
from autodeploy_agent.config import AgentConfig  # noqa: E402
from autodeploy_agent.state import StateStore  # noqa: E402

from .fake_docker import (  # noqa: E402
    CHANNEL,
    DB,
    NEW_IMAGE,
    OLD_IMAGE,
    WEB,
    WEB_ID,
    Conflict,
    FakeClock,
    FakeDockerAPI,
)

#: What the new container runs: the digest the channel pointed to.
NEW_REF = f"git.splent.io/splent-io/demo@sha256:{NEW_IMAGE[-8:]}"

ENV = {
    "SPLENT_APP": "demo",
    "SPLENT_IMAGE": CHANNEL,
    "AUTODEPLOY_WEB_CONTAINER": WEB,
    "AUTODEPLOY_DB_CONTAINER": DB,
    "AUTODEPLOY_SECRET": "shared-secret",
    "AUTODEPLOY_HEALTH_TIMEOUT": "120",
}


@pytest.fixture
def world():
    return FakeDockerAPI().standard_world()


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def make(world, clock, tmp_path):
    """A Deployer over the fake world, its data in tmp_path."""

    def build(**env):
        config = AgentConfig.from_env({**ENV, **env})
        store = StateStore(tmp_path / "data")
        return agent.Deployer(
            world,
            config,
            store,
            clock=clock,
            monotonic=clock.monotonic,
            sleep=clock.sleep,
            poll_interval=5,
            probe=world.probe,
        )

    return build


def calls(world, kind):
    return [call for call in world.calls if call[0] == kind]


def running_web(world):
    return world.by_name(WEB)


# ── Nothing to do ────────────────────────────────────────────────────────


def test_the_same_image_means_nothing_to_do(make, world):
    world.registry[CHANNEL] = OLD_IMAGE
    deployer = make()

    assert deployer.check() == agent.UP_TO_DATE

    state = deployer.store.snapshot()
    assert state["status"] == agent.IDLE
    assert state["running_image"] == OLD_IMAGE
    assert state["running_versions"]["product_version"] == "1.3.0"
    assert state["last_check"] == "2026-10-10T03:00:00Z"
    assert not calls(world, "create")
    assert not list(deployer.store.backups_dir.iterdir())


def test_an_unconfigured_agent_touches_nothing(world, tmp_path, clock):
    config = AgentConfig.from_env({"AUTODEPLOY_SECRET": "<SET>"})
    deployer = agent.Deployer(world, config, StateStore(tmp_path), clock=clock)

    assert deployer.check() == agent.NOT_CONFIGURED
    assert world.calls == []
    status = deployer.status()
    assert status["status"] == agent.NOT_CONFIGURED
    assert any("SPLENT_IMAGE" in problem for problem in status["problems"])
    assert any("AUTODEPLOY_SECRET" in problem for problem in status["problems"])


def test_a_registry_that_refuses_the_pull_is_an_error_not_a_deploy(make, world):
    world.pull_error = RuntimeError("unauthorized: authentication required")
    deployer = make()

    assert deployer.check() == agent.ERROR
    state = deployer.store.snapshot()
    assert "unauthorized" in state["detail"]
    assert not calls(world, "create")


def test_private_registry_credentials_go_with_the_pull(make, world):
    world.registry[CHANNEL] = OLD_IMAGE
    make(AUTODEPLOY_REGISTRY_USER="bot", AUTODEPLOY_REGISTRY_TOKEN="t0ken").check()

    assert calls(world, "pull") == [
        ("pull", CHANNEL, {"username": "bot", "password": "t0ken"})
    ]


# ── A deploy that works ─────────────────────────────────────────────────


def test_a_new_image_is_deployed(make, world):
    deployer = make()

    assert deployer.check() == agent.SUCCESS

    web = running_web(world)
    assert web["Image"] == NEW_IMAGE
    assert web["Id"] != WEB_ID
    assert web["State"]["Status"] == "running"
    # The previous container was kept until the new one was healthy, then
    # removed.
    assert WEB_ID not in world.containers
    assert ("rename", WEB_ID, f"{WEB}-previous") in world.calls
    assert ("stop", WEB_ID) in world.calls
    assert ("remove", WEB_ID) in world.calls
    order = [
        (call[0], call[1])
        for call in world.calls
        if call[0] in ("rename", "create", "stop", "start")
    ]
    new_id = web["Id"]
    job_id = world.migrations[0]["Id"]
    # The web container is created, the old one stopped, the migration job
    # runs, and only then does the new version start.
    assert order == [
        ("rename", WEB_ID),
        ("create", WEB),
        ("stop", WEB_ID),
        ("create", f"{WEB}-migrate"),
        ("start", job_id),
        ("start", new_id),
    ]
    assert ("remove", job_id) in world.calls

    state = deployer.store.snapshot()
    assert state["status"] == agent.IDLE
    assert state["in_progress"] is None
    assert state["running_image"] == NEW_IMAGE
    assert state["running_versions"]["product_version"] == "1.4.0"
    assert state["last_deploy"]["result"] == agent.SUCCESS


def test_the_new_container_keeps_the_configuration_of_the_old_one(make, world):
    make().check()

    spec = world.created[0]
    assert spec["Image"] == NEW_REF
    # Environment: the container's own values, on top of the NEW image's.
    assert "SECRET_KEY=from-env-deploy" in spec["Env"]
    assert "SPLENT_APP=demo" in spec["Env"]
    assert "PYTHON_VERSION=3.13.1" in spec["Env"]
    assert "PYTHON_VERSION=3.13.0" not in spec["Env"]
    # Labels: Compose's kept and pointed at the new image; the old image's
    # own label left for the new image to bring.
    assert spec["Labels"]["com.docker.compose.project"] == "demo_deploy"
    assert spec["Labels"]["com.docker.compose.service"] == WEB
    assert spec["Labels"]["com.docker.compose.image"] == NEW_IMAGE
    assert "org.opencontainers.image.version" not in spec["Labels"]
    # The compose command: is the container's, the entrypoint and working
    # directory were the old image's defaults.
    assert spec["Cmd"] == [
        "bash",
        "-c",
        "bash /workspace/demo/entrypoints/entrypoint.prod.sh",
    ]
    assert spec["Entrypoint"] is None
    assert spec["WorkingDir"] == ""
    assert spec["Healthcheck"]["StartPeriod"] == 180_000_000_000
    # Docker's default hostname is the old container's id; not inherited.
    assert "Hostname" not in spec
    assert "MacAddress" not in spec
    # Mounts, binds, ports, restart policy.
    host = spec["HostConfig"]
    assert host["Mounts"][0]["Source"] == "demo_web_deploy_uploads"
    assert host["Binds"] == [
        "/srv/demo/docker/.env.deploy:/workspace/demo/docker/.env.deploy:ro"
    ]
    assert host["PortBindings"] == {
        "5000/tcp": [{"HostIp": "127.0.0.1", "HostPort": "5123"}]
    }
    assert host["RestartPolicy"]["Name"] == "unless-stopped"
    assert spec["ExposedPorts"] == {"5000/tcp": {}}
    # Networks and aliases, minus the old container's id.
    endpoints = spec["NetworkingConfig"]["EndpointsConfig"]
    assert list(endpoints) == ["demo_network"]
    assert endpoints["demo_network"]["Aliases"] == [WEB, "web"]
    container_id, network, options = world.connected[0]
    assert network == "monitoring"
    assert options["aliases"] == ["demo-web"]


def test_compose_keeps_the_container_when_compose_built_the_old_image(make, world):
    """An image built by `docker compose build` carries the project and service
    labels too. Read as inherited, they were dropped, and the next
    `docker compose up` failed: the name was taken by a container Compose no
    longer recognised."""
    world.images[OLD_IMAGE]["Config"]["Labels"].update(
        {
            "com.docker.compose.project": "demo_deploy",
            "com.docker.compose.service": WEB,
        }
    )
    make().check()

    labels = world.created[0]["Labels"]
    assert labels["com.docker.compose.project"] == "demo_deploy"
    assert labels["com.docker.compose.service"] == WEB
    assert labels["com.docker.compose.image"] == NEW_IMAGE


def test_the_database_is_backed_up_first(make, world, clock):
    deployer = make()
    deployer.check()

    backups = list(deployer.store.backups_dir.glob("*.sql.gz"))
    assert [b.name for b in backups] == [f"20261010T030000Z-{OLD_IMAGE[7:19]}.sql.gz"]
    content = gzip.decompress(backups[0].read_bytes())
    assert content.rstrip().endswith(b"-- Dump completed on 2026-10-10  3:00:01")
    assert b"mariadb-dump: warning" not in content  # stderr is not the dump
    dump_exec = [c for c in world.calls if c[0] == "exec" and c[1] == DB]
    assert dump_exec, "the dump runs in the database container"
    script = [e for e in world.execs.values() if "mariadb-dump" in e["cmd"][-1]][0][
        "cmd"
    ][-1]
    assert "--single-transaction --routines --triggers" in script
    assert 'MYSQL_PWD="$pw"' in script and "never-seen" not in script
    # The backup exists before the web container is touched.
    exec_index = world.calls.index(dump_exec[0])
    rename_index = world.calls.index(("rename", WEB_ID, f"{WEB}-previous"))
    assert exec_index < rename_index


def test_the_history_records_what_changed(make, world, clock):
    world.health_plan[NEW_IMAGE] = ["starting"] * 3 + ["healthy"]
    deployer = make()
    deployer.check()

    [entry] = deployer.store.history()
    assert entry["result"] == "success"
    assert entry["from_image"] == OLD_IMAGE
    assert entry["to_image"] == NEW_IMAGE
    assert entry["from_ref"] == CHANNEL and entry["to_ref"] == NEW_REF
    assert entry["channel"] == CHANNEL
    assert entry["migration"] == {"command": "splent db:upgrade", "exit_code": 0}
    assert entry["product"] == "demo"
    assert entry["product_version_from"] == "1.3.0"
    assert entry["product_version_to"] == "1.4.0"
    assert entry["features_changed"] == [
        {"name": "splent_feature_auth", "from": "v1.19.0", "to": "v1.19.1"},
        {"name": "splent_feature_autodeploy", "from": None, "to": "v0.1.0"},
    ]
    assert entry["duration_seconds"] == 15.0
    assert entry["backup"].endswith(".sql.gz")
    assert entry["log_tail"] == ""


def test_a_backup_is_readable_by_the_agent_alone(make, world):
    """The dump holds password and API token hashes."""
    import stat

    deployer = make()
    deployer.check()
    (backup,) = list(deployer.store.backups_dir.glob("*.sql.gz"))
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600


def test_an_alias_listed_twice_is_recreated_once():
    from autodeploy_agent import dockerops

    endpoint = dockerops._endpoint({"Aliases": ["web", "web", "abc123"]}, {"abc123"})
    assert endpoint["Aliases"] == ["web"]


def test_backups_beyond_the_limit_are_deleted(make, world):
    deployer = make(AUTODEPLOY_KEEP_BACKUPS="2")
    for name in (
        "20261001T000000Z-x.sql.gz",
        "20261002T000000Z-x.sql.gz",
        "20261003T000000Z-x.sql.gz",
    ):
        (deployer.store.backups_dir / name).write_bytes(b"old")

    deployer.check()

    names = sorted(p.name for p in deployer.store.backups_dir.iterdir())
    assert names == [
        "20261003T000000Z-x.sql.gz",
        f"20261010T030000Z-{OLD_IMAGE[7:19]}.sql.gz",
    ]


# ── A deploy that does not come up ──────────────────────────────────────


def test_an_unhealthy_release_is_rolled_back(make, world):
    world.health_plan[NEW_IMAGE] = ["starting", "unhealthy"]
    deployer = make()

    assert deployer.check() == agent.ROLLED_BACK

    web = running_web(world)
    assert web["Id"] == WEB_ID, "the previous container is back under its name"
    assert web["Image"] == OLD_IMAGE
    assert web["State"]["Status"] == "running"
    assert world.by_name(f"{WEB}-previous") is None
    assert len(world.containers) == 2  # web and db, the new one is gone

    # The database went back to the backup: copied in, dropped, imported.
    [(container, path, names, _payload)] = world.archives
    assert (container, path, names) == (
        DB,
        "/tmp",
        ["splent-autodeploy-restore.sql.gz"],
    )
    [script] = world.restore_scripts
    assert "DROP DATABASE IF EXISTS" in script and "CREATE DATABASE" in script
    assert script.index("DROP DATABASE") < script.index("gunzip -c")

    [entry] = deployer.store.history()
    assert entry["result"] == "rolled_back"
    assert entry["reason"] == "the healthcheck reports it unhealthy"
    assert "CommandError" in entry["log_tail"]
    assert [c[2] for c in world.calls if c[0] == "logs"] == [80]
    # What the failed release would have changed, read while it ran.
    assert {"name": "splent_feature_auth", "from": "v1.19.0", "to": "v1.19.1"} in entry[
        "features_changed"
    ]

    state = deployer.store.snapshot()
    assert state["status"] == agent.HELD
    assert NEW_IMAGE in state["bad_images"]
    assert state["running_image"] == OLD_IMAGE
    assert state["last_deploy"]["result"] == "rolled_back"


def test_the_restored_archive_is_the_backup(make, world):
    world.health_plan[NEW_IMAGE] = ["unhealthy"]
    deployer = make()
    deployer.check()

    [backup] = deployer.store.backups_dir.glob("*.sql.gz")
    payload = world.archives[0][3]
    with tarfile.open(fileobj=io.BytesIO(payload)) as tar:
        inside = tar.extractfile("splent-autodeploy-restore.sql.gz").read()
    assert inside == backup.read_bytes()


def test_a_bad_image_is_never_tried_twice(make, world):
    world.health_plan[NEW_IMAGE] = ["unhealthy"]
    deployer = make()
    deployer.check()

    def web_creates():
        return [c for c in calls(world, "create") if c[1] == WEB]

    creates, backups = (
        len(web_creates()),
        len(list(deployer.store.backups_dir.iterdir())),
    )

    assert deployer.check() == agent.HELD
    # Not even after the agent restarts with the state it left.
    assert make().check() == agent.HELD

    assert len(web_creates()) == creates == 1
    assert len(list(deployer.store.backups_dir.iterdir())) == backups == 1
    assert len(deployer.store.history()) == 1


def test_the_next_release_after_a_bad_one_is_deployed(make, world):
    world.health_plan[NEW_IMAGE] = ["unhealthy"]
    deployer = make()
    deployer.check()

    fixed = "sha256:" + "e" * 64
    world.images[fixed] = dict(
        world.images[NEW_IMAGE],
        Id=fixed,
        RepoDigests=[f"git.splent.io/splent-io/demo@sha256:{fixed[-8:]}"],
    )
    world.versions[fixed] = world.versions[NEW_IMAGE]
    world.health_plan[fixed] = ["healthy"]
    world.registry[CHANNEL] = fixed

    assert deployer.check() == agent.SUCCESS
    assert running_web(world)["Image"] == fixed


@pytest.mark.parametrize(
    "plan, reason",
    [
        (["starting", "exited"], "stopped with exit code 1"),
        (["starting", "restarted"], "crashed and was restarted"),
        # Crashed and came back before the agent ever looked.
        (["restarted"], "crashed and was restarted"),
        (["starting"], "not ready after 120 seconds (/readyz answered 503)"),
    ],
)
def test_a_container_that_dies_or_never_gets_healthy_is_rolled_back(
    make, world, plan, reason
):
    world.health_plan[NEW_IMAGE] = plan
    deployer = make()

    assert deployer.check() == agent.ROLLED_BACK
    [entry] = deployer.store.history()
    assert reason in entry["reason"]
    assert running_web(world)["Id"] == WEB_ID


def test_the_timeout_is_the_configured_one(make, world, clock):
    world.health_plan[NEW_IMAGE] = ["starting"]
    start = clock.monotonic()
    make(AUTODEPLOY_HEALTH_TIMEOUT="60").check()
    # 60 s for the new container, then a few polls for the old one.
    assert 60 <= clock.monotonic() - start < 80


def test_a_failed_restore_is_reported_not_hidden(make, world):
    world.health_plan[NEW_IMAGE] = ["unhealthy"]
    world.restore_exit = 1
    deployer = make()

    assert deployer.check() == agent.ROLLBACK_FAILED
    [entry] = deployer.store.history()
    assert any("database restore failed" in p for p in entry["problems"])
    state = deployer.store.snapshot()
    assert state["status"] == agent.ERROR
    assert NEW_IMAGE in state["bad_images"]
    # The previous version is started anyway, so the site is not left down.
    assert running_web(world)["Id"] == WEB_ID


def test_a_container_that_cannot_be_created_leaves_the_site_untouched(make, world):
    world.create_error = Conflict("invalid mount config")
    deployer = make()

    assert deployer.check() == agent.FAILED
    web = running_web(world)
    assert web["Id"] == WEB_ID and web["State"]["Status"] == "running"
    assert ("stop", WEB_ID) not in world.calls
    assert not world.restore_scripts, "the database was never touched"
    state = deployer.store.snapshot()
    assert state["status"] == agent.HELD
    assert NEW_IMAGE in state["bad_images"]
    assert deployer.store.history()[0]["result"] == "failed"


# ── The backup is the gate ──────────────────────────────────────────────


@pytest.mark.parametrize(
    "chunks, exit_code",
    [
        ([(b"-- MariaDB dump\nCREATE TABLE t (id int);\n", None)], 0),  # cut short
        ([(None, b"Access denied for user 'root'")], 2),
    ],
)
def test_no_complete_backup_means_no_deploy(make, world, chunks, exit_code):
    world.dump_chunks = chunks
    world.dump_exit = exit_code
    deployer = make()

    assert deployer.check() == agent.ERROR
    assert not calls(world, "rename")
    assert not calls(world, "create")
    assert list(deployer.store.backups_dir.iterdir()) == []
    state = deployer.store.snapshot()
    assert "backup failed" in state["detail"]
    assert state["in_progress"] is None
    assert state["bad_images"] == [], "the image is not to blame"


# ── Window and pause ────────────────────────────────────────────────────


def test_outside_the_window_the_release_waits(make, world, clock):
    clock.set(12, 30)
    deployer = make(AUTODEPLOY_WINDOW="02:00-05:00")

    assert deployer.check() == agent.WAITING_FOR_WINDOW
    state = deployer.store.snapshot()
    assert state["pending_image"] == NEW_IMAGE
    assert not calls(world, "create")
    assert deployer.status()["in_window"] is False

    clock.set(2, 15)
    assert deployer.check() == agent.SUCCESS


def test_a_check_a_person_asked_for_does_not_wait_for_the_window(make, world, clock):
    """Check now is the decision the window stands in for."""
    clock.set(12, 30)
    deployer = make(AUTODEPLOY_WINDOW="02:00-05:00")
    assert deployer.check(ignore_window=True) == agent.SUCCESS


def test_the_scheduler_passes_check_now_to_the_next_check_only():
    seen = []

    class Recorder:
        def check(self, ignore_window=False):
            seen.append(ignore_window)
            if len(seen) == 2:
                scheduler.stop()
            return agent.UP_TO_DATE

    scheduler = agent.Scheduler(Recorder(), interval=3600)
    scheduler.trigger(ignore_window=True)
    scheduler._run()
    assert seen == [True, False] or seen == [True]


def test_a_window_may_wrap_past_midnight(make, world, clock):
    clock.set(23, 30)
    assert make(AUTODEPLOY_WINDOW="22:00-04:00").check() == agent.SUCCESS


def test_a_paused_agent_does_not_even_pull(make, world):
    deployer = make()
    deployer.pause()

    assert deployer.check() == agent.PAUSED
    assert world.calls == []
    assert deployer.status()["status"] == agent.PAUSED

    deployer.resume()
    assert deployer.status()["status"] == agent.IDLE
    assert deployer.check() == agent.SUCCESS


def test_pausing_during_a_deploy_does_not_interrupt_it(make, world):
    deployer = make()
    deployer._lock.acquire()
    try:
        deployer.pause()
        assert deployer.store.get("status") != agent.PAUSED
        assert deployer.check() == agent.BUSY
    finally:
        deployer._lock.release()
    assert deployer.store.get("paused") is True


# ── Things a person left behind, and restarts ───────────────────────────


def test_a_stray_previous_container_stops_the_agent(make, world):
    world.containers["stray"] = dict(
        world.containers[WEB_ID], Id="stray" + "0" * 59, Name=f"/{WEB}-previous"
    )
    deployer = make()

    assert deployer.check() == agent.ERROR
    assert "-previous exists" in deployer.store.get("detail")
    assert not calls(world, "pull")


def _interrupt_after_start(make, world):
    """Run a deploy up to the health wait, then lose the agent."""
    world.health_plan[NEW_IMAGE] = ["starting"]
    deployer = make()

    def crash(_container_id, **_kwargs):
        raise SystemExit("agent killed")

    deployer._wait_healthy = crash
    with pytest.raises(SystemExit):
        deployer.check()
    return deployer


def test_a_restart_during_the_health_wait_finishes_a_good_deploy(make, world):
    _interrupt_after_start(make, world)
    assert world.by_name(f"{WEB}-previous") is not None
    world.health_plan[NEW_IMAGE] = ["healthy"]
    new_id = running_web(world)["Id"]
    world.plans[new_id] = ["healthy"]

    restarted = make()
    assert restarted.check() == agent.SUCCESS
    assert world.by_name(f"{WEB}-previous") is None
    assert restarted.store.history()[0]["result"] == "success"


def test_a_restart_during_the_health_wait_rolls_back_a_bad_deploy(make, world):
    _interrupt_after_start(make, world)
    new_id = running_web(world)["Id"]
    world.plans[new_id] = ["unhealthy"]

    restarted = make()
    assert restarted.check() == agent.ROLLED_BACK
    assert running_web(world)["Id"] == WEB_ID
    assert world.restore_scripts, "the database is restored"
    assert restarted.store.get("in_progress") is None


def test_a_restart_before_the_new_container_ran_undoes_without_a_restore(
    make, world, tmp_path
):
    deployer = make()

    def crash(*_args, **_kwargs):
        raise SystemExit("agent killed")

    world.stop = crash
    with pytest.raises(SystemExit):
        deployer.check()
    assert world.by_name(f"{WEB}-previous") is not None

    del world.stop  # the fake's own method again
    restarted = make()
    assert restarted.check() == agent.RECOVERED
    web = running_web(world)
    assert web["Id"] == WEB_ID and web["State"]["Status"] == "running"
    assert len(world.containers) == 2
    assert not world.restore_scripts
    assert restarted.store.snapshot()["bad_images"] == []
    # And the next check deploys it properly.
    assert restarted.check() == agent.SUCCESS


# ── Status ──────────────────────────────────────────────────────────────


def test_status_reports_configuration_and_backups(make, world):
    deployer = make(AUTODEPLOY_WINDOW="02:00-05:00", AUTODEPLOY_INTERVAL="600")
    deployer.check()

    status = deployer.status()
    assert status["status"] == agent.IDLE
    assert status["image"] == CHANNEL
    assert status["window"] == "02:00-05:00"
    assert status["in_window"] is True
    assert status["interval"] == 600
    assert status["web_container"] == WEB
    assert status["db_container"] == DB
    assert status["running_versions"]["product_version"] == "1.4.0"
    assert len(status["backups"]) == 1
    assert "shared-secret" not in str(status)


def test_the_old_image_may_be_gone_once_the_channel_moves(make, world):
    """With the containerd image store, the pull that moves the channel tag
    removes the old image's record. Without the copy the agent keeps, the new
    container inherited the old image's PYTHON_VERSION and version label."""
    original_pull = world.pull

    def pull_and_forget_the_old_image(*args, **kwargs):
        result = original_pull(*args, **kwargs)
        world.images.pop(OLD_IMAGE, None)
        return result

    world.pull = pull_and_forget_the_old_image
    assert make().check() == agent.SUCCESS
    spec = world.created[0]
    assert "PYTHON_VERSION=3.13.1" in spec["Env"]
    assert "PYTHON_VERSION=3.13.0" not in spec["Env"]
    assert "org.opencontainers.image.version" not in spec["Labels"]


def test_the_deployed_image_is_remembered_for_the_next_deploy(make, world):
    deployer = make()
    assert deployer.check() == agent.SUCCESS
    assert deployer.store.get("running_image_config")["Id"] == NEW_IMAGE


# ── An immutable image ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    "image",
    [
        "git.splent.io/splent-io/demo:latest",
        "git.splent.io/splent-io/demo",
        "localhost:5000/demo",
    ],
)
def test_a_moving_tag_is_never_followed(world, tmp_path, clock, image):
    config = AgentConfig.from_env({**ENV, "SPLENT_IMAGE": image})
    deployer = agent.Deployer(world, config, StateStore(tmp_path), clock=clock)

    assert deployer.check() == agent.NOT_CONFIGURED
    assert world.calls == []
    assert any(":latest" in problem for problem in deployer.status()["problems"])


@pytest.mark.parametrize(
    "image",
    [
        CHANNEL,
        "git.splent.io/splent-io/demo:1.4.0",
        NEW_REF,
        "localhost:5000/demo:1.4.0",
    ],
)
def test_a_channel_a_version_or_a_digest_may_be_followed(image):
    assert AgentConfig.from_env({**ENV, "SPLENT_IMAGE": image}).configured


def test_an_image_the_registry_knows_no_digest_of_runs_by_its_id(make, world):
    world.images[NEW_IMAGE]["RepoDigests"] = []
    make().check()
    assert world.created[0]["Image"] == NEW_IMAGE


# ── Migrations, once ────────────────────────────────────────────────────


def test_the_migrations_run_once_in_a_job_of_the_new_image(make, world):
    make().check()

    [job] = world.migrations
    assert job["Name"] == f"/{WEB}-migrate"
    assert job["Image"] == NEW_IMAGE
    config = job["Config"]
    assert config["Cmd"] == ["sh", "-c", "splent db:upgrade"]
    assert config["User"] == "splent"
    # The web container's environment and mounts, so it reaches the same
    # database and files ...
    assert "SECRET_KEY=from-env-deploy" in config["Env"]
    assert job["HostConfig"]["Mounts"][0]["Source"] == "demo_web_deploy_uploads"
    # ... and nothing that would let it pass for the web container.
    assert config["Healthcheck"] == {"Test": ["NONE"]}
    assert not any(k.startswith("com.docker.compose.") for k in config["Labels"])
    assert job["HostConfig"]["PortBindings"] == {}
    assert job["HostConfig"]["RestartPolicy"] == {"Name": "no"}
    assert job["NetworkSettings"]["Networks"]["demo_network"]["Aliases"] is None
    assert world.by_name(f"{WEB}-migrate") is None


def _start_mode(spec):
    return [item for item in spec["Env"] if item.startswith("SPLENT_MIGRATE_ON_START=")]


def test_the_new_container_does_not_migrate_again_as_it_starts(make, world):
    make().check()

    assert _start_mode(world.created[0]) == ["SPLENT_MIGRATE_ON_START=off"]


@pytest.mark.parametrize("mode", ["check", "upgrade"])
def test_the_product_chooses_what_the_new_start_does(make, world, mode):
    make(AUTODEPLOY_WEB_MIGRATE_ON_START=mode).check()

    assert _start_mode(world.created[0]) == [f"SPLENT_MIGRATE_ON_START={mode}"]


def test_keep_leaves_the_containers_own_start_mode(make, world):
    make(AUTODEPLOY_WEB_MIGRATE_ON_START="keep").check()

    assert _start_mode(world.created[0]) == []


def test_without_a_migration_step_the_new_container_migrates_as_it_starts(make, world):
    make(AUTODEPLOY_MIGRATE_COMMAND="off").check()

    assert _start_mode(world.created[0]) == []


def test_a_failed_migration_is_rolled_back_with_the_database(make, world):
    world.migrate_exit = 1
    deployer = make()

    assert deployer.check() == agent.ROLLED_BACK

    assert running_web(world)["Id"] == WEB_ID
    new_starts = [c for c in calls(world, "start") if c[1] not in (WEB_ID,)]
    assert len(new_starts) == 1, "only the job ran, the new version never started"
    assert world.restore_scripts, "a failed migration is always undone"
    [entry] = deployer.store.history()
    assert entry["reason"] == "the migrations exited with code 1"
    assert entry["migration"]["exit_code"] == 1
    assert "CommandError" in entry["log_tail"]
    assert entry["database_restored"] is True
    assert entry["database_decision"] == "the migration did not finish"


def test_a_release_that_migrated_nothing_keeps_the_database(make, world):
    """Nothing to undo, and a restore would throw away what was written
    while the new version tried to start."""
    world.migration_changes_schema = False
    world.health_plan[NEW_IMAGE] = ["starting", "unhealthy"]
    deployer = make()

    assert deployer.check() == agent.ROLLED_BACK

    assert not world.restore_scripts
    [entry] = deployer.store.history()
    assert entry["database_restored"] is False
    assert entry["database_decision"] == (
        "the schema is the one the previous version ran on"
    )
    assert "the database stayed" in deployer.store.get("detail")
    assert running_web(world)["Id"] == WEB_ID


def test_a_schema_that_cannot_be_read_is_taken_as_changed(make, world):
    world.migration_changes_schema = False
    world.schema_exit = 1
    world.health_plan[NEW_IMAGE] = ["unhealthy"]
    deployer = make()
    deployer.check()
    assert world.restore_scripts
    assert deployer.store.history()[0]["database_decision"] == (
        "the schema could not be compared"
    )


def test_without_a_migration_step_the_database_always_goes_back(make, world):
    world.migration_changes_schema = False
    world.health_plan[NEW_IMAGE] = ["unhealthy"]
    deployer = make(AUTODEPLOY_MIGRATE_COMMAND="off")

    assert deployer.check() == agent.ROLLED_BACK
    assert world.migrations == []
    assert world.restore_scripts
    assert deployer.store.history()[0]["database_decision"] == (
        "the new container migrated as it started"
    )


def test_a_restart_during_the_migration_rolls_back_with_the_database(make, world):
    deployer = make()
    real_wait = deployer._wait_exit

    def crash(_container_id):
        raise SystemExit("agent killed")

    deployer._wait_exit = crash
    with pytest.raises(SystemExit):
        deployer.check()
    assert deployer.store.get("in_progress")["step"] == "migrate"
    deployer._wait_exit = real_wait

    restarted = make()
    assert restarted.check() == agent.ROLLED_BACK
    assert world.restore_scripts
    assert running_web(world)["Id"] == WEB_ID
    assert world.by_name(f"{WEB}-migrate") is None


# ── Ready is /readyz ────────────────────────────────────────────────────


def test_the_new_version_is_ready_when_readyz_says_so(make, world):
    world.health_plan[NEW_IMAGE] = ["healthy"]
    world.ready_plan[NEW_IMAGE] = [503, 503, 200]
    deployer = make()

    assert deployer.check() == agent.SUCCESS
    assert world.probes[-1] == f"http://{WEB}:5000/readyz"
    assert deployer.store.history()[0]["duration_seconds"] == 10.0


def test_a_healthy_container_that_is_never_ready_is_rolled_back(make, world):
    world.health_plan[NEW_IMAGE] = ["healthy"]
    world.ready_plan[NEW_IMAGE] = [503]
    deployer = make()

    assert deployer.check() == agent.ROLLED_BACK
    assert "(/readyz answered 503)" in deployer.store.history()[0]["reason"]


def test_an_image_without_readyz_falls_back_to_the_healthcheck(make, world):
    world.ready_plan[NEW_IMAGE] = [404]
    world.health_plan[NEW_IMAGE] = ["starting", "healthy"]
    assert make().check() == agent.SUCCESS


def test_the_probe_can_be_turned_off(make, world):
    world.ready_plan[NEW_IMAGE] = [503]
    assert make(AUTODEPLOY_READY_PATH="off").check() == agent.SUCCESS
    assert world.probes == []


# ── The off-host backup ─────────────────────────────────────────────────


def test_the_backup_feature_backs_up_off_the_host_first(make, world):
    world.versions[OLD_IMAGE]["features"].append(
        {"name": "splent_feature_backup", "version": "v0.1.0"}
    )
    deployer = make()

    assert deployer.check() == agent.SUCCESS

    tag = f"pre-deploy-{OLD_IMAGE[7:19]}"
    assert world.offsite_calls == [
        (WEB, ["splent", "feature:backup", "run", "--tag", tag], "splent")
    ]
    offsite = next(
        i
        for i, c in enumerate(world.calls)
        if c[0] == "exec" and c[2].startswith("splent feature:backup")
    )
    dump = next(i for i, c in enumerate(world.calls) if c[0] == "exec" and c[1] == DB)
    rename = world.calls.index(("rename", WEB_ID, f"{WEB}-previous"))
    assert offsite < dump < rename
    assert deployer.store.history()[0]["offsite_backup"].endswith(tag)


def test_a_product_without_the_backup_feature_skips_it(make, world):
    deployer = make()
    deployer.check()
    assert world.offsite_calls == []
    assert deployer.store.history()[0]["offsite_backup"] is None


def test_a_failed_off_host_backup_means_no_deploy(make, world):
    world.versions[OLD_IMAGE]["features"].append(
        {"name": "splent_feature_backup", "version": "v0.1.0"}
    )
    world.offsite_exit = 1
    deployer = make()

    assert deployer.check() == agent.ERROR
    assert not calls(world, "rename")
    assert "destination is not mounted" in deployer.store.get("detail")
    assert list(deployer.store.backups_dir.iterdir()) == []


def test_the_operator_may_name_the_backup_command(make, world):
    deployer = make(AUTODEPLOY_BACKUP_COMMAND="/usr/local/bin/backup --now")
    assert deployer.check() == agent.SUCCESS
    assert world.offsite_calls == [(WEB, ["/usr/local/bin/backup", "--now"], "splent")]


def test_the_off_host_backup_can_be_turned_off(make, world):
    world.versions[OLD_IMAGE]["features"].append(
        {"name": "splent_feature_backup", "version": "v0.1.0"}
    )
    make(AUTODEPLOY_BACKUP_COMMAND="off").check()
    assert world.offsite_calls == []
