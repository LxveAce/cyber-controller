"""Compare the server's device picker with successive dashboard refreshes."""
import json
import shutil
import subprocess
from pathlib import Path
from xml.etree import ElementTree

import pytest
from jinja2 import Environment
from reform_views import WEB


def test_device_picker_matches_refresh_after_firmware_change():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not available to exercise the dashboard")

    source = (WEB / "templates/views/device-dash.html").read_text(encoding="utf-8")
    start = source.index('<tbody id="dash-devices"')
    end = source.index("</tbody>", start) + len("</tbody>")
    picker = Environment(autoescape=True).from_string(source[start:end])

    devices = [
        {"port": "one", "connected": True, "firmware": " <b>Zulu</b> "},
        {"port": "two", "connected": False, "firmware": None},
        {"port": "three", "connected": True, "firmware": "__proto__"},
        {"port": "four", "connected": False, "firmware": "<b>Zulu</b>", "name": "<img> & reader"},
        {"port": "five", "connected": False, "firmware": "  "},
        {"port": 'six"><img>', "connected": False},
    ]
    moved = [dict(d, firmware="__proto__") if d["port"] == "four" else d for d in devices]
    cases = []
    for inventory in (devices, moved, []):
        body = ElementTree.fromstring(picker.render(devices=inventory))
        rows = [[row.get("data-port"), "".join(row.itertext()).strip()] for row in body]
        cases.append({"devices": inventory, "rows": rows})

    subprocess.run(
        [node, str(Path(__file__).with_name("device_dash_groups.cjs"))],
        input=json.dumps(cases), encoding="utf-8", check=True, timeout=60,
    )
