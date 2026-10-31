"""The Deployments page, inside the admin panel.

Administrators only, with the admin feature's own gate (its ADMIN_ROLES):
the page can pause the product's updates, which is the kind of decision the
generic CRUD is reserved for too.

The agent can be missing (development), stopped or misconfigured. None of
that is an error of this page, so every case renders a calm explanation
instead of a 500.
"""

from urllib.parse import urlsplit

from flask import current_app, flash, redirect, render_template, url_for
from flask_babel import gettext as _

from splent_framework.decorators.decorators import role_required
from splent_framework.services.service_locator import service_proxy
from splent_framework.roles import ADMIN_ROLES
from splent_framework.urls import has_endpoint
from splent_io.splent_feature_autodeploy import autodeploy_bp
from splent_io.splent_feature_autodeploy.forms import DeploymentActionForm
from splent_io.splent_feature_autodeploy.presenters import entry_view, status_view
from splent_io.splent_feature_autodeploy.services import AgentError

autodeploy_service = service_proxy("AutodeployService")

#: History entries shown on the page. The agent keeps every one.
HISTORY_LIMIT = 10

#: Seconds between reloads while a deploy or a rollback is running.
REFRESH_SECONDS = 15


def _panel_url():
    if has_endpoint("admin.dashboard"):
        return url_for("admin.dashboard")
    return None


def _agent_host() -> str:
    """The agent's container name, as AUTODEPLOY_URL addresses it."""
    url = current_app.config.get("AUTODEPLOY_URL") or ""
    try:
        return urlsplit(url).hostname or ""
    except ValueError:
        return ""


def _failure_message(exc: AgentError) -> str:
    if exc.reason == "not_configured":
        return _("Automatic deployment is not set up in this environment.")
    if exc.reason == "refused":
        return _(
            "The deployment agent refused the request. AUTODEPLOY_SECRET differs "
            "between the web container and the agent."
        )
    if exc.reason == "unreachable":
        return _("The deployment agent cannot be reached right now. Try again later.")
    return _("The deployment agent gave an answer this page cannot read.")


@autodeploy_bp.route("/admin/deployments", methods=["GET"])
@role_required(*ADMIN_ROLES)
def index():
    overview = autodeploy_service.overview(HISTORY_LIMIT)
    status = status_view(overview["status"]) if overview["status"] else None
    return render_template(
        "autodeploy/index.html",
        connection=overview["connection"],
        error=overview["error"],
        status=status,
        history=[entry_view(entry) for entry in overview["history"]],
        action_form=DeploymentActionForm(),
        panel_url=_panel_url(),
        refresh_seconds=(
            REFRESH_SECONDS
            if status and status["state"] in ("deploying", "rolling_back")
            else None
        ),
        configured_image=current_app.config.get("AUTODEPLOY_IMAGE") or "",
        configured_window=current_app.config.get("AUTODEPLOY_WINDOW") or "",
        agent_url=current_app.config.get("AUTODEPLOY_URL") or "",
        agent_host=_agent_host(),
    )


def _act(action: str, done: str):
    form = DeploymentActionForm()
    if not form.validate_on_submit():
        flash(_("The request could not be verified. Try again."), "danger")
        return redirect(url_for("autodeploy.index"))
    try:
        getattr(autodeploy_service, action)()
    except AgentError as exc:
        flash(_failure_message(exc), "warning")
    else:
        flash(done, "success")
    return redirect(url_for("autodeploy.index"))


@autodeploy_bp.route("/admin/deployments/check", methods=["POST"])
@role_required(*ADMIN_ROLES)
def check():
    return _act(
        "check",
        _(
            "The agent is looking for a new release now. Reload the page in a "
            "moment to see what it found."
        ),
    )


@autodeploy_bp.route("/admin/deployments/pause", methods=["POST"])
@role_required(*ADMIN_ROLES)
def pause():
    return _act(
        "pause",
        _("Automatic updates are paused. A deploy already running finishes first."),
    )


@autodeploy_bp.route("/admin/deployments/resume", methods=["POST"])
@role_required(*ADMIN_ROLES)
def resume():
    return _act("resume", _("Automatic updates are back on."))
