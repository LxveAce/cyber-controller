from functools import wraps
from types import SimpleNamespace

import pytest
from flask import Flask, request

from src.core.field.sdr import SpectrumBin, SpectrumResult
from src.core.sdr import discovery, spectrum
from src.ui.web import sdr_api


URL = "/api/sdr/spectrum"


@pytest.fixture
def client(monkeypatch, tmp_path):
    def offline(*args, **kwargs):
        pytest.fail("Saved sweeps must not use a radio service or start a program")

    def signed_in(view):
        @wraps(view)
        def checked(**kwargs):
            if not request.headers.get("Signed-In"):
                return {}, 401
            return view(**kwargs)
        return checked

    monkeypatch.setattr(spectrum.install, "sdr_dir", lambda: tmp_path)
    monkeypatch.setattr(discovery, "list_receivers", offline)
    monkeypatch.setattr(spectrum.runner, "run_program", offline)
    ctx = SimpleNamespace(requires_auth=signed_in, requires_csrf=lambda view: view,
                          service=offline, starting=offline)
    app = Flask(__name__)
    app.testing = True
    sdr_api.register(app, ctx)
    client = app.test_client()
    client.environ_base["HTTP_SIGNED_IN"] = "yes"
    return client


def save_sweep(key, receiver, when, hz, power):
    cell = SpectrumBin(hz, 100_000, power)
    result = SpectrumResult(key, receiver, 88_000_000, 108_000_000, 100_000,
                            ((when, (cell,)),), (cell,), "ended", "")
    spectrum.save(result)
    return result.to_json()


def test_library_and_detail_require_sign_in(client):
    guest = client.application.test_client()
    assert guest.get(URL).status_code == 401
    assert guest.get(URL + "/sample").status_code == 401
    assert client.get(URL).json["rows"] == []
    assert client.get(URL + "?cursor=-1").status_code == 400
    assert client.get(URL + "?limit=0").status_code == 400


def test_reopen_by_measurement_time_and_receiver_without_radio_services(client):
    latest = save_sweep("z", "rtlsdr:one", 200, 99_100_000, -40)
    first = save_sweep("a", "hackrf:two", 100, 99_200_000, -32)
    page = client.get(URL + "?limit=1").json
    assert page["has_more"] and page["next_cursor"] == 1
    assert page["rows"][0]["rows"] == 1
    assert page["rows"][0]["peaks"] == latest["peaks"]
    rest = client.get(URL + "?cursor=1&limit=1").json
    assert not rest["has_more"]
    rows = page["rows"] + rest["rows"]
    assert [(r["time_utc"], r["receiver_id"]) for r in rows] == [
        (200, "rtlsdr:one"), (100, "hackrf:two"),
    ]
    assert [client.get(URL + "/" + r["id"]).json for r in rows] == [latest, first]


def test_unreadable_entries_do_not_hide_valid_or_empty_sweeps(client, tmp_path):
    good = save_sweep("good", "rtlsdr:one", 0, 99_100_000, -40)
    spectrum.save(SpectrumResult("empty", "rtlsdr:one", 88_000_000, 108_000_000,
                                 100_000, (), (), "failed", "No samples."))
    folder = tmp_path / "spectrum"
    (folder / "broken.json").write_bytes(b'{"rows":[')
    (folder / "wrong.json").write_bytes((folder / "good.json").read_bytes())
    (folder / "large.json").write_bytes(b" " * (spectrum._MAX_SAVED_BYTES + 1))
    page = client.get(URL).json
    assert page["dropped"] == 3
    assert [(r["id"], r["time_utc"]) for r in page["rows"]] == [("good", 0), ("empty", None)]
    for key in ("broken", "wrong", "large", "gone"):
        assert client.get(URL + "/" + key).status_code == 404
    assert client.get(URL + "/good").json == good


def test_invalid_names_never_reach_the_store(monkeypatch):
    monkeypatch.setattr(spectrum.install, "sdr_dir", lambda: pytest.fail("Unexpected path access"))
    for key in ("../other", "other.json", "NUL", "com1", "LPT9", "a:b"):
        assert spectrum.load(key) is None
