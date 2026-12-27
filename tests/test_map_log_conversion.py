from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from src.core import wardrive
from src.core.storage import paths
from tests.test_web_map_files import CSV
from tests.workspace.test_drivefiles import opened


def test_local_conversion_route(tmp_path):
    log = tmp_path / "survey.csv"
    log.write_bytes(CSV.encode())
    url = "/api/maps/convert-file"
    kept = patch.object(paths, "kept", side_effect=lambda name: tmp_path / name)
    with opened(tmp_path) as desk, kept:
        def convert(**data):
            reply = desk.client.post(url, json=dict(path=str(log), **data), headers=desk.headers)
            assert reply.cache_control.no_store
            return reply

        digest = sha256(log.read_bytes()).hexdigest()
        analysis = convert(nodes=3)
        assert analysis.json["digest"] == digest and analysis.json["count"] == 1
        assert convert(nodes=0).status_code == 400
        assert convert(format="gpx", digest="stale").status_code == 409
        for kind in ("kml", "gpx", "geojson"):
            saved = Path(convert(format=kind, digest=digest).json["saved"])
            assert saved.parent == tmp_path / "map-exports"
            assert saved.read_bytes() == getattr(wardrive, "wigle_csv_to_" + kind)(CSV).encode()
