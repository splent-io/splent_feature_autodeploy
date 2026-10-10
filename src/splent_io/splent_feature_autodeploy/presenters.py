"""How the agent's answers read on the Deployments page.

The agent speaks in codes (``held``, ``rolled_back``) and image ids; the page
speaks to an administrator, in their language. The agent's own ``detail`` is
technical English and is shown as such, under the translated message.
"""

from __future__ import annotations

from datetime import datetime, timezone

from flask_babel import gettext as _
from flask_babel import lazy_gettext as _l

STATE_LABELS = {
    "idle": _l("Up to date"),
    "waiting_for_window": _l("Waiting for the update window"),
    "deploying": _l("Deploying"),
    "rolling_back": _l("Rolling back"),
    "paused": _l("Paused"),
    "held": _l("Holding a failed release"),
    "error": _l("Needs attention"),
    "not_configured": _l("Not configured"),
}

STATE_MESSAGES = {
    "idle": _l("The site runs the latest release of its channel."),
    "waiting_for_window": _l(
        "A new release is ready. It will be deployed inside the update window."
    ),
    "deploying": _l(
        "A new release is being deployed. The site may be unavailable for a few "
        "minutes while the new version starts."
    ),
    "rolling_back": _l(
        "The new release did not start, so the previous version and its "
        "database are being put back."
    ),
    "paused": _l(
        "Automatic updates are paused. New releases wait until you resume them."
    ),
    "held": _l(
        "The latest release failed and was rolled back. The site keeps running "
        "the previous version, and the next release will be deployed as usual."
    ),
    "error": _l(
        "The agent ran into a problem and is not deploying. The details below "
        "say what it needs."
    ),
    "not_configured": _l(
        "The agent is missing some settings, so it does nothing yet. The "
        "details below list them."
    ),
}

STATE_STYLES = {
    "idle": "success",
    "waiting_for_window": "info",
    "deploying": "primary",
    "rolling_back": "warning",
    "paused": "secondary",
    "held": "warning",
    "error": "danger",
    "not_configured": "secondary",
}

RESULT_LABELS = {
    "success": _l("Deployed"),
    "rolled_back": _l("Rolled back"),
    "rollback_failed": _l("Rollback failed"),
    "failed": _l("Not started"),
}

RESULT_STYLES = {
    "success": "success",
    "rolled_back": "warning",
    "rollback_failed": "danger",
    "failed": "secondary",
}


def short_image(image_id) -> str:
    """The 12 characters Docker shows, without ``sha256:``."""
    if not image_id:
        return ""
    return str(image_id).split(":", 1)[-1][:12]


def parse_time(value) -> datetime | None:
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def format_time(value) -> str:
    moment = parse_time(value)
    if moment is None:
        return ""
    return moment.strftime("%Y-%m-%d %H:%M UTC")


def format_duration(seconds) -> str:
    try:
        total = int(round(float(seconds)))
    except (TypeError, ValueError):
        return ""
    minutes, rest = divmod(max(0, total), 60)
    if minutes:
        return _("%(minutes)d min %(seconds)d s", minutes=minutes, seconds=rest)
    return _("%(seconds)d s", seconds=rest)


def version_change(old, new) -> str:
    """``1.2.0 → 1.3.0``, or the one side that is known."""
    if old and new and old != new:
        return f"{old} → {new}"
    return str(new or old or "")


def entry_view(entry: dict) -> dict:
    """One history entry, ready for the template."""
    result = entry.get("result") or ""
    features = []
    for change in entry.get("features_changed") or []:
        if not isinstance(change, dict):
            continue
        old, new = change.get("from"), change.get("to")
        if old and new:
            text = f"{old} → {new}"
        elif new:
            text = _("added at %(version)s", version=new)
        else:
            text = _("removed")
        features.append({"name": change.get("name") or "", "change": text})
    framework = version_change(entry.get("framework_from"), entry.get("framework_to"))
    if entry.get("framework_from") == entry.get("framework_to"):
        framework = ""
    return {
        "time": format_time(entry.get("finished_at") or entry.get("started_at")),
        "from_image": short_image(entry.get("from_image")),
        "to_image": short_image(entry.get("to_image")),
        "to_ref": entry.get("to_ref") or "",
        "product_version": version_change(
            entry.get("product_version_from"), entry.get("product_version_to")
        ),
        "framework": framework,
        "features": features,
        "result": result,
        "result_label": RESULT_LABELS.get(result, result),
        "result_style": RESULT_STYLES.get(result, "secondary"),
        "duration": format_duration(entry.get("duration_seconds")),
        "reason": entry.get("reason") or "",
        "problems": [str(p) for p in entry.get("problems") or []],
        "log_tail": entry.get("log_tail") or "",
        "backup": entry.get("backup") or "",
    }


def status_view(status: dict) -> dict:
    """The agent's /status, ready for the template."""
    state = status.get("status") or "error"
    versions = status.get("running_versions") or {}
    interval = status.get("interval")
    try:
        minutes = max(1, round(int(interval) / 60))
    except (TypeError, ValueError):
        minutes = None
    last_deploy = status.get("last_deploy") or {}
    return {
        "state": state,
        "label": STATE_LABELS.get(state, state),
        "message": STATE_MESSAGES.get(state, ""),
        "style": STATE_STYLES.get(state, "secondary"),
        "detail": status.get("detail") or "",
        "paused": bool(status.get("paused")),
        "busy": bool(status.get("busy")),
        "image": status.get("image") or "",
        "web_container": status.get("web_container") or "",
        "db_container": status.get("db_container") or "",
        "running_image": short_image(status.get("running_image")),
        "product_version": versions.get("product_version") or "",
        "framework_version": versions.get("framework") or "",
        "pending_image": short_image(status.get("pending_image")),
        "last_check": format_time(status.get("last_check")),
        "window": status.get("window") or "",
        "interval_minutes": minutes,
        "problems": [str(p) for p in status.get("problems") or []],
        "backups": [str(b) for b in status.get("backups") or []],
        "last_rolled_back": last_deploy.get("result")
        in ("rolled_back", "rollback_failed"),
        "agent_version": status.get("agent_version") or "",
    }
