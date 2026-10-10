"""The web side's way to the autodeploy agent.

The agent runs in its own container next to the web container and answers on
the product network (AUTODEPLOY_URL). Every call carries the shared secret
(AUTODEPLOY_SECRET) as a Bearer token. Nothing here touches Docker: what the
agent may do with the Docker socket stays in the agent.

Failures are typed, because the page and the commands explain each one
differently. None of them is an error of this product: a missing or
unreachable agent only means automatic updates are not happening.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

from flask import current_app

#: What an env template holds before product:deploy fills a secret in.
PLACEHOLDER = "<SET>"

#: Seconds a call waits for the agent. The page is rendered while waiting, so
#: this is short; the agent answers from memory and never blocks on a deploy.
TIMEOUT_SECONDS = 5

#: Largest answer read from the agent. /history at its limit is far below.
MAX_RESPONSE_BYTES = 2 * 1024 * 1024

DEFAULT_HISTORY_LIMIT = 10


class AgentError(Exception):
    """The agent could not answer. ``reason`` says why, for the page."""

    reason = "error"


class AgentNotConfigured(AgentError):
    reason = "not_configured"


class AgentUnreachable(AgentError):
    reason = "unreachable"


class AgentRefused(AgentError):
    reason = "refused"


class AgentBadResponse(AgentError):
    reason = "bad_response"


def _clean(value) -> str:
    value = str(value or "").strip()
    return "" if value == PLACEHOLDER else value


# Built once and without proxy support: an HTTP_PROXY in the environment
# must never see the Bearer secret, and the agent is on the local network.
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class AutodeployService:
    """Read the agent's state and send it the three commands it takes."""

    def __init__(self, url: str | None = None, secret: str | None = None, timeout=None):
        config = current_app.config if url is None or secret is None else {}
        self.url = _clean(url if url is not None else config.get("AUTODEPLOY_URL"))
        self.secret = _clean(
            secret if secret is not None else config.get("AUTODEPLOY_SECRET")
        )
        self.timeout = TIMEOUT_SECONDS if timeout is None else timeout

    # ── Configuration ──────────────────────────────────────────────────

    def missing_settings(self) -> list[str]:
        missing = []
        if not self.url:
            missing.append("AUTODEPLOY_URL")
        if not self.secret:
            missing.append("AUTODEPLOY_SECRET")
        return missing

    @property
    def configured(self) -> bool:
        return not self.missing_settings()

    # ── The agent's API ────────────────────────────────────────────────

    def status(self) -> dict:
        return self._call("GET", "/status")

    def history(self, limit: int = DEFAULT_HISTORY_LIMIT) -> list[dict]:
        payload = self._call("GET", f"/history?limit={max(1, int(limit))}")
        entries = payload.get("entries")
        return (
            [e for e in entries if isinstance(e, dict)]
            if isinstance(entries, list)
            else []
        )

    def check(self) -> dict:
        return self._call("POST", "/check")

    def pause(self) -> dict:
        return self._call("POST", "/pause")

    def resume(self) -> dict:
        return self._call("POST", "/resume")

    def overview(self, history_limit: int = DEFAULT_HISTORY_LIMIT) -> dict:
        """Everything the Deployments page shows, never raising.

        ``connection`` is ``ok`` or the reason of the AgentError that stopped
        the calls, so the page can explain it calmly instead of failing.
        """
        result = {"connection": "ok", "status": None, "history": [], "error": ""}
        try:
            result["status"] = self.status()
            result["history"] = self.history(history_limit)
        except AgentError as exc:
            result.update(connection=exc.reason, error=str(exc))
        return result

    # ── Transport ──────────────────────────────────────────────────────

    def _call(self, method: str, path: str) -> dict:
        missing = self.missing_settings()
        if missing:
            raise AgentNotConfigured(", ".join(missing) + " not set")
        if urllib.parse.urlsplit(self.url).scheme not in ("http", "https"):
            raise AgentNotConfigured(
                "AUTODEPLOY_URL must start with http:// or https://"
            )

        request = urllib.request.Request(
            self.url.rstrip("/") + path,
            method=method,
            data=b"" if method == "POST" else None,
            headers={
                "Authorization": f"Bearer {self.secret}",
                "Accept": "application/json",
            },
        )
        try:
            with _opener.open(request, timeout=self.timeout) as response:
                body = response.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                raise AgentRefused("the agent refused the shared secret") from None
            raise AgentBadResponse(f"the agent answered HTTP {exc.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", None) or exc
            raise AgentUnreachable(f"{self.url} did not answer ({reason})") from None

        if len(body) > MAX_RESPONSE_BYTES:
            raise AgentBadResponse("the agent's answer is too large")
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise AgentBadResponse("the agent's answer is not JSON") from None
        if not isinstance(payload, dict):
            raise AgentBadResponse("the agent's answer is not a JSON object")
        return payload
