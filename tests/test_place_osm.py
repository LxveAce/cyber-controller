"""Reviewed interactive streets through the workspace, with a synthetic HTTPS peer."""

import json
import struct
import zlib
from dataclasses import replace
from email.utils import formatdate
from http.client import HTTPResponse
from io import BytesIO
from unittest.mock import Mock, patch

import pytest
from flask import request

from src.core.geo.place_osm import POLICY, Live, OsmClient, Review, View
from src.ui.web.workspace.kit import bindings, providers
from src.ui.web.workspace.kit.registry import Registry
from src.version import __version__
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_place_host import MAP, ROOT, scope, signed_request
from tests.workspace.test_registry import command
from tests.workspace.test_wire_frames import offline

START = "streets.start"
URL = ROOT + "interactive"
NOW = 1800000000
INITIAL = View(1, (1, 5, 10, 20), 2, "select")


def png(gray):
    def chunk(name, content):
        return (struct.pack(">I", len(content)) + name + content
                + struct.pack(">I", zlib.crc32(name + content)))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 256, 256, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress((b"\0" + bytes([gray]) * 256) * 256))
            + chunk(b"IEND", b""))


PNG = png(0)
OTHER = png(42)


class Peer:
    def __init__(self):
        self.now = 0
        self.opens = []
        self.calls = []
        self.replies = []
        self.at_connect = Mock()
        self.at_response = Mock()
        self.osm = OsmClient(connection=self.connect, clock=lambda: self.now,
                             wall=lambda: NOW + self.now, sleep=self.advance)

    def advance(self, seconds):
        self.now += seconds

    def connect(self, host, timeout):
        self.opens.append((host, timeout))
        return Mock(connect=self.at_connect, request=self.send, getresponse=self.receive)

    def send(self, method, path, headers):
        self.calls.append((self.now, method, path, headers))

    def receive(self):
        self.at_response()
        response = HTTPResponse(Mock(makefile=Mock(return_value=BytesIO(self.replies.pop(0)))))
        response.begin()
        return response

    def reply(self, status=200, body=PNG, **headers):
        if status != 200:
            body = b""
        fields = {"Content-Type": "image/png", "Content-Length": str(len(body))} | headers
        wire = "".join(f"{k}: {v}\r\n" for k, v in fields.items())
        self.replies.append(f"HTTP/1.1 {status} Test\r\n{wire}\r\n".encode() + body)

    def open_map(self):
        boot = bootstrap(self.client, MAP + "?pane=files")[1]
        self.headers = scope(boot) | self.csrf | {
            "Origin": "http://localhost", "Referer": "http://localhost/"}
        self.event = dict(id=START, documentId=boot["documentId"], revision=boot["revision"],
                          request={}, registryRevision=self.client.get(COMMANDS).json["revision"])
        with signed_request(self.client) as places:
            self.places = places
            places.clock = lambda: self.now
            access = places.access(boot["documentId"])
        self.review = Review(access, "http://localhost/", INITIAL, True, 45, 12, 1 << 20, 4)
        self.live = Live(access, INITIAL, POLICY, True, True, False, False)

    def challenge(self):
        challenge = self.client.post(INVOKE, headers=self.headers, json=self.event)
        assert challenge.status_code == 428
        return self.headers | {"X-Workspace-Decision": challenge.json["decision"],
                               "X-Workspace-Confirm": "true"}

    def start(self, expected=200, **changes):
        self.review = replace(self.review, **changes)
        reply = self.client.post(INVOKE, headers=self.challenge(), json=self.event)
        assert reply.status_code == expected
        if expected == 200:
            self.token = reply.json["result"]

    def post(self, *, headers=None, **changes):
        view = self.live.view
        batch = dict(grant=self.token, bounds=view.bounds, zoom=view.zoom, view=view.revision,
                     keys=[[2, 2, 1]], manual=True, foreground=True)
        return self.client.post(URL, headers=headers or self.headers, json=batch | changes)

    def pan(self, **changes):
        n = self.live.view.revision + 1
        self.live = replace(self.live, view=replace(View(n, (1, 5, 10 + n, 20), 2, "pan"),
                                                    **changes))

    def display(self):
        result = self.post()
        assert result.status_code == 200
        headers = self.headers | {"X-Map-Lease": result.json["tiles"][0]}
        image = self.client.get(ROOT + "raster", headers=headers)
        assert image.status_code == 200 and image.cache_control.no_store
        return image.data


@pytest.fixture
def peer(tmp_path):
    peer = Peer()
    start = command(id=START, handler=START, page="map", prerequisites=[], shortcut=None,
                    dangerClass=["SHARES", "WRITES"], requestSchema={})
    registry = Registry([dict(version=1, commands=[start])], pages={"map"}, roles={"operator"},
                        contexts={"document"}, capabilities=set(), handlers={START})
    book = bindings.Catalogue([], registry, {}, {}, {START: "map-files"}, {})
    folder = tmp_path / "handlers"
    folder.mkdir()
    binding = dict(scope="map-files", id=START, classes=start["dangerClass"])
    (folder / "wire_place_online.json").write_text(json.dumps({"bindings": [binding]}))

    def issue(call):
        assert request.host_url == "http://localhost/"
        return peer.osm.grant(peer.places, call, peer.review, current=lambda: peer.live)

    issue.subjects = lambda call: (peer.review.subject(),)
    with (patch.object(providers, "ROOT", tmp_path),
          patch.object(bindings, "catalogue", return_value=book),
          patch.object(bindings.Catalogue, "bind", return_value={START: issue}),
          offline() as (peer.client, peer.csrf)):
        peer.open_map()
        yield peer


def test_fresh_revalidated_and_replaced_in_private_partition(peer):
    peer.start()
    assert not peer.opens
    modified = formatdate(NOW - 500, usegmt=True)
    peer.reply(**{"Cache-Control": "private, max-age=10, must-revalidate",
                  "Age": "3", "ETag": '"first"', "Last-Modified": modified})
    assert peer.display() == PNG
    assert peer.opens == [("tile.openstreetmap.org", 3)]
    identity = {
        "Accept": "image/png", "Accept-Encoding": "identity", "Referer": "http://localhost/",
        "User-Agent": f"CyberController/{__version__} "
                      "(+https://github.com/LxveAce/cyber-controller/issues)",
    }
    assert peer.calls == [(0, "GET", "/2/2/1.png", identity)]
    peer.advance(6)
    peer.pan()
    assert peer.display() == PNG and len(peer.calls) == 1
    peer.advance(1)
    peer.pan()
    peer.reply(304, **{"Cache-Control": "max-age=4"})
    assert peer.display() == PNG
    conditional = identity | {"If-None-Match": '"first"', "If-Modified-Since": modified}
    assert peer.calls[-1] == (7, "GET", "/2/2/1.png", conditional)
    peer.advance(3)
    peer.pan()
    assert peer.display() == PNG and len(peer.calls) == 2
    peer.advance(1)
    peer.pan()
    peer.reply(body=OTHER, **{"Cache-Control": "max-age=30"})
    assert peer.display() == OTHER
    assert peer.calls[-1] == (11, "GET", "/2/2/1.png", conditional)
    peer.open_map()
    peer.start()
    assert peer.display() == OTHER and len(peer.calls) == 3
    with peer.client.session_transaction() as session:
        session["user"] = "another"
    peer.open_map()
    peer.start()
    peer.reply()
    assert peer.display() == PNG and peer.calls[-1][3] == identity


def test_expires_date_age_and_last_modified_only(peer):
    peer.start()
    date = formatdate(NOW - 8, usegmt=True)
    peer.reply(Date=date, Expires=formatdate(NOW + 2, usegmt=True), **{"Last-Modified": date})
    assert peer.display() == PNG
    peer.pan()
    peer.advance(1)
    assert peer.display() == PNG and len(peer.calls) == 1
    peer.pan()
    peer.advance(1)
    peer.reply(304, ETag='"new"', **{"Cache-Control": "max-age=0"})
    assert peer.display() == PNG and peer.calls[-1][3]["If-Modified-Since"] == date
    peer.pan()
    peer.reply(304, **{"Cache-Control": "no-store"})
    assert peer.display() == PNG and peer.calls[-1][3]["If-None-Match"] == '"new"'
    peer.pan()
    peer.reply(body=OTHER)
    assert peer.display() == OTHER
    assert not {"If-None-Match", "If-Modified-Since"} & peer.calls[-1][3].keys()


def test_cache_pressure_leaves_room_for_new_views(peer, monkeypatch):
    monkeypatch.setattr("src.core.geo.place_osm._CACHE_BYTES", len(PNG))
    peer.start()
    peer.reply(**{"Cache-Control": "max-age=30"})
    assert peer.display() == PNG
    peer.pan(bounds=(-10, 5, -1, 20))
    peer.reply(**{"Cache-Control": "max-age=30"})
    assert peer.post(keys=[[2, 1, 1]]).status_code == 200
    peer.pan()
    peer.reply()
    assert peer.display() == PNG and len(peer.calls) == 3


def test_superseded_response_cannot_be_leased_or_cached(peer):
    peer.start(byte_limit=2 << 20)
    peer.reply(**{"Cache-Control": "max-age=30"})
    peer.at_response.side_effect = peer.pan
    assert peer.post().status_code == 503
    peer.at_response.side_effect = None
    peer.reply(body=OTHER)
    assert peer.display() == OTHER and len(peer.calls) == 2


@pytest.mark.parametrize("directive, vary, validate", [
    ("public, NO-STORE, max-age=60", "Accept-Encoding", False),
    ("max-age=60", "*", False), ("max-age=60", "Referer", False),
    ("no-cache, max-age=600", "Accept-Encoding", True),
    ("max-age=0", "Accept", True), ("max-age=bad", "Accept", True),
])
def test_storage_restrictions_and_no_bypass(peer, directive, vary, validate):
    peer.start()
    peer.reply(ETag='W/"x"', Vary=vary, **{"Cache-Control": directive})
    assert peer.display() == PNG
    peer.pan()
    peer.reply(body=OTHER)
    assert peer.display() == OTHER
    headers = peer.calls[-1][3]
    assert ("If-None-Match" in headers) is validate
    assert not {"Cache-Control", "Pragma", "Cookie", "Authorization"} & headers.keys()


def test_exact_review_no_restore_or_replay(peer):
    headers = peer.challenge()
    peer.review = replace(peer.review, byte_limit=1024)
    assert peer.client.post(INVOKE, headers=headers, json=peer.event).status_code == 403
    headers = peer.challenge()
    assert peer.client.post(INVOKE, headers=headers, json=peer.event).status_code == 200
    assert peer.client.post(INVOKE, headers=headers, json=peer.event).status_code == 403
    peer.token = "saved-setting"
    assert peer.post().status_code == 403 and not peer.opens


def test_reject_wrong_endpoint_origin_scope_and_limits(peer):
    original = peer.review
    for change in [dict(endpoint=url) for url in (
        "http://tile.openstreetmap.org/{z}/{x}/{y}.png",
        "https://tile.openstreetmap.org.invalid/{z}/{x}/{y}.png",
        "https://tile.openstreetmap.de/{z}/{x}/{y}.png",
        "https://a.basemaps.cartocdn.com/{z}/{x}/{y}.png",
    )] + [dict(origin="https://foreign.invalid/"), dict(origin="http://localhost/private"),
          dict(origin="http://localhost:99999/"), dict(ttl=301), dict(per_second=True),
          dict(per_second=0), dict(policy="changed"), dict(access=replace(original.access,
                                                                         local=False))]:
        peer.review = original
        peer.start(expected=503, **change)
    assert not peer.opens


def test_web_evidence_and_visible_batch_only(peer):
    peer.start()
    for change in ({"Referer": None}, {"Origin": None}, {"Origin": "https://elsewhere.invalid"},
                   {"Referer": "http://localhost/path"}, {"Referer": "http://localhost:80/"},
                   {"Sec-Fetch-Site": "cross-site"}, {"X-CSRF-Token": ""},
                   {"X-Forwarded-For": "192.0.2.2"}):
        headers = {k: v for k, v in (peer.headers | change).items() if v is not None}
        assert peer.post(headers=headers).status_code == 403
    for change in (dict(manual=False), dict(foreground=False), dict(keys=[[2, 1, 1]]),
                   dict(keys=[[3, 4, 3]]), dict(keys=[[2, 2, True]]), dict(prefetch=True),
                   dict(keys=[[2, 2, 1]] * 2), dict(url="https://elsewhere.invalid/"),
                   dict(keys=[[4, n % 16, n // 16] for n in range(65)], zoom=4,
                        bounds=[-180, -85, 180, 85])):
        assert peer.post(**change).status_code == 400
    assert peer.post(bounds=[1, 5, 11, 20]).status_code == 403
    assert peer.post().status_code == 409
    assert peer.post(view=2).status_code == 403
    assert not peer.opens


@pytest.mark.parametrize("action", ["fit", "playback", "follow", "resize", "export", "sweep"])
def test_automated_view_cannot_be_made_manual_by_post(peer, action):
    peer.start()
    peer.pan(action=action)
    assert peer.post().status_code == 403 and not peer.opens


def test_manual_wrap_rate_request_limit_and_replay(peer):
    peer.start(requests=2)
    peer.pan(bounds=(170, 5, -170, 20))
    peer.reply()
    peer.reply()
    keys = [[2, 3, 1], [2, 0, 1]]
    assert peer.post(keys=keys).status_code == 200
    assert peer.post(keys=keys).status_code == 409
    peer.pan()
    assert peer.post().status_code == 409
    assert [(t, path) for t, _, path, _ in peer.calls] == [(0, "/2/3/1.png"), (.25, "/2/0/1.png")]


def test_first_view_only_and_expiry(peer):
    peer.start(navigate=False)
    peer.pan()
    assert peer.post().status_code == 403
    peer.open_map()
    peer.start()
    peer.advance(45)
    assert peer.post().status_code == 403 and not peer.opens


@pytest.mark.parametrize("change", [
    dict(foreground=False), dict(screen_safe=True), dict(locked=True), dict(outbound=False),
    dict(policy="expired"),
])
def test_loss_of_authority_stops_even_fresh_hits(peer, change):
    peer.start()
    peer.reply(**{"Cache-Control": "max-age=300"})
    assert peer.display() == PNG
    peer.pan()
    before = peer.live
    peer.live = replace(before, **change)
    assert peer.post().status_code == 403
    peer.live = before
    peer.pan()
    assert peer.post().status_code == 403 and len(peer.calls) == 1


def test_lock_before_send_and_revoke_before_publication(peer):
    peer.start()
    peer.at_connect.side_effect = lambda: setattr(peer, "live", replace(peer.live, locked=True))
    assert peer.post().status_code == 503 and not peer.calls
    peer.at_connect.side_effect = None
    peer.open_map()
    peer.start()
    peer.at_response.side_effect = lambda: peer.places.revoke(peer.live.access.user)
    peer.reply(**{"Cache-Control": "max-age=500"})
    assert peer.post().status_code == 503
    peer.pan()
    assert peer.post().status_code == 403
    peer.at_response.side_effect = None
    peer.open_map()
    peer.start()
    peer.reply(body=OTHER)
    assert peer.display() == OTHER and len(peer.calls) == 2


@pytest.mark.parametrize("retry", ["15", formatdate(NOW + 15, usegmt=True)])
def test_throttle_survives_new_grants_and_never_auto_retries(peer, retry):
    peer.start()
    peer.reply(429, **{"Retry-After": retry})
    assert peer.post().status_code == 503
    peer.pan()
    assert peer.post().status_code == 403
    peer.open_map()
    peer.advance(14)
    peer.start(expected=503)
    peer.advance(1)
    peer.start()
    assert len(peer.calls) == 1
    peer.reply()
    assert peer.display() == PNG


@pytest.mark.parametrize("status, headers", [
    (302, {"Location": "https://foreign.invalid/"}), (403, {}), (503, {}), (304, {}),
    (200, {"Content-Length": str(len(PNG) + 1)}), (200, {"Content-Type": "text/html"}),
    (200, {"Content-Encoding": "gzip"}), (200, {"Content-Length": "10000000"}),
])
def test_fail_closed_on_refusal_redirect_and_invalid_response(peer, status, headers):
    peer.start()
    peer.reply(status, **headers)
    result = peer.post()
    assert result.status_code == 503 and b"/2/2/1" not in result.data
    peer.pan()
    assert peer.post().status_code == 403 and len(peer.calls) == 1


def test_budget_stops_before_next_tile(peer):
    peer.start(byte_limit=len(PNG))
    peer.reply()
    assert peer.display() == PNG
    peer.pan()
    assert peer.post().status_code == 409 and len(peer.calls) == 1
