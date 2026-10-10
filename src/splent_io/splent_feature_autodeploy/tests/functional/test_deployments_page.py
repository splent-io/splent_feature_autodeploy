"""The Deployments page: who may open it, what it shows for each state of
the agent, the CSRF protected actions, and a calm page when the agent is
missing.

These run in the small app of conftest.panel_app, with the agent's
transport replaced, so they need neither a product nor a database.
"""

import pytest
from flask_login import login_user

from splent_framework.services.service_locator import register_service
from splent_io.splent_feature_autodeploy.hooks import deployments_sidebar_item
from splent_io.splent_feature_autodeploy.services import (
    AgentBadResponse,
    AgentRefused,
    AgentUnreachable,
    AutodeployService,
)

URL = "/admin/deployments"
ACTIONS = ("check", "pause", "resume")


def page(client):
    response = client.get(URL)
    assert response.status_code == 200
    return response.get_data(as_text=True)


# ── Who may open it ──────────────────────────────────────────────────────


def test_anonymous_visitors_are_sent_to_sign_in(client_for, agent):
    response = client_for().get(URL)
    assert response.status_code == 302
    assert "/login" in response.location
    assert agent.calls == []


@pytest.mark.parametrize("role", ["staff", "user", "inactive_admin"])
def test_only_active_administrators_get_in(client_for, agent, role):
    assert client_for(role).get(URL).status_code == 403
    assert agent.calls == []


@pytest.mark.parametrize("role", ["staff", "user"])
@pytest.mark.parametrize("action", ACTIONS)
def test_the_actions_have_the_same_gate(panel_app, client_for, agent, role, action):
    panel_app.config["WTF_CSRF_ENABLED"] = False
    assert client_for(role).post(f"{URL}/{action}").status_code == 403
    assert client_for().post(f"{URL}/{action}").status_code == 302
    assert agent.calls == []


def test_the_sidebar_entry_is_for_administrators_only(panel_app, accounts):
    for role, shown in (
        ("admin", True),
        ("staff", False),
        ("user", False),
        ("inactive_admin", False),
    ):
        with panel_app.test_request_context("/"):
            login_user(accounts[role])
            html = deployments_sidebar_item()
        assert (f'href="{URL}"' in html) is shown, role
    with panel_app.test_request_context("/"):
        assert deployments_sidebar_item() == ""


def test_the_admin_page_carries_the_sidebar_entry(client_for):
    html = page(client_for("admin"))
    assert 'class="sidebar-item active"' in html
    assert f'href="{URL}"' in html


# ── What it shows ────────────────────────────────────────────────────────


def test_an_up_to_date_product(client_for, agent):
    html = page(client_for("admin"))

    assert 'data-autodeploy-state="idle"' in html
    assert "Up to date" in html
    assert "git.splent.io/splent-io/demo:stable" in html
    assert "bbbbbbbbbbbb" in html  # running image, short
    assert "1.4.0" in html
    assert "02:00-05:00 UTC" in html
    assert "2026-10-10 09:15 UTC" in html
    assert "checks every 5 minutes" in html
    assert "Check now" in html and ">Pause<" in html and ">Resume<" not in html
    assert 'http-equiv="refresh"' not in html
    assert ("GET", "/status") in agent.calls
    assert ("GET", "/history?limit=10") in agent.calls


def test_the_history(client_for):
    html = page(client_for("admin"))

    assert 'data-autodeploy-result="success"' in html
    assert "aaaaaaaaaaaa" in html and "bbbbbbbbbbbb" in html
    assert "Product 1.3.0 → 1.4.0" in html
    assert "splent_feature_events" in html and "v0.3.0 → v0.4.0" in html
    assert "Deployed" in html
    assert "2 min 10 s" in html
    assert "2026-10-10 03:02 UTC" in html


def test_a_rolled_back_deploy_is_flagged_with_its_log_tail(client_for, agent, payloads):
    rolled_back = payloads["rolled_back"]
    agent.responses[("GET", "/history")] = {
        "entries": [rolled_back, *payloads["history"]]
    }
    agent.responses[("GET", "/status")] = {
        **payloads["status"],
        "status": "held",
        "pending_image": rolled_back["to_image"],
        "last_deploy": {"result": "rolled_back"},
        "detail": "cccccccccccc failed and was rolled back",
    }
    html = page(client_for("admin"))

    assert 'data-autodeploy-warning="rolled-back"' in html
    assert "Holding a failed release" in html
    assert 'data-autodeploy-result="rolled_back"' in html
    assert "Rolled back" in html
    assert "the healthcheck reports it unhealthy" in html
    assert "<details" in html and "Last log lines of the new version" in html
    # The log is shown as text, never as markup.
    assert "&lt;b&gt;x&lt;/b&gt;" in html
    assert "<b>x</b>" not in html
    assert "cccccccccccc" in html  # the newest release, refused


@pytest.mark.parametrize(
    "state, label",
    [
        ("idle", "Up to date"),
        ("waiting_for_window", "Waiting for the update window"),
        ("deploying", "Deploying"),
        ("rolling_back", "Rolling back"),
        ("paused", "Paused"),
        ("held", "Holding a failed release"),
        ("error", "Needs attention"),
        ("not_configured", "Not configured"),
    ],
)
def test_every_state_has_its_own_message(client_for, agent, payloads, state, label):
    agent.responses[("GET", "/status")] = {
        **payloads["status"],
        "status": state,
        "paused": state == "paused",
        "problems": ["AUTODEPLOY_DB_CONTAINER is not set"]
        if state == "not_configured"
        else [],
    }
    html = page(client_for("admin"))

    assert f'data-autodeploy-state="{state}"' in html
    assert label in html
    refreshing = state in ("deploying", "rolling_back")
    assert ('http-equiv="refresh"' in html) is refreshing
    if state == "paused":
        assert ">Resume<" in html and ">Pause<" not in html
    if state == "not_configured":
        assert "AUTODEPLOY_DB_CONTAINER is not set" in html


def test_no_history_yet(client_for, agent):
    agent.responses[("GET", "/history")] = {"entries": []}
    assert "No deploys yet" in page(client_for("admin"))


def test_how_to_restore_by_hand_names_the_real_containers(client_for):
    html = page(client_for("admin"))
    assert "Restoring a backup by hand" in html
    assert "docker cp demo_autodeploy:/data/backups/" in html
    assert "docker stop demo_web_deploy" in html
    assert "docker exec demo_db_deploy" in html
    assert "20261010T030000Z-aaaaaaaaaaaa.sql.gz" in html


# ── When the agent cannot answer ─────────────────────────────────────────


@pytest.mark.parametrize(
    "error, text",
    [
        (
            AgentUnreachable(
                "http://demo_autodeploy:8080 did not answer (Connection refused)"
            ),
            "cannot be reached right now",
        ),
        (
            AgentRefused("the agent refused the shared secret"),
            "did not accept this page",
        ),
        (AgentBadResponse("the agent answered HTTP 500"), "cannot read"),
    ],
)
def test_an_agent_that_cannot_answer_gets_a_calm_page(client_for, agent, error, text):
    agent.error = error
    html = page(client_for("admin"))

    assert f'data-autodeploy-connection="{error.reason}"' in html
    assert text in html
    assert str(error) in html
    assert "Check now" not in html


def test_development_without_an_agent(panel_app, client_for):
    """The real client, with the secret still the template placeholder."""
    register_service(panel_app, "AutodeployService", AutodeployService)
    panel_app.config.update(AUTODEPLOY_SECRET="<SET>", AUTODEPLOY_IMAGE="")
    html = page(client_for("admin"))

    assert 'data-autodeploy-connection="not_configured"' in html
    assert "not set up in this environment" in html
    assert "git.splent.io/splent-io/my_product:stable" in html


def test_an_unreachable_agent_shows_what_it_would_follow(panel_app, client_for, agent):
    agent.error = AgentUnreachable("no route")
    panel_app.config.update(
        AUTODEPLOY_IMAGE="git.splent.io/splent-io/demo:stable",
        AUTODEPLOY_WINDOW="02:00-05:00",
    )
    html = page(client_for("admin"))
    assert "git.splent.io/splent-io/demo:stable" in html
    assert "02:00-05:00 UTC" in html
    assert "http://demo_autodeploy:8080" in html


# ── The actions ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "action, flashed",
    [
        ("check", "looking for a new release now"),
        ("pause", "Automatic updates are paused"),
        ("resume", "Automatic updates are back on"),
    ],
)
def test_actions_with_a_valid_token(client_for, agent, csrf_token, action, flashed):
    client = client_for("admin")
    token = csrf_token(client.get(URL).data)

    response = client.post(f"{URL}/{action}", data={"csrf_token": token})
    assert response.status_code == 302
    assert response.location.endswith(URL)
    assert ("POST", f"/{action}") in agent.calls
    assert flashed in page(client)


@pytest.mark.parametrize("action", ACTIONS)
def test_actions_without_a_token_are_refused(client_for, agent, action):
    client = client_for("admin")
    response = client.post(f"{URL}/{action}")
    assert response.status_code == 400
    assert not [call for call in agent.calls if call[0] == "POST"]


def test_an_action_the_agent_cannot_take_is_explained(client_for, agent, csrf_token):
    client = client_for("admin")
    token = csrf_token(client.get(URL).data)
    agent.error = AgentUnreachable("no route")

    response = client.post(
        f"{URL}/pause", data={"csrf_token": token}, follow_redirects=True
    )
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "alert-warning" in html
    assert "cannot be reached right now. Try again later." in html


# ── In Spanish ───────────────────────────────────────────────────────────


def test_the_page_speaks_spanish(panel_app, client_for, agent, payloads):
    agent.responses[("GET", "/history")] = {
        "entries": [payloads["rolled_back"], *payloads["history"]]
    }
    panel_app.config["TEST_LOCALE"] = "es"
    html = page(client_for("admin"))

    assert "Despliegues" in html
    assert "Al día" in html
    assert "Comprobar ahora" in html
    assert "Revertido" in html
    assert "Restaurar una copia de seguridad a mano" in html
    assert "comprueba cada 5 minutos" in html
    assert "2 min 10 s" in html
    assert "Deployments" not in html
