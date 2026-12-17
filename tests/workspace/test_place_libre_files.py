"""Production files from https://registry.npmjs.org/maplibre-gl/-/maplibre-gl-6.22.0.tgz."""

import hashlib
from pathlib import Path

from tests.workspace.test_wire_frames import offline

NPM_INTEGRITY = (
    "sha512-lJvy2ribYNUFdCkhbQd2O4vxIFXMidCwvmGb9t8YVoghX9OEjjr4aerE55heC0QbjkQ7Ajby2U7zjBj4jcxCNg=="
)
LIBRE = Path(__file__).resolve().parents[2] / "src/ui/web/static/maps/libre"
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


def test_workspace_serves_exact_production_files():
    assert {p.name for p in LIBRE.iterdir()} == FILES.keys()
    with offline() as (client, _):
        for name, (length, mime, digest) in FILES.items():
            with client.get("/api/work/maps/assets/libre/" + name) as response:
                assert response.status_code == 200
                assert response.mimetype == mime
                assert len(response.data) == length
                assert hashlib.sha256(response.data).hexdigest() == digest, NPM_INTEGRITY


def test_sibling_worker_and_notices():
    main = (LIBRE / "maplibre-gl.mjs").read_text("utf-8")
    worker = (LIBRE / "maplibre-gl-worker.mjs").read_text("utf-8")
    for code in (main, worker):
        assert "3-Clause BSD" in code and "v6.22.0/LICENSE.txt" in code
        assert "maplibre-gl-shared.mjs" not in code
    exports = main.rsplit("export{", 1)[1].split("}", 1)[0]
    for name in ("Map", "addProtocol", "removeProtocol", "setWorkerUrl"):
        assert " as " + name in exports
    assert "maplibre-gl-worker.mjs" in main and "import.meta.url" in main
    assert "self.worker=" in worker
    notice = (LIBRE / "LICENSE.txt").read_text("utf-8")
    for holder in ("MapLibre contributors", "Mapbox", "Evan Wallace", "Mike Bostock"):
        assert holder in notice
