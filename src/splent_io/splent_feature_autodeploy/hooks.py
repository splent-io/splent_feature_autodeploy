"""Template hooks for splent_feature_autodeploy.

One entry in the panel's sidebar, for the accounts that may open the page
(the admin feature's ADMIN_ROLES), so nobody is shown a door that answers
403. The sidebar never calls the agent: it renders on every panel page, and
a slow or missing agent must not slow the panel down.

The admin feature offers no dashboard card slot yet, so a rolled back deploy
is reported on the Deployments page only.
"""

from flask import render_template
from flask_login import current_user

from splent_framework.hooks.template_hooks import register_template_hook
from splent_io.splent_feature_admin.services import ADMIN_ROLES


def deployments_sidebar_item():
    if not getattr(current_user, "is_authenticated", False):
        return ""
    if not getattr(current_user, "active", False):
        return ""
    if getattr(current_user, "role", None) not in ADMIN_ROLES:
        return ""
    return render_template("hooks/sidebar_deployments.html")


# The same entry is in the menu registry (see _register_menu in __init__.py).
# This hook stays for one minor, for the shells that still render the slot
# instead of the registry.
register_template_hook("layout.authenticated_sidebar", deployments_sidebar_item)
