"""
autodeploy feature configuration.

[tool.splent.config_schema] in pyproject.toml declares the five settings the
web side reads: where the agent listens (AUTODEPLOY_URL) and the secret it
expects (AUTODEPLOY_SECRET), plus the image, window and interval to show
while the agent cannot be reached. The framework resolves them into
app.config, typed, right after inject_config: the default, the product's
[tool.splent.config], then the environment.

The agent's own settings are the agent container's
(docker/autodeploy_agent/config.py), declared in docker/.env.prod.example
and not in the schema: the web app never reads them.
"""


def inject_config(app):
    """Nothing to derive: the framework resolves every declared key."""
