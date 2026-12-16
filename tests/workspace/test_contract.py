import re
from functools import wraps

from flask import Flask, abort, request

from src.ui.web.workspace.kit import contract, routes


def specimen_client(enabled=False):
    app = Flask(__name__)
    app.testing = True

    def signed_in(view):
        @wraps(view)
        def checked(*args, **kwargs):
            if request.headers.get("X-Fixture") != "member":
                abort(401)
            return view(*args, **kwargs)

        return checked

    @app.context_processor
    def nonce():
        return {"csp_nonce": 'test" value'}

    def preview_assets():
        return enabled and request.path.startswith(("/work/assets/", "/api/work/routes"))

    routes.mount(app, requires_auth=signed_in, render=None, authorize=None, resolve_port=None,
                 enabled=preview_assets)
    contract.register(app, requires_auth=signed_in, enabled=lambda: enabled)
    return app.test_client()


PATH = "/work/kit/contract"
MEMBER = {"X-Fixture": "member"}


def test_specimen_requires_explicit_enablement_and_membership():
    assert specimen_client().get(PATH, headers=MEMBER).status_code == 404
    client = specimen_client(True)
    assert client.get(PATH).status_code == 401
    assert client.get(PATH + "?file=sample", headers=MEMBER).status_code == 404
    assert client.post(PATH, headers=MEMBER).status_code == 405
    assert client.get("/work/devices/inventory", headers=MEMBER).status_code == 404


def test_specimen_only_uses_approved_private_assets():
    client = specimen_client(True)
    page = client.get(PATH, headers=MEMBER)
    assert page.status_code == 200
    assert page.cache_control.no_store
    html = page.get_data(as_text=True)
    assert html.count('nonce="test&#34; value"') == html.count("<script") == 4
    assert "WorkspaceRoutes.mountComponent(CCWorkspaceContract" in html
    assert "/api/" not in html
    assets = re.findall(r'(?:src|href)="([^"]+)"', html)
    assert assets == ["/work/assets/kit/" + name for name in (
        "tokens.css", "contract.css", "routes.js", "tokens.js", "contract.js"
    )]
    for path in assets:
        assert client.get(path).status_code == 401
        with client.get(path, headers=MEMBER) as response:
            assert response.status_code == 200
            assert response.cache_control.no_store
    assert client.get("/work/assets/kit/contract.json", headers=MEMBER).status_code == 404


def test_kit_discovery_adds_no_navigation_or_command():
    catalog = specimen_client(True).get("/api/work/routes", headers=MEMBER).json
    assert "contract" not in routes.PAGES
    assert [item for item in catalog["modules"] if item["slug"] == "contract"] == [{
        "slug": "contract", "page": None, "script": "kit/contract.js",
        "style": "kit/contract.css", "extensions": [],
    }]
    assert not contract._MANIFEST["commands"]
    assert {group["id"] for group in contract._MANIFEST["groups"]} == set(catalog["signatures"])
