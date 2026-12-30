"""A desktop test client with a temporary login, count and gate."""

import json
import sys
import tempfile
from pathlib import Path

import pytest

from tests.support.gate_home import GateHome
from tests.workspace.bench import signed_in, workspace_app
from tests.workspace.panel_shell import respond

if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as root, pytest.MonkeyPatch.context() as changes:
        GateHome.make(Path(root), changes)
        changes.setenv("CC_DATA_DIR", root)
        changes.setenv("CC_WEB_USER", "first")
        changes.setenv("CC_WEB_PASS", " test current ")
        with workspace_app(specimen=False) as app:
            client = signed_in(app, "access").client
            for line in sys.stdin:
                request = json.loads(line)
                if request.get("tell") == "network":
                    app.extensions["cc_field"].local_only = False
                    print("true", flush=True)
                else:
                    print(json.dumps(respond(client, request)), flush=True)
