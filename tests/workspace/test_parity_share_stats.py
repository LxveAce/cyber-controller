"""Drive the signed-in Sharing page with a real reader and synthetic provider replies."""

import json
import sys
import tempfile
from contextlib import ExitStack, contextmanager, redirect_stderr
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from src.core.uploads import keys
from src.core.uploads.stats import DAY, URLS, StatsReader
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

PAGE = "/work/reports/sharing"
START = 1_800_000_000
CACHE = "sharing.cached"
FETCH = "sharing.fetch"
LOGIN = "sharing.dashboardIn"
LOGOUT = "sharing.dashboardOut"


class Providers:
    def __init__(self):
        self.now = START
        self.settings = {"uploads": {"wigle_token": "sample-first", "wdgwars_token": "sample-wars",
                                     "wardrift_key": "sample-upload"}}
        self.calls = []
        self.offline = False
        self.wifi = 0
        self.change_during_fetch = False
        self.standings = dict(group="private-group", badges=["private-badge", "private-other"])

    def transport(self, method, url, headers, body, timeout):
        if method == "POST":
            assert url.endswith("/auth/sign-in/username")
            self.calls.append("sign-in")
            details = json.loads(body)
            if details["password"] != "sample-pass":
                return 403, "{}"
            return 200, json.dumps({"session": {"token": "sample-" + details["username"],
                                                 "expires_at": self.now + 3600}})
        assert method == "GET" and body is None
        name = next(key for key, value in URLS.items() if value == url)
        self.calls.append(name)
        if self.offline:
            raise OSError("synthetic outage")
        if name == "wigle":
            if self.change_during_fetch:
                self.settings["uploads"]["wdgwars_token"] = "sample-replacement"
            owner = "Aster" if headers["Authorization"] == "Basic sample-first" else "Birch"
            data = dict(user=owner, wifi=self.wifi, wifi_all=42, bluetooth=0,
                        month=3, last_month=0, rank=7, prev_rank=14, month_rank=0)
        elif name == "wdgwars":
            data = dict(user="Aster", wifi=6, aircraft=2, ble=1, rank=0, level=5, **self.standings)
        else:
            assert headers["Authorization"] in ("Bearer sample-first", "Bearer sample-second")
            first = headers["Authorization"] == "Bearer sample-first"
            data = dict(user="Aster" if first else "Birch",
                        characters=[dict(networks=321 if first else 0, level=4, routes=0)])
        return 200, json.dumps(data)


@contextmanager
def desktop(folder):
    with ExitStack() as stack:
        guards = [stack.enter_context(patch(target, side_effect=AssertionError(target))) for target in (
            "socket.socket.connect", "socket.socket.bind", "socket.getaddrinfo", "serial.Serial.open",
            "src.core.device_manager.DeviceManager.open_connection", "src.core.uploads.queue.UploadQueue._send",
            "src.core.uploads.wardrift.WardriftProvider._key", "subprocess.Popen",
        )]
        with redirect_stderr(StringIO()):
            app = stack.enter_context(factory())
        app.config.update(WORKSPACE_ENABLED=True)
        source = Providers()
        stack.enter_context(patch.object(
            keys, "key", lambda name: source.settings["uploads"][keys.FIELDS[name]]))
        field = app.extensions["cc_field"]

        def restore():
            field._services["upload_stats"] = StatsReader(
                lambda: source.settings, folder / "cache.json", clock=lambda: source.now,
                transport=source.transport)

        restore()
        source.restore = restore
        source.app = app
        source.client, source.headers = sign_in(app)
        yield source
        assert source.settings["uploads"]["wardrift_key"] == "sample-upload"
        assert "uploads" not in field._services
        for guard in guards:
            guard.assert_not_called()


def open_page(source):
    _, boot, _ = bootstrap(source.client, PAGE)
    registry = source.client.get(COMMANDS).json
    assert not boot["capabilities"].get("fixture")
    assert {CACHE, FETCH, LOGIN, LOGOUT} <= {c["id"] for c in registry["commands"]}
    return dict(documentId=boot["documentId"], revision=boot["revision"],
                registryRevision=registry["revision"])


def post(source, event, decision=None):
    headers = dict(source.headers)
    if decision:
        headers.update({"X-Workspace-Confirm": "true", "X-Workspace-Decision": decision})
    response = source.client.post(INVOKE, headers=headers, json=event)
    for private in ("sample-", "private-"):
        assert private not in response.get_data(as_text=True)
    return response


def run(source, page, action, **data):
    event = dict(page, id=action, request=data)
    response = post(source, event)
    if action != CACHE:
        assert response.status_code == 428, response.json
        response = post(source, event, response.json["decision"])
    assert response.status_code == 200, response.json
    return response.json["result"]


def test_saved_history_growth_and_attempt_times_follow_the_current_owner(tmp_path):
    with desktop(tmp_path) as source:
        page = open_page(source)
        initial = run(source, page, CACHE, service="all")["services"]
        assert initial["wigle"]["state"] == "empty"
        assert initial["wardrift"]["state"] == "signed_out"
        assert not source.calls
        first = run(source, page, FETCH, service="wigle")["services"]["wigle"]
        assert first["numbers"]["total"] == 0 and first["numbers"]["cell"] is None
        assert first["owner"] == "Aster" and first["attempted"]
        assert not run(source, page, FETCH, service="wigle")["services"]["wigle"]["attempted"]
        assert source.calls == ["wigle"]
        source.now += 2 * DAY
        source.wifi = 19
        all_rows = run(source, page, FETCH, service="all")["services"]
        assert source.calls == ["wigle", "wigle", "wdgwars"]
        assert not all_rows["wardrift"]["attempted"]
        assert all_rows["wdgwars"]["numbers"]["badges"] == 2
        assert all_rows["wdgwars"]["numbers"]["total"] == 9
        source.now += 90
        source.offline = True
        run(source, page, FETCH, service="wigle")
        source.restore()
        saved = run(source, page, CACHE, service="wigle")["services"]["wigle"]
        assert saved["lastSuccess"] == source.now - 90
        assert saved["lastAttempt"] == source.now and saved["outcome"] == "no_answer"
        assert saved["age"] == 90 and saved["state"] == "saved"
        assert saved["growth"] == {"change": 19, "days": 2}
        assert [p["total"] for p in saved["history"]] == [0, 19]
        source.settings["uploads"]["wigle_token"] = "sample-second"
        empty = run(source, page, CACHE, service="wigle")["services"]["wigle"]
        assert empty == initial["wigle"]
        assert len(source.calls) == 4


def test_saved_standings_reach_both_statistics_views_without_another_fetch(tmp_path):
    with desktop(tmp_path) as source:
        page = open_page(source)
        fetched = run(source, page, FETCH, service="wdgwars")["services"]["wdgwars"]
        assert fetched["group"]["reference"]
        assert len({item["reference"] for item in fetched["achievements"]}) == 2
        source.restore()
        source.offline = True
        source.now += 90
        before = (tmp_path / "cache.json").read_bytes()
        cached = run(source, page, CACHE, service="wdgwars")["services"]["wdgwars"]
        response = source.client.get("/api/uploads/stats")
        assert response.status_code == 200
        assert "private-" not in response.get_data(as_text=True)
        report = response.json["services"]["wdgwars"]
        for field in ("group", "achievements"):
            assert fetched[field] == cached[field] == report[field]
        assert (tmp_path / "cache.json").read_bytes() == before
        source.settings["uploads"]["wdgwars_token"] = "sample-new"
        hidden = run(source, page, CACHE, service="wdgwars")["services"]["wdgwars"]
        assert hidden["group"] is None and hidden["achievements"] is None
        assert source.calls == ["wdgwars"]


def test_refresh_skips_an_account_changed_while_waiting_for_another_service(tmp_path):
    with desktop(tmp_path) as source:
        page = open_page(source)
        source.change_during_fetch = True
        rows = run(source, page, FETCH, service="all")["services"]
        assert source.calls == ["wigle"]
        assert rows["wdgwars"]["state"] == "empty" and not rows["wdgwars"]["attempted"]
        source.settings["uploads"]["wigle_token"] = ""
        missing = run(source, page, CACHE, service="wigle")["services"]["wigle"]
        assert missing["state"] == "no_key" and missing["lastAttempt"] is None
        assert missing["history"] == [] and missing["owner"] == ""


def test_dashboard_session_expires_and_switches_independently(tmp_path):
    with desktop(tmp_path) as source:
        page = open_page(source)
        assert run(source, page, LOGIN, username="first", password="wrong")["action"] == "refused_key"
        assert run(source, page, LOGIN, username="first", password="sample-pass")["action"] == "signed_in"
        run(source, page, FETCH, service="wardrift")
        source.now += 3600
        expired = run(source, page, FETCH, service="wardrift")["services"]["wardrift"]
        assert expired["state"] == "expired" and expired["numbers"]["total"] == 321
        assert not expired["attempted"]
        changed = run(source, page, LOGIN, username="second", password="sample-pass")
        assert changed["services"]["wardrift"]["state"] == "empty"
        assert "Aster" not in json.dumps(changed) and "321" not in json.dumps(changed)
        second = run(source, page, FETCH, service="wardrift")["services"]["wardrift"]
        assert second["owner"] == "Birch" and second["numbers"]["total"] == 0
        assert second["growth"] is None and len(second["history"]) == 1
        assert run(source, page, LOGOUT)["services"]["wardrift"]["state"] == "signed_out"
        assert source.calls == ["sign-in", "sign-in", "wardrift", "sign-in", "wardrift"]


def test_review_binds_accounts_inputs_and_revision(tmp_path):
    with desktop(tmp_path) as source:
        page = open_page(source)
        event = dict(page, id=FETCH, request={"service": "all"})
        assert source.client.post(INVOKE, json=event).status_code == 403
        assert source.app.test_client().post(INVOKE, json=event).status_code == 401
        assert post(source, dict(event, request={"service": "other"})).status_code == 400
        assert post(source, dict(event, id=CACHE, revision=page["revision"] + 1)).status_code == 409
        review = post(source, event)
        assert review.status_code == 428
        source.settings["uploads"]["wigle_token"] = "sample-second"
        assert post(source, event, review.json["decision"]).status_code == 403
        event = dict(page, id=LOGIN, request={"username": "first", "password": "sample-pass"})
        review = post(source, event)
        assert review.status_code == 428
        event["request"]["username"] = "second"
        assert post(source, event, review.json["decision"]).status_code == 403
        assert post(source, dict(event, revision=page["revision"] + 1)).status_code == 409
        assert source.calls == []


def browser(source, message):
    if "inputs" in message:
        inputs = message["inputs"]
        source.now += inputs.get("advance", 0)
        source.offline = inputs.get("offline", source.offline)
        source.wifi = inputs.get("wifi", source.wifi)
        source.standings = inputs.get("standings", source.standings)
        if "warsOwner" in inputs:
            source.settings["uploads"]["wdgwars_token"] = "sample-" + inputs["warsOwner"]
        if "owner" in inputs:
            source.settings["uploads"]["wigle_token"] = "sample-" + inputs["owner"]
        if inputs.get("expire"):
            source.app.extensions["cc_field"].device_manager._devices.clear()
        return source.calls
    assert message["path"] in (PAGE, COMMANDS, INVOKE) or message["path"].startswith("/work/assets/")
    with source.client.open(**message) as reply:
        return dict(status=reply.status_code, contentType=reply.content_type, body=reply.get_data(as_text=True))


if __name__ == "__main__":
    with desktop(Path(tempfile.mkdtemp())) as client:
        print(json.dumps(PAGE), flush=True)
        for line in sys.stdin:
            print(json.dumps(browser(client, json.loads(line))), flush=True)
