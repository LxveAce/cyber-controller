# Recommended specs & light-hardware guide

Cyber Controller runs on everything from a desktop workstation to a headless Raspberry Pi cyberdeck. It
ships two interchangeable frontends, so instead of a single hardware bar to clear you pick the frontend
that fits the machine you have. This page covers the **host** you run the controller on; for the boards and
firmware it flashes, see [HARDWARE-FIRMWARE-MATRIX.md](HARDWARE-FIRMWARE-MATRIX.md).

The guidance below is practical, not a benchmark table — treat the tiers as "which frontend for which
machine," not as guaranteed minimums.

## Pick a frontend

| Frontend | Launch | Extra deps | Best for |
|----------|--------|-----------|----------|
| **Desktop window** (pywebview) | `--ui desktop` | the `desktop` extra | Desktop/laptop. The dashboard in its own window. |
| **Web Remote** (Flask + SocketIO) | `--ui web` | `flask`, `flask-socketio` | A headless Pi you drive from a browser or phone on your network. |

Run with no `--ui` flag and a graphical picker lets you choose. Pass `--ui <name>` to go straight in, which
also means the web frontend never touches PyQt5, so it starts on a machine that has no Qt at all. On
Windows nothing touches it: the picker and the unlock prompt are dialogs of Windows itself.

## Software floor

- **Python 3.12.**
- **Base dependencies** (installed for every frontend): pyserial, esptool, requests, psutil, and
  cryptography, and on Linux and macOS PyQt5, which draws the interface picker and the unlock prompt
  there. Windows draws those two itself and needs no Qt. `cryptography` is mandatory — secure storage
  uses authenticated AES-256-GCM and fails closed, there is no fallback.
- **Frontend extras** (install only what you'll use):

  ```
  pip install "cyber-controller[desktop]"  # Desktop window (adds pywebview)
  pip install "cyber-controller[web]"      # Web Remote     (adds flask + flask-socketio)
  pip install "cyber-controller[full]"     # both of the above
  ```

## Host tiers

### Desktop / laptop — the recommended experience
Windows, Linux, or macOS with the desktop window. This is what the prebuilt binaries give you and it's the
smoothest way to flash and operate boards. Prebuilt downloads are published for **Windows x64**, **Linux
x64**, **Linux arm64**, and **macOS arm64** on each release — no Python install required.

### Headless cyberdeck (Raspberry Pi and friends)
Each release ships a **Linux arm64** binary built for exactly this case — it bundles a prebuilt aarch64
PyQt5, so a 64-bit Raspberry Pi OS board can run the full app with no Python install (or run from source if
you prefer). A Pi-class board also handles the web frontend comfortably:

- **From a browser or phone on your LAN:**

  ```
  CC_WEB_ALLOW_LAN=1 cyber-controller --ui web --host 0.0.0.0 --port 5000
  ```

  The web server binds to `127.0.0.1` (local only) by default. Exposing it on the network is deliberately
  gated: you must set `CC_WEB_ALLOW_LAN=1` **and** pass `--host 0.0.0.0`. Put it behind TLS — you're
  driving hardware that can flash firmware and run wireless operations, so treat the control surface like
  the sensitive thing it is, and keep it to networks you trust.

## Connectivity, not just compute

Whatever the host, the real requirement is talking to boards: a working USB/serial stack and the right
drivers (CP210x, CH340, FTDI, and so on for your adapters). On Linux that usually means adding your user to
the `dialout` group so the serial ports are reachable without root. The multi-device wardrive and broadcast
features scale with how many boards you can physically attach — a powered USB hub matters more than CPU
once you're running several at once.
