"""Production files from https://registry.npmjs.org/maplibre-gl/-/maplibre-gl-6.22.0.tgz."""

import base64
import hashlib
import os
import re
import tarfile
from io import BytesIO
from pathlib import Path

import pytest

from src.ui.web.workspace.kit.place_resources import ASSETS
from tests.workspace.test_wire_frames import offline

NPM_INTEGRITY = (
    "sha512-lJvy2ribYNUFdCkhbQd2O4vxIFXMidCwvmGb9t8YVoghX9OEjjr4aerE55heC0QbjkQ7Ajby2U7zjBj4jcxCNg=="
)
LIBRE = Path(__file__).resolve().parents[2] / "src/ui/web/static/maps/libre"
ASSET_ROOT = "/api/work/maps/assets/libre/"
FILES = {
    "maplibre-gl.mjs": (1130566, "text/javascript",
                        "69aabd76b8f12c0ea23ad7baa1aa2450bf03779260c27cec184c17db25468dbc"),
    "maplibre-gl-worker.mjs": (
        524620, "text/javascript",
        "14531afed0d916ee11ae33d6be255a0ed815e705f4215cf7bf742c871290f850"),
    "maplibre-gl.css": (71387, "text/css",
                        "6ab12996c35314b14b2d5fdb0a151bc40c20a94a3b8ef02128c8e82202ce6cf2"),
    "LICENSE.txt": (5984, "text/plain",
                    "ee5fc05a0677eaf69601d2c7db0d9ecd6cc27c3abc1d0733bc9ed34707cf8ef2"),
}


def test_files_match_verified_npm_archive():
    path = os.environ.get("MAPLIBRE_GL_TGZ")
    if not path:
        pytest.skip("Set MAPLIBRE_GL_TGZ to the local maplibre-gl-6.22.0.tgz to verify provenance")
    data = Path(path).read_bytes()
    assert len(data) == 6_581_152
    assert "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode() == NPM_INTEGRITY
    with tarfile.open(fileobj=BytesIO(data), mode="r:gz") as archive:
        for name in FILES:
            member = "package/LICENSE.txt" if name == "LICENSE.txt" else "package/dist/" + name
            with archive.extractfile(member) as source:
                assert source.read() == (LIBRE / name).read_bytes(), name


def test_workspace_serves_exact_production_files():
    assert {p.name for p in LIBRE.iterdir()} == FILES.keys()
    catalog = {key.removeprefix("libre/") for key in ASSETS if key.startswith("libre/")}
    assert catalog == FILES.keys()
    with offline() as (client, _):
        for name, (length, mime, digest) in FILES.items():
            with client.get(ASSET_ROOT + name) as response:
                assert response.status_code == 200
                assert response.mimetype == mime
                assert response.headers["X-Content-Type-Options"] == "nosniff"
                assert len(response.data) == length
                assert hashlib.sha256(response.data).hexdigest() == digest, name
        for name in ("maplibre-gl-dev.mjs", "maplibre-gl-worker-dev.mjs",
                     "maplibre-gl-shared.mjs", "maplibre-gl.mjs.map"):
            assert client.get(ASSET_ROOT + name).status_code == 404


def test_sibling_worker_and_notices():
    main = (LIBRE / "maplibre-gl.mjs").read_text("utf-8")
    worker = (LIBRE / "maplibre-gl-worker.mjs").read_text("utf-8")
    for code in (main, worker):
        assert "3-Clause BSD" in code and "v6.22.0/LICENSE.txt" in code
        assert "maplibre-gl-shared.mjs" not in code
    exports = main.rsplit("export{", 1)[1].split("}", 1)[0].split(",")
    names = {item.rsplit(" as ", 1)[-1] for item in exports}
    assert {"Map", "addProtocol", "removeProtocol", "setWorkerUrl"} <= names
    assert "`maplibre-gl-worker.mjs`" in main and "import.meta.url" in main
    assert re.search(r"new Worker\(\w+,\{type:`module`\}\)", main)
    assert "self.worker=" in worker
    notice = (LIBRE / "LICENSE.txt").read_text("utf-8")
    for holder in ("MapLibre contributors", "Mapbox", "Evan Wallace", "Mike Bostock"):
        assert holder in notice
