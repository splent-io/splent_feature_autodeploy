"""The Deployments entry in the application shell's menu registry.

autodeploy registers it in the Administration section without naming any
roles, so it takes the ones role_required gives the page (the admin
feature's ADMIN_ROLES) and shows to exactly the accounts the page lets in.
These run in the small app of conftest.panel_app.
"""

import pytest
from flask_login import login_user

from splent_framework.nav.menu_registry import clear_menus, get_menu_items, menu


@pytest.fixture
def app(panel_app, no_access_policies):
    yield panel_app
    clear_menus()


def _entries(app, account=None, path="/admin/deployments"):
    with app.test_request_context(path):
        if account is not None:
            login_user(account)
        return menu("admin")


def test_the_entry_opens_the_page_from_the_administration_section(app):
    (item,) = [item for item in get_menu_items() if item.key == "autodeploy"]

    assert item.endpoint == "autodeploy.index"
    assert item.section == "admin"
    assert item.order == 80
    assert item.icon == "upload-cloud"
    assert item.roles is None


def test_an_administrator_sees_it_marked_on_the_page(app, accounts):
    (entry,) = _entries(app, accounts["admin"])

    assert entry["key"] == "autodeploy"
    assert entry["url"] == "/admin/deployments"
    assert entry["active"] is True


@pytest.mark.parametrize("role", ["staff", "user", "inactive_admin"])
def test_an_account_the_page_refuses_does_not_see_it(app, accounts, role):
    assert _entries(app, accounts[role]) == []


def test_an_anonymous_visitor_does_not_see_it(app):
    assert _entries(app) == []


def test_drawing_it_never_calls_the_agent(app, accounts, agent):
    _entries(app, accounts["admin"], path="/")

    assert agent.calls == []
