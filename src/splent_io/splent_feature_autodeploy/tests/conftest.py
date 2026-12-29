"""Fixtures for splent_feature_autodeploy.

Two kinds of test live here, and neither needs a running product, a
database or Docker:

* the agent (docker/autodeploy_agent) against a fake Docker Engine
  (unit/fake_docker.py);
* the web side (the Deployments page, the sidebar entry, the commands) in a
  small Flask app that loads only this feature's blueprint, with the agent's
  transport replaced.

The framework's fixtures are re-exported as in every feature, for a test
that wants the whole product app.
"""

import copy
import importlib
import re
import sys
from pathlib import Path

FEATURE_ROOT = Path(__file__).resolve().parents[4]
AGENT_DIR = FEATURE_ROOT / "docker"
TRANSLATIONS_DIR = Path(__file__).resolve().parents[1] / "translations"


def _importable(module: str) -> bool:
    try:
        importlib.import_module(module)
    except ImportError:
        return False
    return True


# The agent is not a Python package of the feature (it is copied into its
# own image), so its directory goes on the path for its tests. From a bare
# checkout (pytest run in the feature directory, nothing installed) the
# feature and the admin feature it imports are put there too.
if AGENT_DIR.is_dir() and str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))
if not _importable("splent_io.splent_feature_autodeploy"):
    sys.path.insert(0, str(FEATURE_ROOT / "src"))
if not _importable("splent_io.splent_feature_admin"):
    for candidate in (
        FEATURE_ROOT.parent / "splent_feature_admin" / "src",
        *sorted(
            (FEATURE_ROOT.parent / ".splent_cache" / "features" / "splent_io").glob(
                "splent_feature_admin@*/src"
            ),
            reverse=True,
        ),
    ):
        if candidate.is_dir():
            sys.path.insert(0, str(candidate))
            break
importlib.invalidate_caches()

from splent_framework.fixtures.fixtures import *  # noqa: E402,F401,F403

import pytest  # noqa: E402

from splent_io.splent_feature_autodeploy.services import (  # noqa: E402
    AgentError,
    AutodeployService,
)

# ── The web side ─────────────────────────────────────────────────────────

BASE_TEMPLATE = """<!doctype html>
<html lang="en">
<head><title>{% block title %}{% endblock %}</title>{% block head %}{% endblock %}</head>
<body>
<ul class="sidebar">{{ sidebar() }}</ul>
{% block breadcrumb %}{% endblock %}
<main>{% block content %}{% endblock %}</main>
</body>
</html>
"""

STATUS = {
    "agent_version": "0.1.0",
    "status": "idle",
    "detail": "",
    "busy": False,
    "configured": True,
    "problems": [],
    "paused": False,
    "image": "git.splent.io/splent-io/demo:stable",
    "web_container": "demo_web_deploy",
    "db_container": "demo_db_deploy",
    "window": "02:00-05:00",
    "in_window": False,
    "interval": 300,
    "health_timeout": 600,
    "keep_backups": 5,
    "last_check": "2026-10-10T09:15:00Z",
    "running_image": "sha256:" + "b" * 64,
    "running_versions": {
        "product_version": "1.4.0",
        "framework": "1.18.0",
        "features": {},
    },
    "pending_image": None,
    "bad_images": [],
    "in_progress": None,
    "last_deploy": {"result": "success", "finished_at": "2026-10-10T03:02:10Z"},
    "backups": ["20261010T030000Z-aaaaaaaaaaaa.sql.gz"],
    "now": "2026-10-10T09:16:00Z",
}

HISTORY = [
    {
        "started_at": "2026-10-10T03:00:00Z",
        "finished_at": "2026-10-10T03:02:10Z",
        "duration_seconds": 130.4,
        "result": "success",
        "from_image": "sha256:" + "a" * 64,
        "to_image": "sha256:" + "b" * 64,
        "from_ref": "git.splent.io/splent-io/demo:stable",
        "to_ref": "git.splent.io/splent-io/demo:stable",
        "product_version_from": "1.3.0",
        "product_version_to": "1.4.0",
        "framework_from": "1.18.0",
        "framework_to": "1.18.0",
        "features_changed": [
            {"name": "splent_feature_events", "from": "v0.3.0", "to": "v0.4.0"}
        ],
        "backup": "20261010T030000Z-aaaaaaaaaaaa.sql.gz",
        "reason": "",
        "problems": [],
        "log_tail": "",
    }
]

ROLLED_BACK = {
    **HISTORY[0],
    "finished_at": "2026-10-11T03:11:00Z",
    "result": "rolled_back",
    "from_image": "sha256:" + "b" * 64,
    "to_image": "sha256:" + "c" * 64,
    "product_version_to": None,
    "features_changed": [],
    "reason": "the healthcheck reports it unhealthy",
    "log_tail": "alembic.util.exc.CommandError: Can't locate revision <b>x</b>",
}


class FakeAgent(AutodeployService):
    """The real client with its transport replaced: answers come from the
    class attributes a test sets, and every call is recorded."""

    responses: dict = {}
    error: AgentError | None = None
    calls: list = []

    def _call(self, method, path):
        type(self).calls.append((method, path))
        if type(self).error is not None:
            raise type(self).error
        for (want_method, prefix), payload in type(self).responses.items():
            if method == want_method and path.startswith(prefix):
                return copy.deepcopy(payload)
        return {}


@pytest.fixture
def agent():
    FakeAgent.responses = {
        ("GET", "/status"): STATUS,
        ("GET", "/history"): {"entries": HISTORY},
        ("POST", "/check"): {"accepted": True},
        ("POST", "/pause"): {**STATUS, "paused": True, "status": "paused"},
        ("POST", "/resume"): STATUS,
    }
    FakeAgent.error = None
    FakeAgent.calls = []
    return FakeAgent


class _Account:
    def __init__(self, user_id, role, active=True):
        self.id = user_id
        self.role = role
        self.active = active
        self.is_authenticated = True
        self.is_active = active
        self.is_anonymous = False
        self.email = f"{role}@example.com"

    def get_id(self):
        return str(self.id)


ACCOUNTS = {
    "1": _Account(1, "admin"),
    "2": _Account(2, "staff"),
    "3": _Account(3, "user"),
    "4": _Account(4, "admin", active=False),
}


@pytest.fixture
def payloads():
    """Copies of what the fake agent answers, for a test to vary."""
    return copy.deepcopy(
        {"status": STATUS, "history": HISTORY, "rolled_back": ROLLED_BACK}
    )


@pytest.fixture
def accounts():
    """The signed-in accounts panel_app knows, by role."""
    return {
        "admin": ACCOUNTS["1"],
        "staff": ACCOUNTS["2"],
        "user": ACCOUNTS["3"],
        "inactive_admin": ACCOUNTS["4"],
    }


@pytest.fixture
def panel_app(agent):
    """A Flask app with this feature's blueprint, Babel, Flask-Login and
    CSRF, and FakeAgent registered as AutodeployService."""
    from flask import Flask
    from flask_babel import Babel
    from flask_login import LoginManager
    from flask_wtf.csrf import CSRFProtect
    from jinja2 import ChoiceLoader, DictLoader
    from markupsafe import Markup

    from splent_framework.icons import icon
    from splent_framework.ui.parts import flashes
    from splent_framework.layout.shells import shell
    from splent_framework.services.service_locator import register_service
    from splent_io.splent_feature_autodeploy import autodeploy_bp, init_feature
    from splent_io.splent_feature_autodeploy import routes  # noqa: F401
    from splent_io.splent_feature_autodeploy.config import inject_config
    from splent_io.splent_feature_autodeploy.hooks import deployments_sidebar_item

    app = Flask("autodeploy_test")
    inject_config(app)
    app.config.update(
        SECRET_KEY="test-secret-key",
        TESTING=True,
        WTF_CSRF_ENABLED=True,
        AUTODEPLOY_URL="http://demo_autodeploy:8080",
        AUTODEPLOY_SECRET="shared-secret",
        BABEL_DEFAULT_LOCALE="en",
        BABEL_TRANSLATION_DIRECTORIES=str(TRANSLATIONS_DIR),
        TEST_LOCALE="en",
    )
    app.jinja_loader = ChoiceLoader(
        [DictLoader({"base_template.html": BASE_TEMPLATE}), app.jinja_loader]
    )
    Babel(app, locale_selector=lambda: app.config["TEST_LOCALE"])
    CSRFProtect(app)

    login = LoginManager(app)
    login.login_view = "login"
    login.user_loader(ACCOUNTS.get)

    @app.route("/login")
    def login():
        return "login page"

    # Only this feature's entry: other features' hooks may be registered in
    # the same process and need endpoints this app does not have.
    app.jinja_env.globals["sidebar"] = lambda: Markup(deployments_sidebar_item())
    # The page extends shell('app'), which resolves to the base template
    # above, as the framework's Jinja setup does in a product.
    app.jinja_env.globals["shell"] = shell
    # The entry's icon, as the framework's Jinja setup gives it.
    app.jinja_env.globals["icon"] = icon
    app.jinja_env.globals["flashes"] = flashes

    init_feature(app)
    register_service(app, "AutodeployService", agent)
    app.register_blueprint(autodeploy_bp)
    return app


@pytest.fixture
def client_for(panel_app):
    """A test client signed in as the account of the given role."""

    def make(role=None):
        client = panel_app.test_client()
        ids = {"admin": "1", "staff": "2", "user": "3", "inactive_admin": "4"}
        if role is not None:
            with client.session_transaction() as session:
                session["_user_id"] = ids[role]
                session["_fresh"] = True
        return client

    return make


@pytest.fixture
def csrf_token():
    def extract(html: bytes) -> str:
        match = re.search(rb'name="csrf_token" type="hidden" value="([^"]+)"', html)
        assert match, "the page carries no CSRF token"
        return match.group(1).decode()

    return extract
