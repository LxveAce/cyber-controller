"""The Macros page over standard input and output, with its files in a temporary folder."""

import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from src.security import secure_store, win_acl
from tests.test_macro_catalog import macro
from tests.workspace.bench import workspace_app
from tests.workspace.panel_shell import respond
from tests.workspace.test_dispatch import sign_in

START = {
    "ap_scan": macro("AP scan", ("scanap", "stopscan")),
    "join_lab": macro("Join lab", ("select -a 0", "join -a 0 -p {{PASSWORD}}")),
    "loud": macro("Loud", ("attack -t deauth",)),
}


def tell(folder, event):
    """Change a file as another program would, and say what the files hold."""
    for stem, body in event.get("put", {}).items():
        text = json.dumps({**body, "created_at": "2026-01-02T00:00:00+00:00"})
        (folder / f"{stem}.json").write_text(text, encoding="utf-8")
    return {path.stem: json.loads(path.read_text(encoding="utf-8"))
            for path in folder.glob("*.json") if path.name != ".seeded.json"}


if __name__ == "__main__":
    owned = win_acl.Protection("", True, False)
    with (TemporaryDirectory() as root, patch.dict(os.environ, CC_DATA_DIR=root),
          patch.object(secure_store, "enabled", lambda: False),
          patch.object(win_acl, "secure_dir", return_value=owned), workspace_app() as app):
        folder = Path(root) / "macros"
        tell(folder, {"put": START})
        client, _ = sign_in(app)
        for line in sys.stdin:
            request = json.loads(line)
            if request.get("headers", {}).get("origin") == "https://workspace.invalid":
                request["headers"]["origin"] = "http://localhost"
            print(json.dumps(tell(folder, request["tell"]) if "tell" in request
                             else respond(client, request)), flush=True)
