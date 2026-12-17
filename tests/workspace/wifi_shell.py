"""Run signed-in survey pages for headless tests over standard input and output."""

import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from tests.workspace.test_wire_wifi_survey import desktop


def respond(client, request):
    path = request["path"]
    if path == "/api/work/invoke":
        response = client.post(path, headers=request["headers"], data=request["body"])
    else:
        assert path in ("/work/scan/wifi", "/work/scan/ble", "/api/work/commands") or path.startswith(
            "/work/assets/")
        response = client.get(path, headers=request["headers"])
    with response:
        return dict(status=response.status_code, contentType=response.content_type,
                    body=response.get_data(as_text=True))


if __name__ == "__main__":
    ble = sys.argv[1:] == ["ble"]
    path = "/work/scan/ble" if ble else "/work/scan/wifi"
    mode = "persistent" if ble else None
    with TemporaryDirectory() as folder, desktop(Path(folder), page_path=path, history_mode=mode) as page:
        if not ble:
            page.stop(page.start("COM8"))
        for line in sys.stdin:
            reply = respond(page.client, json.loads(line))
            if ble and reply["status"] == 200 and reply["contentType"] == "application/json":
                response = json.loads(reply["body"])
                if response.get("id") == "ble.startSurvey":
                    page.wait_for_row(response["result"]["runId"])
                if response.get("id") == "ble.stopSurvey":
                    page.wait_for_end(response["result"]["runId"])
            print(json.dumps(reply), flush=True)
