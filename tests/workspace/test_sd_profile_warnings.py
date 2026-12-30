import json

from flask import render_template

from tests.workspace.test_wire_disks import opened as opened


def test_sd_picker_shows_the_profile_warning_and_keeps_both_choices(opened):
    client, _, _, _ = opened
    profiles = [
        dict(id="pwnagotchi", name="Pwnagotchi", danger="test warning"),
        dict(id="raspyjack", name="RaspyJack", danger=""),
    ]
    with client.application.test_request_context():
        page = render_template("views/device-fw.html", flash={
            "cats": [], "flashable": [], "unavailable": profiles,
        })
    picker = page.split('id="sd-profile"', 1)[1].split("</select>", 1)[0]
    assert '<option value="pwnagotchi">Pwnagotchi · test warning</option>' in picker
    assert '<option value="raspyjack">RaspyJack</option>' in picker
    assert "disabled" not in picker


def test_live_sd_choices_include_the_installed_profile_warning(opened):
    client, _, _, choices = opened
    files = client.application.extensions["cc_flash_profiles"]
    warning = json.loads(files["Pwnagotchi"].read_text(encoding="utf-8"))["danger"]
    profiles = {row["id"]: row for row in choices["profiles"]}
    assert warning and profiles["pwnagotchi"]["danger"] == warning
    assert profiles["pwnagotchi"]["name"] == "Pwnagotchi"
    assert not profiles["raspyjack"]["danger"]
