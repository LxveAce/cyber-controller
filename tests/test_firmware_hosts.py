"""Download destinations and redirects, with the network replaced below each URL check."""

import ast
import hashlib
import inspect
import urllib.error
import urllib.request
from dataclasses import FrozenInstanceError
from email.message import Message
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock
from urllib.response import addinfourl

import pytest
import requests

from src.core import downloads, flash_core, os_catalog, tails
from src.core.backends import adb_backend as adb
from src.core.backends import sd_backend as sd

GITHUB = {"api.github.com", "github.com", "raw.githubusercontent.com",
          "objects.githubusercontent.com"}
TAILS = {"tails.net", "download.tails.net", "tails.boum.org", "dl.amnesia.boum.org"}
OS_ONLY = {"cdimage.kali.org", "archlinux.org", "www.archlinux.org",
           "geo.mirror.pkgbuild.com", "deb.parrot.sh"}
EXPECTED = {
    "FIRMWARE": (flash_core, GITHUB, {".githubusercontent.com"}),
    "ORBIC": (adb, GITHUB, {".githubusercontent.com"}),
    "PI": (sd, GITHUB | {"kali.download"}, {".githubusercontent.com", ".kali.download"}),
    "TAILS": (tails, TAILS, {".tails.net", ".boum.org"}),
    "OS": (os_catalog, TAILS | OS_ONLY | {"kali.download"},
           {".tails.net", ".boum.org", ".kali.org", ".archlinux.org",
            ".mirror.pkgbuild.com", ".parrot.sh"}),
}
EXACT = set.union(*(hosts for _, hosts, _ in EXPECTED.values()))
SUFFIXES = set.union(*(suffixes for _, _, suffixes in EXPECTED.values()))


@pytest.mark.parametrize("name", EXPECTED)
def test_caller_has_no_local_policy_and_delegates_to_its_purpose(name, monkeypatch):
    module, _, _ = EXPECTED[name]
    tree = ast.parse(inspect.getsource(module))
    literals = {node.value for node in ast.walk(tree) if isinstance(node, ast.Constant)}
    assert not literals.intersection(EXACT | SUFFIXES)

    from src.core.firmware import fetch

    allowed = Mock(return_value=True)
    monkeypatch.setattr(fetch, "allowed", allowed)
    assert module._host_allowed("test.invalid") is True
    allowed.assert_called_once_with("test.invalid", purpose=fetch.Purpose[name])


REPO = "owner/images"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
MIRROR = "https://mirror.kali.download/releases/v2"


def _answer(status=200, body=b"{}", *, location=None):
    response = requests.Response()
    response.status_code = status
    response.raw = BytesIO(body)
    response.close = Mock(wraps=response.close)
    if location is not None:
        response.headers["Location"] = location
    return response


def _serve(monkeypatch, *responses, **expected):
    calls = []

    def get(url, **options):
        calls.append((url, options.get("allow_redirects")))
        assert options.get("allow_redirects") is False
        for key, value in expected.items():
            assert options[key] == value
        return responses[len(calls) - 1]

    monkeypatch.setattr(requests, "get", get)
    return calls


@pytest.mark.parametrize("target", [
    "https://archlinux.org/x", "http://github.com/x", "//outside.example/x", None, "", "  ",
    r"https://evil.example\@github.com/x", r"//evil.example\@github.com/x",
    r"https://evil.example\.kali.download/x",
])
def test_pi_release_stops_before_a_bad_redirect(monkeypatch, target):
    first = _answer(302, location=MIRROR)
    second = _answer(307, location=target)
    calls = _serve(monkeypatch, first, second, _answer())
    with pytest.raises(ValueError):
        sd._github_release_assets(REPO)
    assert calls == [(API, False), (MIRROR, False)]
    first.close.assert_called_once()
    second.close.assert_called_once()


def test_pi_release_resolves_against_current_url_and_returns_assets(monkeypatch):
    body = (b'{"tag_name":"v2","assets":[{"name":"pi.img","size":7,'
            b'"browser_download_url":"https://github.com/pi.img"}]}')
    replies = [_answer(301, location=MIRROR), _answer(308, location="current"), _answer(200, body)]
    calls = _serve(monkeypatch, *replies, headers=sd._UA, timeout=30)
    assert sd._github_release_assets(REPO) == (
        "v2", [{"name": "pi.img", "url": "https://github.com/pi.img", "size": 7, "release": "v2"}])
    assert calls == [(API, False), (MIRROR, False),
                     ("https://mirror.kali.download/releases/current", False)]
    for reply in replies:
        reply.close.assert_called_once()


@pytest.mark.parametrize("status, body, error", [
    (503, b"{}", requests.HTTPError),
    (200, b"{", requests.exceptions.JSONDecodeError),
    (200, b'{"assets":[{"browser_download_url":"https://tails.net/x"}]}', ValueError),
])
def test_pi_release_closes_on_error(monkeypatch, status, body, error):
    reply = _answer(status, body)
    calls = _serve(monkeypatch, reply)
    with pytest.raises(error):
        sd._github_release_assets(REPO)
    assert calls == [(API, False)]
    reply.close.assert_called_once()


@pytest.mark.parametrize("loop", [False, True])
def test_pi_release_follows_ten_redirects_at_most(monkeypatch, loop):
    replies = [_answer(302, location=API) for _ in range(10)]
    replies.append(_answer(303, location=API) if loop else _answer())
    calls = _serve(monkeypatch, *replies)
    if loop:
        with pytest.raises(ValueError, match="too many redirects"):
            sd._github_release_assets(REPO)
    else:
        assert sd._github_release_assets(REPO) == ("latest", [])
    assert calls == [(API, False)] * 11
    for reply in replies:
        reply.close.assert_called_once()


def test_host_membership_for_every_purpose():
    from src.core.firmware.fetch import HOSTS, Purpose, allowed

    assert {purpose.name for purpose in Purpose} == EXPECTED.keys()
    assert HOSTS.keys() == set(Purpose)
    for purpose in Purpose:
        module, exact, suffixes = EXPECTED[purpose.name]
        row = HOSTS[purpose]
        assert isinstance(row.exact, frozenset) and row.exact == exact
        assert isinstance(row.suffixes, tuple) and set(row.suffixes) == suffixes
        accepted = exact | {"mirror" + suffix for suffix in suffixes}
        for host in EXACT | {"mirror" + suffix for suffix in SUFFIXES}:
            for value in (host, host.upper(), host + ":443", "user@" + host):
                assert allowed(value, purpose=purpose) is (host in accepted), (purpose, value)
                assert module._host_allowed(value) is (host in accepted), (purpose, value)
        for value in (None, "", "github.com@evil.com", "github.com.evil.com", "notgithub.com",
                      "notgithubusercontent.com", "nottails.net", "evilarchlinux.org"):
            assert not allowed(value, purpose=purpose), (purpose, value)
            assert not module._host_allowed(value), (purpose, value)


def test_host_policy_is_read_only():
    from src.core.firmware.fetch import HOSTS, Purpose

    row = HOSTS[Purpose.PI]
    with pytest.raises(FrozenInstanceError):
        row.exact = frozenset()
    with pytest.raises(TypeError):
        HOSTS[Purpose.PI] = row


def test_open_url_checks_the_first_address_and_keeps_its_purpose(monkeypatch):
    from src.core.firmware.fetch import Purpose, open_url

    reply = _answer(302, location=MIRROR)
    calls = _serve(monkeypatch, reply)
    for url in ("http://kali.download/x", "https://github.com/x", "https://kali.download/x"):
        with pytest.raises(ValueError):
            open_url(url, purpose=Purpose.OS, headers={}, timeout=30)
    assert calls == [("https://kali.download/x", False)]
    reply.close.assert_called_once()


def test_open_url_uses_the_prepared_address_for_the_first_get(monkeypatch):
    from src.core.firmware.fetch import Purpose, open_url

    calls = _serve(monkeypatch, _answer())
    url = "https://user@GitHub.com:443/release notes"
    with open_url(url, purpose=Purpose.PI, headers={}, timeout=30):
        assert calls == [("https://user@github.com:443/release%20notes", False)]


def _catalog_image(url, folder, on_line):
    entry = os_catalog.get_image("tails")
    entry.pinned = {"image_url": url}
    return os_catalog.prepare_os_image(entry, folder, on_line, online=False).image_path


def _pi_image(url, folder, on_line):
    from src.core.firmware.outcome import Refused

    asset = {"name": "file.img", "url": url}
    result = sd.obtain_image("raspyjack", asset, folder, on_line, network=True)
    if isinstance(result, Refused):
        assert result.why == "not allowed"
        raise ValueError(result.reason)
    return result.path


def _feed_image(url, folder, on_line):
    from src.core.firmware.outcome import Refused

    result = tails.obtain_image({"url": url}, folder, on_line, network=True)
    if isinstance(result, Refused):
        assert result.why == "not allowed"
        raise ValueError(result.reason)
    return result.path


@pytest.mark.parametrize("read, start, mirror, outside", [
    (_pi_image, "github.com", "mirror.kali.download", "archlinux.org"),
    (os_catalog._http_get_json, "archlinux.org", "kali.download", "mirror.kali.download"),
    (_catalog_image, "archlinux.org", "kali.download", "mirror.kali.download"),
    (tails._fetch_feed_json, "tails.net", "dl.amnesia.boum.org", "archlinux.org"),
    (_feed_image, "tails.net", "dl.amnesia.boum.org", "archlinux.org"),
])
@pytest.mark.parametrize("result", ["allowed", "outside", "http", "ambiguous"])
def test_image_and_metadata_redirects(monkeypatch, tmp_path, read, start, mirror, outside, result):
    if read in (_pi_image, _catalog_image, _feed_image):
        cache = tmp_path / "cache"
        cache.mkdir()
        monkeypatch.setattr(sd, "private_cache_dir", lambda *_: str(cache))
        tmp_path = tmp_path / "job"
        tmp_path.mkdir()
    url = f"https://{start}/file.img"
    hop = f"https://{mirror}/redirect"
    target = {
        "allowed": f"https://{mirror}/file.img",
        "outside": f"https://{outside}/file.img",
        "http": f"http://{mirror}/file.img",
        "ambiguous": rf"https://evil.example\@{start}/file.img",
    }[result]
    body = b'{"version":2}'
    final = _answer(200, body)
    if read is _pi_image:
        final.headers["Content-Length"] = str(len(body))
    calls = _serve(monkeypatch, _answer(302, location=hop), _answer(307, location=target), final)
    metadata = read in (os_catalog._http_get_json, tails._fetch_feed_json)
    args = (url,) if metadata else (url, str(tmp_path), lambda _: None)
    if result == "allowed":
        value = read(*args)
        if metadata:
            assert value == {"version": 2}
        else:
            assert Path(value).read_bytes() == body
        assert calls == [(url, False), (hop, False), (target, False)]
    else:
        with pytest.raises(ValueError):
            read(*args)
        assert calls == [(url, False), (hop, False)]
        assert not list(tmp_path.iterdir())


# Capture the redirect handlers before the offline fixture replaces the firmware opener.
OPENERS = {module: module._OPENER for module in (flash_core, adb)}


@pytest.mark.parametrize("module", OPENERS)
@pytest.mark.parametrize("target", ["https://release-assets.githubusercontent.com/file",
                                    "https://kali.download/file", "http://github.com/file"])
def test_github_download_redirects(monkeypatch, tmp_path, module, target):
    url = "https://github.com/release/file"
    hop = "https://objects.githubusercontent.com/redirect"
    body = b"release file"
    calls = []

    def do_open(self, connection, req, **options):
        address = req.full_url
        calls.append(address)
        headers = Message()
        if address == target:
            reply = addinfourl(BytesIO(body), headers, address, 200)
            reply.msg = "OK"
        else:
            headers["Location"] = {url: hop, hop: target}[address]
            reply = addinfourl(BytesIO(), headers, address, 302)
            reply.msg = "Found"
        return reply

    monkeypatch.setattr(urllib.request.AbstractHTTPHandler, "do_open", do_open)
    monkeypatch.setattr(module, "_OPENER", OPENERS[module])
    monkeypatch.setattr(downloads, "folder", lambda: str(tmp_path))
    lines = []

    def download():
        if module is flash_core:
            return flash_core.download_to(url, str(tmp_path), "file.bin", lines.append)
        asset = {"name": "file.zip", "browser_download_url": url, "size": len(body)}
        with adb._kept_archive(asset, "v2", hashlib.sha256(body).hexdigest(), lines.append) as path:
            return path

    if target.startswith("https://release-assets."):
        assert Path(download()).read_bytes() == body
        assert calls == [url, hop, target]
    else:
        with pytest.raises(urllib.error.HTTPError, match="refusing redirect"):
            download()
        assert calls == [url, hop]
        assert not list(tmp_path.iterdir())
