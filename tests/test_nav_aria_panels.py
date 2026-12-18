"""The template links each tab to its panel with aria-controls and each panel back to its tab with
aria-labelledby. JavaScript manages selection and focus. Parsing the raw template leaves Jinja
inert and cannot verify screen reader behavior.
"""

import unittest
from collections import Counter
from html.parser import HTMLParser

from reform_views import template

# Each bar is named by its rail view or its data-tabs value.
RAIL_VIEWS = ["device", "hunt", "operate", "crack", "recon", "ruview", "drive", "scanners",
              "radio", "lora", "alerts", "map", "offline-data", "terminal", "settings"]
SUBTAB_BARS = {
    "device": ["dash", "fw", "sw", "mesh"],
    "xcomm": ["pool", "rules", "hist", "stream"],
    "hunt": ["wifi", "ble", "incidents", "targets", "tail", "sense", "graph"],
    "operate": ["console", "macros", "broadcast", "antenna"],
    "drive": ["session", "sources", "files", "report", "share"],
    "scanners": ["boards", "plan", "hub", "firmware"],
    "radio": ["receivers", "decoders", "spectrum", "listen", "aircraft"],
    "lora": ["radio", "nodes", "chat", "packets", "operators"],
    "alerts": ["feed", "recon", "prefs", "finder"],
    "map": ["layers", "flock", "offline"],
}


def _expected_pairs():
    pairs = {}
    for v in RAIL_VIEWS:
        pairs["railtab-" + v] = "view-" + v
    for bar, subs in SUBTAB_BARS.items():
        for s in subs:
            pairs["subtab-{}-{}".format(bar, s)] = "subpanel-{}-{}".format(bar, s)
    return pairs


class _Collector(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.tags = []  # (tagname, {attr: value})

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, {k: (v if v is not None else "") for k, v in attrs}))

    handle_startendtag = handle_starttag


def _classes(attrs):
    return set((attrs.get("class") or "").split())


class NavAriaPanelsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = template()
        p = _Collector()
        p.feed(cls.html)
        cls.tags = p.tags
        cls.expected = _expected_pairs()
        # Actions buttons also use aria-controls, but their targets are menus.
        cls.tabs = [
            (t, a)
            for (t, a) in cls.tags
            if a.get("aria-controls", "").startswith(("view-", "subpanel-"))
        ]
        cls.panels = [(t, a) for (t, a) in cls.tags if a.get("role") == "tabpanel"]

    def test_all_ids_unique(self):
        ids = [a["id"] for (_t, a) in self.tags if "id" in a and a["id"]]
        dupes = [i for i, n in Counter(ids).items() if n > 1]
        self.assertEqual(dupes, [], "duplicate id(s) introduced: {}".format(dupes))

    def test_expected_tab_and_panel_sets_present(self):
        tab_ids = sorted(a.get("id", "") for (_t, a) in self.tabs)
        panel_ids = sorted(a.get("id", "") for (_t, a) in self.panels)
        self.assertEqual(tab_ids, sorted(self.expected.keys()))
        self.assertEqual(panel_ids, sorted(self.expected.values()))

    def test_bidirectional_pairing(self):
        panels_by_id = {a["id"]: a for (_t, a) in self.panels if a.get("id")}
        controllers = Counter()
        for _t, a in self.tabs:
            tab_id = a.get("id", "")
            target = a["aria-controls"]
            self.assertIn(tab_id, self.expected, "unexpected tab id {!r}".format(tab_id))
            self.assertEqual(
                target, self.expected[tab_id], "tab {} controls wrong panel".format(tab_id)
            )
            self.assertIn(target, panels_by_id, "tab {} controls missing panel".format(tab_id))
            self.assertEqual(
                panels_by_id[target].get("aria-labelledby"),
                tab_id,
                "panel {} does not label back to {}".format(target, tab_id),
            )
            controllers[target] += 1
        multi = [pid for pid, n in controllers.items() if n > 1]
        self.assertEqual(multi, [], "panel(s) with more than one controller: {}".format(multi))

    def test_rail_tabs_are_navitems_and_views_are_sections(self):
        for t, a in self.tabs:
            if a["aria-controls"].startswith("view-"):
                self.assertEqual(t, "div")
                self.assertIn("navitem", _classes(a))
                self.assertEqual(a.get("id"), "railtab-" + a.get("data-view", ""))
        for t, a in self.panels:
            if a.get("id", "").startswith("view-"):
                self.assertEqual(t, "section")
                self.assertIn("view", _classes(a))
                self.assertEqual(a.get("aria-labelledby"), "railtab-" + a.get("data-view", ""))

    def test_subtabs_are_buttons_and_panels_are_sub_divs(self):
        for t, a in self.tabs:
            if a["aria-controls"].startswith("subpanel-"):
                self.assertEqual(t, "button")
                self.assertTrue(a.get("data-sub"), "subtab button missing data-sub")
        for t, a in self.panels:
            if a.get("id", "").startswith("subpanel-"):
                self.assertEqual(t, "div")
                self.assertIn("sub", _classes(a))
                self.assertTrue(a.get("data-sub"), "sub panel missing data-sub")

    def test_no_count_badge_is_a_tabpanel(self):
        # Count badges share the sub class with panels and lack data-sub.
        for t, a in self.panels:
            self.assertIn(t, ("section", "div"), "unexpected tabpanel host <{}>".format(t))
            self.assertTrue(
                a.get("data-view") or a.get("data-sub"),
                "a role=tabpanel element lacks data-view/data-sub (a badge?): {}".format(a.get("id")),
            )
        for t, a in self.tags:
            if t == "span" and "sub" in _classes(a) and "data-sub" not in a:
                self.assertNotEqual(a.get("role"), "tabpanel")
                self.assertNotIn("aria-labelledby", a)

    def test_preexisting_count_badge_id_preserved(self):
        ids = {a.get("id") for (_t, a) in self.tags if a.get("id")}
        self.assertIn("rail-device-count", ids, "existing count-badge id was dropped")

    def test_panel_data_values_match_enumeration(self):
        view_panels = sorted(
            a.get("data-view") for (_t, a) in self.panels if a.get("id", "").startswith("view-")
        )
        self.assertEqual(view_panels, sorted(RAIL_VIEWS))
        sub_panels = sorted(
            a.get("data-sub") for (_t, a) in self.panels if a.get("id", "").startswith("subpanel-")
        )
        expected_subs = sorted(s for subs in SUBTAB_BARS.values() for s in subs)
        self.assertEqual(sub_panels, expected_subs)


class ScannerActivityTest(unittest.TestCase):
    def test_runs_is_a_scanner_extension_with_document_navigation_available(self):
        from src.ui.web.workspace.kit.routes import discover

        modules = {item["slug"]: item for item in discover()}
        self.assertEqual(modules["documents"]["script"], "kit/documents.js")
        page = modules["scanner-nodes"]
        self.assertEqual(page["script"], "pages/devices/scanner-nodes.js")
        self.assertIn("pages/devices/scanner-nodes/runs.js", page["extensions"])
        self.assertIn({"name": "runs", "title": "Scanner activity"}, page["panels"])


if __name__ == "__main__":
    unittest.main()
