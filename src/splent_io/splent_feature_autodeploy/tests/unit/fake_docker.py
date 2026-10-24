"""A fake of the slice of docker-py's low level APIClient the agent uses.

It keeps images, a registry, containers and execs in memory, records every
call, and lets a test script what the new web container's healthcheck says
on each inspect, what /readyz answers, what the dump prints, how the
migration job and the restore end, and what the schema looks like.
"""

from __future__ import annotations

import copy
import inspect
import io
import json
import tarfile
from datetime import datetime, timedelta, timezone

try:  # the agent's image has it; a web-side test run may not
    import docker as docker_sdk
except ImportError:  # pragma: no cover - depends on the environment
    docker_sdk = None

#: The docker-py APIClient methods the agent calls. With docker-py
#: installed every call to the fake is checked against the real signature,
#: so a keyword docker-py does not take fails here instead of in production.
API_METHODS = frozenset(
    {
        "pull",
        "inspect_image",
        "inspect_container",
        "rename",
        "create_container_from_config",
        "connect_container_to_network",
        "start",
        "stop",
        "remove_container",
        "logs",
        "exec_create",
        "exec_start",
        "exec_inspect",
        "put_archive",
    }
)

OLD_IMAGE = "sha256:" + "a" * 64
NEW_IMAGE = "sha256:" + "b" * 64
CHANNEL = "git.splent.io/splent-io/demo:stable"
WEB = "demo_web_deploy"
DB = "demo_db_deploy"
WEB_ID = "c0ffee" + "0" * 58
DB_ID = "dbdbdb" + "0" * 58

DUMP_OK = [
    (b"-- MariaDB dump 10.19  Distrib 11.4.3-MariaDB\n", None),
    (b"CREATE TABLE `user` (`id` int);\n", b"mariadb-dump: warning\n"),
    (b"-- Dump completed on 2026-10-10  3:00:01\n", None),
]

HEALTHCHECK = {
    "Test": ["CMD", "python3", "-c", "probe"],
    "Interval": 30_000_000_000,
    "Timeout": 5_000_000_000,
    "Retries": 3,
    "StartPeriod": 180_000_000_000,
}


class NotFound(Exception):
    status_code = 404


class Conflict(Exception):
    status_code = 409


class FakeClock:
    """Wall clock and monotonic clock that only move when told to."""

    def __init__(self, start=datetime(2026, 10, 10, 3, 0, 0, tzinfo=timezone.utc)):
        self.now = start
        self.mono = 1000.0

    def __call__(self):
        return self.now

    def monotonic(self):
        return self.mono

    def sleep(self, seconds):
        self.mono += seconds
        self.now += timedelta(seconds=seconds)

    def set(self, hour, minute=0):
        self.now = self.now.replace(hour=hour, minute=minute)


def image_doc(image_id, env, version_label, cmd=("python3",)):
    return {
        "Id": image_id,
        "RepoTags": [CHANNEL],
        "RepoDigests": [f"git.splent.io/splent-io/demo@sha256:{image_id[-8:]}"],
        "Config": {
            "Env": list(env),
            "Cmd": list(cmd),
            "Entrypoint": None,
            "WorkingDir": "/workspace",
            "User": "",
            "Labels": {"org.opencontainers.image.version": version_label},
            "ExposedPorts": {"5000/tcp": {}},
            "Volumes": None,
        },
    }


def web_container_doc(image_id=OLD_IMAGE):
    return {
        "Id": WEB_ID,
        "Name": f"/{WEB}",
        "Image": image_id,
        "Config": {
            "Hostname": WEB_ID[:12],
            "Image": CHANNEL,
            "Env": [
                "PATH=/usr/local/bin:/usr/bin",
                "PYTHON_VERSION=3.13.0",
                "SECRET_KEY=from-env-deploy",
                "SPLENT_APP=demo",
            ],
            "Cmd": [
                "bash",
                "-c",
                "bash /workspace/demo/entrypoints/entrypoint.prod.sh",
            ],
            "Entrypoint": None,
            "WorkingDir": "/workspace",
            "User": "",
            "Labels": {
                "com.docker.compose.project": "demo_deploy",
                "com.docker.compose.service": WEB,
                "com.docker.compose.image": image_id,
                "org.opencontainers.image.version": "1.3.0",
            },
            "Healthcheck": dict(HEALTHCHECK),
            "ExposedPorts": {"5000/tcp": {}},
            "Volumes": None,
            "MacAddress": "",
        },
        "HostConfig": {
            "Binds": [
                "/srv/demo/docker/.env.deploy:/workspace/demo/docker/.env.deploy:ro"
            ],
            "Mounts": [
                {
                    "Type": "volume",
                    "Source": "demo_web_deploy_uploads",
                    "Target": "/workspace/demo/uploads",
                }
            ],
            "PortBindings": {"5000/tcp": [{"HostIp": "127.0.0.1", "HostPort": "5123"}]},
            "RestartPolicy": {"Name": "unless-stopped", "MaximumRetryCount": 0},
            "NetworkMode": "demo_network",
        },
        "NetworkSettings": {
            "Networks": {
                "demo_network": {
                    "Aliases": [WEB, "web", WEB_ID[:12]],
                    "NetworkID": "net1",
                },
                "monitoring": {"Aliases": ["demo-web"], "NetworkID": "net2"},
            }
        },
        "State": {"Status": "running", "Health": {"Status": "healthy"}},
        "RestartCount": 0,
    }


def db_container_doc():
    return {
        "Id": DB_ID,
        "Name": f"/{DB}",
        "Image": "sha256:" + "d" * 64,
        "Config": {
            "Image": "mariadb:11.4",
            "Env": ["MARIADB_ROOT_PASSWORD=never-seen"],
        },
        "HostConfig": {},
        "NetworkSettings": {"Networks": {}},
        "State": {"Status": "running", "Health": {"Status": "healthy"}},
        "RestartCount": 0,
    }


def versions_doc(product_version, features):
    return {
        "cli": "1.28.2",
        "framework": "1.18.0",
        "python": "3.13.1",
        "compatible": True,
        "product": {"name": "demo", "version": product_version, "found": True},
        "features": [
            {
                "name": name,
                "version": version,
                "location": "cache",
                "ref": f"splent_io/{name}@{version}",
            }
            for name, version in features.items()
        ],
        "warning": None,
        "fingerprint": "abcd1234",
    }


class FakeDockerAPI:
    def __getattribute__(self, name):
        attr = object.__getattribute__(self, name)
        client = getattr(docker_sdk, "APIClient", None)
        if client is None or name not in API_METHODS or not callable(attr):
            return attr
        real = inspect.signature(getattr(client, name))

        def checked(*args, **kwargs):
            real.bind(None, *args, **kwargs)  # TypeError on a wrong call
            return attr(*args, **kwargs)

        return checked

    def __init__(self):
        self.images: dict[str, dict] = {}
        self.tags: dict[str, str] = {}
        self.registry: dict[str, str] = {}
        self.containers: dict[str, dict] = {}
        self.plans: dict[str, list] = {}
        self.calls: list = []
        self.execs: dict[str, dict] = {}
        self.archives: list = []
        self.created: list[dict] = []
        self.connected: list = []
        self.restore_scripts: list[str] = []
        self._seq = 0

        self.pull_error: Exception | None = None
        self.create_error: Exception | None = None
        self.dump_chunks = list(DUMP_OK)
        self.dump_exit = 0
        self.restore_exit = 0
        #: The schema the fingerprint script prints. A migration job moves
        #: it on unless told it changes nothing; a restore puts it back.
        self.schema = 1
        self.schema_exit = 0
        self.migration_changes_schema = True
        self.migrate_exit = 0
        self.migrations: list[dict] = []
        #: The backup feature's command, run in the web container.
        self.offsite_exit = 0
        self.offsite_calls: list[tuple] = []
        #: What /readyz answers, per image, call after call (the last one
        #: sticks). Without a plan it answers 200 when the container's
        #: healthcheck says healthy, 503 while it does not.
        self.ready_plan: dict[str, list] = {}
        self.probes: list[str] = []
        self.versions: dict[str, dict] = {}
        #: What the healthcheck of a container started from an image says
        #: on each inspect: "starting", "healthy", "unhealthy", or "exited"
        #: and "restarted" for a crash. The last value sticks.
        self.health_plan: dict[str, list[str]] = {}
        self.logs_text = (
            "Running migrations...\n"
            "alembic.util.exc.CommandError: Can't locate revision identified by 'x'\n"
        )

    # ── Building the world ─────────────────────────────────────────────

    def standard_world(self):
        """A product running OLD_IMAGE, a channel that serves NEW_IMAGE."""
        self.images[OLD_IMAGE] = image_doc(
            OLD_IMAGE,
            ["PATH=/usr/local/bin:/usr/bin", "PYTHON_VERSION=3.13.0"],
            "1.3.0",
        )
        self.images[NEW_IMAGE] = image_doc(
            NEW_IMAGE,
            ["PATH=/usr/local/bin:/usr/bin", "PYTHON_VERSION=3.13.1"],
            "1.4.0",
        )
        self.tags[CHANNEL] = OLD_IMAGE
        self.registry[CHANNEL] = NEW_IMAGE
        self.containers[WEB_ID] = web_container_doc(OLD_IMAGE)
        self.containers[DB_ID] = db_container_doc()
        self.versions[OLD_IMAGE] = versions_doc(
            "1.3.0",
            {"splent_feature_auth": "v1.19.0", "splent_feature_events": "v0.3.0"},
        )
        self.versions[NEW_IMAGE] = versions_doc(
            "1.4.0",
            {
                "splent_feature_auth": "v1.19.1",
                "splent_feature_events": "v0.3.0",
                "splent_feature_autodeploy": "v0.1.0",
            },
        )
        self.health_plan[NEW_IMAGE] = ["starting", "starting", "healthy"]
        self.health_plan[OLD_IMAGE] = ["starting", "healthy"]
        return self

    def probe(self, url):
        """The Deployer's readiness probe, answered by the container that
        has the name in the URL."""
        self.probes.append(url)
        name = url.split("//", 1)[1].split(":", 1)[0]
        attrs = self.by_name(name)
        if attrs is None or attrs["State"].get("Status") != "running":
            return None
        plan = self.ready_plan.get(attrs["Image"])
        if plan:
            return plan.pop(0) if len(plan) > 1 else plan[0]
        health = (attrs["State"].get("Health") or {}).get("Status")
        return 200 if health in ("healthy", None) else 503

    def by_name(self, name):
        for attrs in self.containers.values():
            if attrs["Name"].lstrip("/") == name:
                return attrs
        return None

    def _resolve(self, ref):
        if ref in self.containers:
            return self.containers[ref]
        for attrs in self.containers.values():
            if attrs["Name"].lstrip("/") == ref or attrs["Id"].startswith(ref):
                return attrs
        raise NotFound(f"No such container: {ref}")

    def _next_id(self, prefix):
        self._seq += 1
        return f"{prefix}{self._seq:04d}".ljust(64, "0")

    def _advance(self, attrs):
        plan = self.plans.get(attrs["Id"])
        if not plan or attrs["State"].get("Status") != "running":
            return
        step = plan.pop(0) if len(plan) > 1 else plan[0]
        if step == "exited":
            attrs["State"] = {"Status": "exited", "ExitCode": 1}
        elif step == "restarted":
            attrs["RestartCount"] = attrs.get("RestartCount", 0) + 1
            attrs["State"]["Health"] = {"Status": "starting"}
        elif step == "none":
            attrs["State"].pop("Health", None)
        else:
            attrs["State"]["Health"] = {"Status": step}

    # ── docker-py surface ──────────────────────────────────────────────

    def pull(self, ref, tag=None, stream=False, decode=False, auth_config=None):
        self.calls.append(("pull", ref, auth_config))
        if self.pull_error is not None:
            raise self.pull_error
        if ref not in self.registry:
            raise NotFound(f"manifest for {ref} not found")
        self.tags[ref] = self.registry[ref]
        return iter(
            [{"status": "Pulling from splent-io/demo"}, {"status": "Digest: sha256:x"}]
        )

    def _image_id(self, ref):
        """What a tag, a digest reference or an id names."""
        if ref in self.tags:
            return self.tags[ref]
        for image_id, doc in self.images.items():
            if ref in (doc.get("RepoDigests") or []):
                return image_id
        return ref

    def inspect_image(self, ref):
        image_id = self._image_id(ref)
        if image_id not in self.images:
            raise NotFound(f"No such image: {ref}")
        return copy.deepcopy(self.images[image_id])

    def inspect_container(self, ref):
        attrs = self._resolve(ref)
        self._advance(attrs)
        return copy.deepcopy(attrs)

    def rename(self, container, name):
        self.calls.append(("rename", container, name))
        attrs = self._resolve(container)
        other = self.by_name(name)
        if other is not None and other is not attrs:
            raise Conflict(f"The name {name} is in use")
        attrs["Name"] = f"/{name}"

    def create_container_from_config(self, config, name=None, platform=None):
        self.calls.append(("create", name))
        if self.create_error is not None:
            raise self.create_error
        if self.by_name(name) is not None:
            raise Conflict(f"The name {name} is in use")
        spec = copy.deepcopy(config)
        self.created.append(copy.deepcopy(config))
        image_id = self._image_id(spec["Image"])
        container_id = self._next_id("new")
        networks = {
            net: dict(endpoint, NetworkID=net)
            for net, endpoint in (
                (spec.get("NetworkingConfig") or {}).get("EndpointsConfig") or {}
            ).items()
        }
        host_config = spec.pop("HostConfig", {})
        spec.pop("NetworkingConfig", None)
        self.containers[container_id] = {
            "Id": container_id,
            "Name": f"/{name}",
            "Image": image_id,
            "Config": spec,
            "HostConfig": host_config,
            "NetworkSettings": {"Networks": networks},
            "State": {"Status": "created"},
            "RestartCount": 0,
        }
        return {"Id": container_id, "Warnings": []}

    def connect_container_to_network(self, container, net_id, **kwargs):
        self.calls.append(("connect", container, net_id))
        self.connected.append((container, net_id, kwargs))
        attrs = self._resolve(container)
        attrs["NetworkSettings"]["Networks"][net_id] = {
            "Aliases": kwargs.get("aliases")
        }

    def start(self, container):
        self.calls.append(("start", container))
        attrs = self._resolve(container)
        if attrs["Name"].endswith("-migrate"):
            # The job runs to its end at once.
            self.migrations.append(copy.deepcopy(attrs))
            if self.migration_changes_schema:
                self.schema += 1
            attrs["State"] = {"Status": "exited", "ExitCode": self.migrate_exit}
            return
        attrs["State"] = {"Status": "running"}
        if (
            attrs["Config"].get("Healthcheck") is not None
            or attrs["Image"] in self.health_plan
        ):
            attrs["State"]["Health"] = {"Status": "starting"}
        self.plans[attrs["Id"]] = list(
            self.health_plan.get(attrs["Image"], ["healthy"])
        )

    def stop(self, container, timeout=None):
        self.calls.append(("stop", container))
        attrs = self._resolve(container)
        attrs["State"] = {"Status": "exited", "ExitCode": 0}

    def remove_container(self, container, force=False):
        self.calls.append(("remove", container))
        attrs = self._resolve(container)
        del self.containers[attrs["Id"]]

    def logs(self, container, stdout=True, stderr=True, tail=None):
        self.calls.append(("logs", container, tail))
        return self.logs_text.encode()

    def exec_create(self, container, cmd, stdout=True, stderr=True, **kwargs):
        attrs = self._resolve(container)
        exec_id = self._next_id("exec")
        self.execs[exec_id] = {
            "container": attrs["Id"],
            "cmd": list(cmd),
            "exit": None,
            "user": kwargs.get("user", ""),
        }
        self.calls.append(("exec", attrs["Name"].lstrip("/"), " ".join(cmd)[:40]))
        return {"Id": exec_id}

    def exec_start(self, exec_id, stream=False, demux=False, **kwargs):
        record = self.execs[exec_id]
        cmd = record["cmd"]
        attrs = self.containers[record["container"]]
        if cmd[:2] == ["splent", "version"]:
            data = self.versions.get(attrs["Image"])
            if data is None or attrs["State"].get("Status") != "running":
                record["exit"] = 127
                return (None, b"splent: command not found")
            record["exit"] = 0
            return (b"some log line\n" + json.dumps(data).encode(), None)
        if cmd[:2] == ["splent", "feature:backup"] or cmd[0].startswith("/usr/local"):
            self.offsite_calls.append(
                (attrs["Name"].lstrip("/"), list(cmd), record["user"])
            )
            record["exit"] = self.offsite_exit
            if self.offsite_exit:
                return iter([(None, b"BackupError: the destination is not mounted\n")])
            return iter([(b"  backed up 20261010T030000Z-pre-deploy\n", None)])
        script = cmd[-1]
        if "information_schema.COLUMNS" in script:
            record["exit"] = self.schema_exit
            return (f"schema {self.schema}".encode(), b"")
        if "mariadb-dump" in script:
            record["exit"] = self.dump_exit
            return iter(self.dump_chunks)
        if "gunzip" in script:
            self.restore_scripts.append(script)
            record["exit"] = self.restore_exit
            if self.restore_exit == 0:
                self.schema = 1
            return (
                b"",
                b"" if self.restore_exit == 0 else b"ERROR 1064 (42000) at line 2",
            )
        record["exit"] = 0
        return (b"", b"")

    def exec_inspect(self, exec_id):
        return {"ExitCode": self.execs[exec_id]["exit"], "Running": False}

    def put_archive(self, container, path, data):
        payload = data.read() if hasattr(data, "read") else data
        attrs = self._resolve(container)
        with tarfile.open(fileobj=io.BytesIO(payload)) as tar:
            names = tar.getnames()
        self.archives.append((attrs["Name"].lstrip("/"), path, names, payload))
        return True
