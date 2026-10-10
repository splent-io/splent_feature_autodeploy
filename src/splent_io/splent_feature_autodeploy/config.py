"""
autodeploy feature configuration.

Injects environment variables into Flask app.config. Only what the web side
needs: where the agent listens and the secret it expects, plus the image and
window to show while the agent cannot be reached. The rest of the AUTODEPLOY_*
settings are read by the agent container itself (docker/autodeploy_agent).

Every value has a working default, so the feature loads without a .env entry
and the Deployments page explains what is missing.

To regenerate from source code: splent feature:inject-config splent_feature_autodeploy
"""

import os


def inject_config(app):
    app.config.update(
        {
            # Base URL of the agent's API on the product network.
            "AUTODEPLOY_URL": os.getenv("AUTODEPLOY_URL", ""),
            # Shared with the agent; "<SET>" until product:deploy fills it in.
            "AUTODEPLOY_SECRET": os.getenv("AUTODEPLOY_SECRET", ""),
            # The channel the agent follows, shown while it is unreachable.
            # Empty means the agent falls back to SPLENT_IMAGE.
            "AUTODEPLOY_IMAGE": os.getenv("AUTODEPLOY_IMAGE", ""),
            # Daily UTC span in which the agent may deploy, empty for any time.
            "AUTODEPLOY_WINDOW": os.getenv("AUTODEPLOY_WINDOW", ""),
            # Seconds between two checks of the registry.
            "AUTODEPLOY_INTERVAL": os.getenv("AUTODEPLOY_INTERVAL", "300"),
        }
    )
