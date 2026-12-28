from unittest.mock import patch

from src.core.macro_catalog import MAX_FILE_BYTES
from src.ui.web import macro_api
from tests import test_web_macro_api as macros
from tests.test_macro_catalog import macro
from tests.test_web_firmware_files_api import NotToBeRead

_creds, rig, settings, folder, recorder, web = (
    macros._creds, macros.rig, macros.settings, macros.folder, macros.recorder, macros.web)

IMPORT = "/api/macros/import"
DRAFT = macro("Help", commands=("help",))
SAVED = {**DRAFT, "created_at": "2025-01-01T00:00:00+00:00"}


def test_header_token_leaves_the_saved_macro_for_import(web):
    response = web.post(IMPORT, SAVED)

    assert response.status_code == 200
    assert response.get_json() == {"macro": DRAFT, "dangerous": False}


def test_token_in_the_file_is_refused_before_import(web):
    with patch.object(macro_api, "_import_draft", wraps=macro_api._import_draft) as parse:
        response = web.client.post(IMPORT, json={**SAVED, "_csrf": macros.HDR["X-CSRF-Token"]})

    assert response.status_code == 403, response.get_json()
    parse.assert_not_called()


def test_missing_token_is_refused_without_reading_the_file(web):
    response = web.client.post(IMPORT, json=SAVED, environ_overrides={"wsgi.input": NotToBeRead()})

    assert response.status_code == 403


def test_oversized_file_with_header_token_is_still_refused(web):
    response = web.client.post(IMPORT, data=b"x" * (MAX_FILE_BYTES + 1),
                               content_type="application/json", headers=macros.HDR)

    assert response.status_code == 413
    assert b"The data value transmitted exceeds the capacity limit." in response.data


def test_import_explains_its_limit_when_the_server_allows_a_larger_body(web, monkeypatch):
    blob = b"x" * (MAX_FILE_BYTES + 1)
    monkeypatch.setitem(web.app.config, "MAX_CONTENT_LENGTH", len(blob))
    response = web.client.post(IMPORT, data=blob, content_type="application/json",
                               headers=macros.HDR)

    assert response.status_code == 413
    assert response.get_json() == {"error": "too_large", "message": "The macro file is too large."}
