import re
from collections import Counter
from dataclasses import replace
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch

from src.ui.web.workspace.kit import dispatch, routes
from tests.reform_views import template
from tests.workspace.test_dispatch import bootstrap, factory, sign_in


def test_preview_pages_have_a_destination_or_an_explicit_unbuilt_state():
    with factory() as app:
        app.config["WORKSPACE_ENABLED"] = True
        client, _ = sign_in(app)
        boot = bootstrap(client)[1]
        expected = {
            "history": "device",
            "sensing": "ruview",
            "followers": "hunt",
            "incidents": "hunt",
            "graph": "hunt",
            "survey": "scanners",
            "recovery": "crack",
            "targets": "hunt",
            "rules": "device",
            "macros": "operate",
            "missions": None,
        }
        assert boot["legacyPages"] == expected
        assert not expected.keys() & set(boot["disconnected"])


def test_production_command_and_table_each_take_precedence_over_a_preview():
    register = dispatch.register

    def with_table(app, bp, book, services, *args):
        assert book.owners["console.commands"] == "console"
        assert "console" not in book.fixture_only
        assert "macros" in book.fixture_only
        assert "missions" in book.fixture_only
        services = replace(services, table_pages=(*services.table_pages, "missions"))
        return register(app, bp, book, services, *args)

    with patch.object(dispatch, "register", with_table), factory() as app:
        app.config["WORKSPACE_ENABLED"] = True
        client, _ = sign_in(app)
        boot = bootstrap(client)[1]
        assert "missions" in boot["readOnlyTables"]
        assert "missions" not in boot["legacyPages"]
        assert routes.PAGES["console"][1]["legacy"] == "operate"
        assert "console" not in boot["legacyPages"]


def test_every_subtab_names_exactly_one_button_and_every_button_has_a_key():
    buttons = Counter()

    class Tabs(HTMLParser):
        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if tag == "button" and "data-sub" in attrs:
                buttons[attrs.get("id")] += 1

    Tabs().feed(template())
    assert buttons == Counter("subtab-" + key for key in routes.MANIFEST["subtabs"])


def test_every_older_view_a_page_names_is_one_the_router_can_open():
    template = Path(dispatch.__file__).parents[2] / "templates" / "reform.html"
    anchors = set(re.findall(r'class="navitem(?: on)?" data-view="([^"]+)"',
                             template.read_text(encoding="utf-8")))
    manifest = routes.MANIFEST
    # An alias with a placeholder, such as a port, is no address a page can be sent to.
    concrete = {alias for alias in manifest["aliases"] if "<" not in alias}
    known = (anchors & manifest["anchors"].keys()) | concrete | {manifest["restricted"]}
    destinations = {page.get("legacy") for _, page in routes.PAGES.values()} - {None}
    assert destinations <= known
