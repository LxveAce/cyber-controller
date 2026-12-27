"""Send the page's requests to the real settings routes in an isolated home."""

import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

from flask import render_template

from src.config import loadout
from src.core.device_manager import DeviceManager
from tests.workspace.test_wire_appearance import workspace


def serve():
    home = Path(os.environ["CC_ISO_HOME"])
    assert home.resolve() == Path.home().resolve()
    root = home / "sample"
    root.mkdir(exist_ok=True)
    file = root / "settings.json"
    with (patch.dict(os.environ, CC_DATA_DIR=str(root)),
          patch.object(DeviceManager, "scan_ports", side_effect=AssertionError) as scan,
          workspace(root) as (app, client, headers)):
        for line in sys.stdin:
            item = json.loads(line)
            if "seed" in item:
                file.write_text(json.dumps(item["seed"]), encoding="utf-8")
                answer = {}
            elif "disk" in item:
                answer = json.loads(file.read_text(encoding="utf-8"))
            elif "template" in item:
                with app.test_request_context():
                    answer = render_template(
                        "views/settings.html", startup=loadout.workspace_loadout(None),
                        loadout_defaults=loadout.workspace_loadout(None),
                        loadout_choices=dict(tools=loadout.WORKSPACE_TOOLS,
                                             hardware=loadout.HARDWARE, firmwares=loadout.FIRMWARES))
            else:
                response = client.open("/api/settings", method=item["method"],
                                       headers=headers, json=item.get("body"))
                answer = dict(status=response.status_code, body=response.get_json())
            scan.assert_not_called()
            print(json.dumps(answer), flush=True)


if __name__ == "__main__":
    serve()
