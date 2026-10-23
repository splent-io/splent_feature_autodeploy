from splent_framework.blueprints.base_blueprint import create_blueprint
from splent_framework.services.service_locator import register_service

from splent_io.splent_feature_autodeploy.services import AutodeployService

autodeploy_bp = create_blueprint(__name__)


def init_feature(app):
    register_service(app, "AutodeployService", AutodeployService)
    _register_menu()


def _register_menu():
    """The Deployments page's entry in the Administration section.

    No roles here: the entry takes the ones role_required gives the page
    (the admin feature's ADMIN_ROLES), so it shows to exactly the accounts
    the page lets in. Like the hook, it never calls the agent. The
    layout.authenticated_sidebar hook in hooks.py draws the same entry for
    the shells that still render slots; it stays for one minor, and a shell
    draws one or the other, never both.
    """
    from flask_babel import lazy_gettext as _l
    from splent_framework.nav.menu_registry import register_menu_item

    register_menu_item(
        "autodeploy",
        _l("Deployments"),
        endpoint="autodeploy.index",
        icon="upload-cloud",
        section="admin",
        order=80,
        match="autodeploy.",
    )


def inject_context_vars(app):
    return {}
