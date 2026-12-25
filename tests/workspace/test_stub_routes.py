import re
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from src.ui.web.workspace.kit import dispatch, routes
from tests.workspace.test_dispatch import bootstrap, factory, sign_in


def test_preview_pages_have_a_destination_or_an_explicit_unbuilt_state():
    with factory() as app:
        app.config["WORKSPACE_ENABLED"] = True
        client, _ = sign_in(app)
        boot = bootstrap(client)[1]
        expected = {
            "history": "device", "sensing": "ruview", "followers": "hunt", "incidents": "hunt",
            "graph": "hunt", "survey": "scanners",
            "missions": None, "recovery": None, "targets": None, "rules": None,
        }
        assert boot["legacyPages"] == expected
        assert not expected.keys() & set(boot["disconnected"])


def test_production_command_and_table_each_take_precedence_over_a_preview():
    register = dispatch.register

    def with_table(app, bp, book, services, *args):
        assert book.owners["window.record"] == "macros"
        assert "macros" not in book.fixture_only
        assert "missions" in book.fixture_only
        services = replace(services, table_pages=(*services.table_pages, "missions"))
        return register(app, bp, book, services, *args)

    with patch.object(dispatch, "register", with_table), factory() as app:
        app.config["WORKSPACE_ENABLED"] = True
        client, _ = sign_in(app)
        boot = bootstrap(client)[1]
        assert "missions" in boot["readOnlyTables"]
        assert "missions" not in boot["legacyPages"]
        assert dispatch.OLDER_VIEW["macros"] == "operate"
        assert "macros" not in boot["legacyPages"]


def test_older_views_are_reform_navigation_anchors():
    template = Path(dispatch.__file__).parents[2] / "templates" / "reform.html"
    anchors = set(re.findall(r'class="navitem(?: on)?" data-view="([^"]+)"',
                             template.read_text(encoding="utf-8")))
    destinations = set(dispatch.OLDER_VIEW.values()) - {None}
    assert destinations <= anchors & routes.MANIFEST["anchors"].keys()
