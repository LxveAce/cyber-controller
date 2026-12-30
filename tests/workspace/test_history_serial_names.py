from tests.workspace.test_history_page import desk as desk


def test_activity_shows_linux_serial_names_but_no_other_paths(desk):
    ports = [
        "/dev/rfcomm0",
        "/dev/rfcomm12",
        "/dev/serial/by-id/usb-Silicon_Labs_CP2102_0001-if00-port0",
        "/dev/serial/by-path/pci-0000:00:14.0-usb-0:1:1.0-port0",
    ]
    invalid = [
        "/dev/rfcomm",
        "/dev/rfcomm0x",
        "/dev/serial/by-id/",
        "/dev/serial/by-path/..",
        "/dev/serial/by-id/usb-1/extra",
        "/dev/serial/by-name/usb-1",
        "/dev/serial/by-id/" + "x" * 111,
    ]
    for port in [*invalid, *ports]:
        desk.trail.record("board_read", {"port": port})
    rows = desk.bench.send("history.activity.refresh").result["records"]
    shown = [row["port"] for row in rows[:len(ports) + len(invalid)]]
    assert shown == ports[::-1] + [""] * len(invalid)
