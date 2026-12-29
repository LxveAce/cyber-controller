"""Interactive serial console for an authenticated local terminal."""

from __future__ import annotations

import sys

from src.config import settings as app_settings
from src.core import safety
from src.core.action_resolver import FailedWrite, failed_write
from src.core.command_secrets import without_secrets
from src.core.device_manager import FLIPPER_LINE_LOW, Origin, PortGated
from src.core.redaction import Known, redact
from src.core.serial_handler import PortInUse, WithheldLine


def run(device_manager, flash_engine) -> int:
    """Run until the operator quits or the console closes."""
    selected = ""
    connection = None
    known = Known.here()

    def show_line(line):
        if isinstance(line, WithheldLine):
            print(line.message, flush=True)
        else:
            shown = redact(str(line), known).text
            print("".join(char if char.isprintable() or char == "\t" else "?"
                          for char in shown), flush=True)

    def disconnect():
        nonlocal selected, connection
        if connection is not None:
            connection.remove_line_callback(show_line)
            device_manager.close_connection(selected, owner="terminal")
        selected = ""
        connection = None

    def ports():
        available = device_manager.scan_ports()
        preferred = app_settings.load_settings().get("serial", {}).get("default_port", "")
        if not available:
            print("No serial ports are available.")
        for device in available:
            marker = " (preferred)" if device.port == preferred else ""
            print(f"{device.port}: {device.name}{marker}")
        if preferred and all(device.port != preferred for device in available):
            print("The preferred port is not available.")
        return available

    print("Cyber Controller terminal. Type /help for commands.")
    ports()
    try:
        while True:
            try:
                line = input(f"{selected or 'device'}> ")
            except EOFError:
                return 0
            line = line.strip()
            if not line:
                continue
            if line in ("/quit", "/exit"):
                return 0
            if line == "/help":
                print("/ports  /connect PORT  /disconnect  /quit")
                print("Other lines go to the connected device. A dangerous line asks first.")
                continue
            if line == "/ports":
                ports()
                continue
            if line == "/disconnect":
                disconnect()
                print("Disconnected.")
                continue
            if line.startswith("/connect "):
                port = line[len("/connect "):].strip()
                if not port or any(char.isspace() for char in port):
                    print("Choose one port from /ports.")
                    continue
                if port == selected and connection is not None and connection.is_connected:
                    print("Already connected.")
                    continue
                if flash_engine.is_port_busy(port):
                    print("That port is busy with a flash operation.")
                    continue
                match = next((device for device in ports() if device.port == port), None)
                if match is None:
                    print("Choose one port from /ports.")
                    continue
                disconnect()
                if device_manager.get_device(port) is None:
                    device_manager.add_device(match)
                try:
                    baud = int(app_settings.load_settings().get("serial", {}).get("default_baud", 115200))
                    opened = device_manager.open_connection(port, baud=baud, owner="terminal")
                except PortInUse:
                    print(PortInUse.message, file=sys.stderr)
                    continue
                except Exception:
                    print("Could not open that port.", file=sys.stderr)
                    continue
                opened.on_terminal_line(show_line)
                selected, connection = port, opened
                print(f"Connected to {port}.")
                continue
            if line.startswith("/"):
                print("Unknown console command. Type /help.")
                continue
            if connection is None or not connection.is_connected:
                print("Connect to a port first with /connect PORT.")
                continue
            if len(line) > 256 or any(ord(char) < 32 or ord(char) == 127 for char in line):
                print("A command must be one line of at most 256 characters.")
                continue
            if flash_engine.is_port_busy(selected):
                print("That port is busy with a flash operation.")
                continue
            if device_manager.gate(selected) is not None:
                print("The device is at its access gate. No line was sent.")
                continue
            danger = safety.device_danger(line, device_manager.get_device(selected))
            if safety.confirmation_required(danger, app_settings.load_settings()):
                masked, _ = without_secrets(line)
                print(safety.lab_only_warning_text(redact(masked, known).text, danger))
                try:
                    confirmed = input("Send this line? Type yes: ").strip() == "yes"
                except EOFError:
                    return 0
                if not confirmed:
                    print("No line was sent.")
                    continue
            try:
                heard = device_manager.send_text(selected, line, origin=Origin.PERSON)
            except Exception as failure:
                if failed_write(failure) is FailedWrite.MAY_HAVE_GONE:
                    print("The send failed. Delivery may be uncertain; check the device before retrying.",
                          file=sys.stderr)
                elif isinstance(failure, PortGated):
                    print("The device is at its access gate. No line was sent.")
                else:
                    print("No line was sent.", file=sys.stderr)
            else:
                if not heard:
                    print(FLIPPER_LINE_LOW.format(port=selected))
    finally:
        disconnect()
