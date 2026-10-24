"""CLI commands contributed by splent_feature_autodeploy.

Exposed under the ``feature:autodeploy`` group::

    splent feature:autodeploy status
    splent feature:autodeploy history --limit 5
    splent feature:autodeploy check
    splent feature:autodeploy pause
    splent feature:autodeploy resume

They talk to the agent's API at AUTODEPLOY_URL with AUTODEPLOY_SECRET, so
they work wherever the product network is reachable. On a production server
that is the web container itself::

    docker exec <product>_web_deploy splent feature:autodeploy status
"""

import json

import click

from splent_io.splent_feature_autodeploy.services import (
    DEFAULT_HISTORY_LIMIT,
    AgentError,
    AutodeployService,
)

HINTS = {
    "not_configured": "Set AUTODEPLOY_URL and AUTODEPLOY_SECRET (product:deploy does both in production).",
    "unreachable": "Is the agent container running, and is this command on the product network?",
    "refused": "AUTODEPLOY_SECRET differs between here and the agent.",
    "bad_response": "The agent and this feature may be of different versions.",
}


def _service() -> AutodeployService:
    return AutodeployService()


def _call(action: str, *args):
    try:
        return getattr(_service(), action)(*args)
    except AgentError as exc:
        hint = HINTS.get(exc.reason, "")
        raise click.ClickException(f"{exc}. {hint}".strip())


def _short(image_id) -> str:
    return str(image_id or "").split(":", 1)[-1][:12] or "-"


def _row(label: str, value) -> None:
    click.echo(f"  {label:<18} {value if value not in (None, '') else '-'}")


def _print_status(data: dict) -> None:
    versions = data.get("running_versions") or {}
    last = data.get("last_deploy") or {}
    click.echo()
    _row("state", data.get("status"))
    if data.get("detail"):
        _row("detail", data.get("detail"))
    for problem in data.get("problems") or []:
        _row("missing", problem)
    _row("channel", data.get("image"))
    _row("running image", _short(data.get("running_image")))
    _row("product version", versions.get("product_version"))
    if data.get("pending_image"):
        _row("newest release", _short(data.get("pending_image")))
    _row("last check", data.get("last_check"))
    _row("window", f"{data['window']} UTC" if data.get("window") else "any time")
    _row("paused", "yes" if data.get("paused") else "no")
    if last:
        _row(
            "last deploy",
            f"{last.get('result')} at {last.get('finished_at')} "
            f"({_short(last.get('from_image'))} -> {_short(last.get('to_image'))})",
        )
    _row("refused images", len(data.get("bad_images") or []))
    click.echo()


@click.command("status")
@click.option(
    "--json", "as_json", is_flag=True, help="Print the agent's answer as JSON."
)
def status(as_json):
    """What the deployment agent is doing and what the product runs."""
    data = _call("status")
    if as_json:
        click.echo(json.dumps(data, indent=2, sort_keys=True))
        return
    _print_status(data)


@click.command("history")
@click.option(
    "--limit",
    default=DEFAULT_HISTORY_LIMIT,
    show_default=True,
    type=click.IntRange(1, 200),
    help="How many deploys to show, newest first.",
)
@click.option("--json", "as_json", is_flag=True, help="Print the entries as JSON.")
def history(limit, as_json):
    """The latest deploys, newest first."""
    entries = _call("history", limit)
    if as_json:
        click.echo(json.dumps(entries, indent=2, sort_keys=True))
        return
    if not entries:
        click.echo("  No deploys yet.")
        return
    click.echo()
    for entry in entries:
        result = entry.get("result") or "?"
        colour = {"success": "green", "rolled_back": "yellow"}.get(result, "red")
        click.echo(
            f"  {entry.get('finished_at') or entry.get('started_at')}  "
            + click.style(f"{result:<15}", fg=colour)
            + f" {_short(entry.get('from_image'))} -> {_short(entry.get('to_image'))}"
            + f"  {entry.get('duration_seconds', '?')}s"
        )
        old, new = entry.get("product_version_from"), entry.get("product_version_to")
        if old or new:
            click.echo(f"      product {old or '?'} -> {new or '?'}")
        for change in entry.get("features_changed") or []:
            click.echo(
                f"      {change.get('name')} {change.get('from') or '(new)'} -> "
                f"{change.get('to') or '(removed)'}"
            )
        if entry.get("to_ref"):
            click.echo(f"      image {entry['to_ref']}")
        if entry.get("offsite_backup"):
            click.echo(f"      off-host backup {entry['offsite_backup']}")
        if entry.get("reason"):
            click.echo(f"      reason {entry['reason']}")
        if "database_restored" in entry:
            state = "restored" if entry["database_restored"] else "kept"
            click.echo(f"      database {state}: {entry.get('database_decision')}")
        for problem in entry.get("problems") or []:
            click.secho(f"      problem {problem}", fg="red")
    click.echo()


@click.command("check")
def check():
    """Ask the agent to look for a new release now."""
    _call("check")
    click.secho(
        "  The agent is checking now. It still deploys only inside its update window.",
        fg="green",
    )


@click.command("pause")
def pause():
    """Stop automatic deploys until resumed. A deploy in progress finishes."""
    _call("pause")
    click.secho("  Automatic deploys are paused.", fg="green")


@click.command("resume")
def resume():
    """Turn automatic deploys back on, and check right away."""
    _call("resume")
    click.secho("  Automatic deploys are back on.", fg="green")


cli_commands = [status, history, check, pause, resume]
