"""Compare the page and the masked monitor with actual terminal dictionaries."""
import json
import re
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from tests.workspace.test_wire_jobs import desktop

WEB = Path(__file__).resolve().parents[1] / "src/ui/web"
READER = WEB / "static/firmware_end.js"


def answers(cases):
    script = """
    const end = require(process.argv[1]);
    const cases = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
    process.stdout.write(JSON.stringify(cases.map(([kind, event, audience]) =>
      end(kind, event, audience))));
    """
    result = subprocess.run(
        ["node", "-e", script, str(READER)], check=True, capture_output=True,
        input=json.dumps(cases), encoding="utf-8",
    )
    return json.loads(result.stdout)


def test_terminal_events_match_public_sentences():
    pipeline = pytest.importorskip("src.core.firmware.pipeline")
    from src.core.firmware.outcome import NOT_KNOWN, Failed, Refused, Unknown, Written
    from src.core.firmware.toolrun import CutShort, Ended, NotSeenGone, StoppedBeforeStart

    from src.core.firmware.backend import Stages

    cases = []

    def add(kind, outcome):
        event = pipeline.Result(kind, outcome).as_event()
        for audience in ("page", "monitor"):
            cases.append((kind, event, audience))
            legacy = {k: v for k, v in event.items() if k not in {"opened", "observed"}}
            cases.append((kind, legacy, audience))

    stages = {"run": Stages(writing=("begun",), stopped_before=("before",))}
    for kind in ("flash", "flash-file", "restore", "erase", "backup"):
        for verified in (True, False):
            add(kind, Written(verified))
        add(kind, Refused("", "busy"))
        ends = [StoppedBeforeStart(), Ended(1, ("begun",))]
        if kind == "backup":
            ends.append(NotSeenGone(0, ()))
            add(kind, Failed("No backup was made."))
            for why in ("cancelled", "silent", "output held"):
                ends.extend(CutShort(why, (), gone) for gone in (False, True))
        else:
            for (how, observed), text in NOT_KNOWN.items():
                add(kind, Unknown(text, "cancelled" if how == "stopped" else "", observed))
            ends.extend([Ended(1, ("before",)), Ended(0, (), ("file",)),
                         Ended(1, ("begun",), ("file",)), NotSeenGone(0, ("begun",))])
            for why in ("cancelled", "output held"):
                ends.extend(CutShort(why, ("begun",), True, changed)
                            for changed in ((), ("file",)))
        for end in ends:
            add(kind, pipeline._conclude(kind, end, pytest.fail, stages=stages, command=("run",)))

    for (kind, event, audience), result in zip(cases, answers(cases), strict=True):
        if event["message"]:
            assert result["text"] == event["message"], (kind, event, audience)
        else:
            assert result["text"]
        assert result["good"] == event["success"]
        if audience == "monitor":
            assert result["facts"] == []


def test_broadcast_literals_are_public_only_as_whole_sentences():
    cases = []
    for source, kind, words in [
        ("app.py", "flash", ["Flash complete", "Flash failed"]),
        ("board_api.py", "cyd-detect", [
            "Panel identified.", "Probe reported no CYD display.",
            "Panel identification is inconclusive. Choose the panel manually.",
            "Port busy. Detection did not start.",
            "Detection failed. The firmware state is unknown; check the board before retrying.",
        ]),
    ]:
        code = (WEB / source).read_text(encoding="utf-8")
        for text in words:
            assert json.dumps(text) in code
            for message in (text, "private-" + text, text + " /private/path"):
                cases.append((kind, {"message": message, "wrote": True}, "monitor"))
    for (_, event, _), result in zip(cases, answers(cases), strict=True):
        message = event["message"]
        assert (result["text"] == message) == ("private" not in message)
        assert "private" not in result["text"]
        assert not result["facts"]


def test_script_is_served_once_before_older_controllers():
    with desktop() as desk, patch.object(desk.manager, "scan_ports", return_value=[]):
        desk.app.config.update(WORKSPACE_ENABLED=False)
        response = desk.client.get("/static/firmware_end.js")
        assert response.status_code == 200
        assert response.data == READER.read_bytes()
        for url, marker in [("/reform", "views/device-fw.js"), ("/flash", "function startFlash")]:
            page = desk.client.get(url)
            assert page.status_code == 200
            body = page.get_data(as_text=True)
            assert body.count("/static/firmware_end.js") == 1
            assert re.search(r'<script nonce="[^"]+" src="/static/firmware_end.js"', body)
            assert body.index("/static/firmware_end.js") < body.index(marker)


@pytest.mark.parametrize(
    "slug", ["firmware", "firmware?pane=jobs", "firmware?pane=files", "os-images"]
)
def test_workspace_loads_deferred_reader_before_panels(slug):
    with desktop() as desk:
        page = desk.client.get("/work/devices/" + slug)
        assert page.status_code == 200
        body = page.get_data(as_text=True)
        assert body.count("/static/firmware_end.js") == 1
        tag = re.search(r'<script defer nonce="([^"]+)" src="/static/firmware_end.js"', body)
        assert tag
        assert body.index("/static/firmware_end.js") < body.index('src="/work/assets/')
        assert f'nonce="{tag[1]}"' in body[body.index('id="workspace-config"'):tag.start()]
        response = desk.client.get("/static/firmware_end.js")
        assert response.status_code == 200
        assert response.data == READER.read_bytes()
