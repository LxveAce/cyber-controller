"""Run the signed-in Wi-Fi page for headless tests over standard input and output."""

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
        assert path in ("/work/scan/wifi", "/api/work/commands") or path.startswith("/work/assets/")
        response = client.get(path, headers=request["headers"])
    with response:
        return dict(status=response.status_code, contentType=response.content_type,
                    body=response.get_data(as_text=True))


if __name__ == "__main__":
    with TemporaryDirectory() as folder, desktop(Path(folder)) as page:
        page.stop(page.start("SIM8"))
        for line in sys.stdin:
            print(json.dumps(respond(page.client, json.loads(line))), flush=True)
