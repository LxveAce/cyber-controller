# Choose a host and interface

The host is the computer that runs Cyber Controller and connects to your boards. You can open the workspace in a phone browser. See the [hardware matrix](HARDWARE-FIRMWARE-MATRIX.md) for board details. These setup notes give no benchmark results or guaranteed minimums.

## Choose how to start

| Command | Requirements |
|---|---|
| `cyber-controller --ui desktop` | A graphical session and a working webview. Windows uses WebView2. Linux desktop dependencies include QtWebEngine. macOS uses WebKit. |
| `cyber-controller --ui web` | A browser for the workspace. Add `--no-browser` to serve without opening one. The default address is `127.0.0.1:5000`. |
| `cyber-controller --ui terminal` | An interactive console for serial work. Type `/help` for commands. |

The desktop and browser share one workspace. Without `--ui`, the app normally offers a picker. Linux without a display or with only Wayland and no XWayland display defaults to web mode. Windows uses native startup dialogs. On Linux and macOS the picker and graphical unlock dialog use PyQt5.

## Run from source

Use Python 3.12 or later. From the checkout, choose the installation that matches the host.

```bash
python -m pip install -e .
python -m pip install -e ".[desktop]"
python -m pip install -e ".[desktop,radio]"
```

The base install includes the web server, serial support and esptool. Secure storage requires `cryptography` and authenticated AES-256-GCM. There is no fallback cipher. The desktop extra adds pywebview and platform dependencies. The radio extra adds Bleak and PyUSB. You'll still need the adapter. Check that your system has a driver for it.

## Use a packaged build

Choose a download for the host architecture. The Linux x64 build needs glibc 2.35 or later. Linux ARM64 needs glibc 2.39 or later. On a Raspberry Pi, check that the operating system also supports the ARM64 build. On Windows, the installer offers separate radio and tool components. See [Windows download checks](WINDOWS-SECURITY.md).

## Connect equipment

Use data cables and the driver for each USB adapter, such as CP210x, CH340 or FTDI. On Linux check serial port permissions, often controlled by the `dialout` group. Several boards may need a powered hub. Check available disk space before keeping firmware, backups or survey recordings.

For a headless computer, use web mode and follow the [mobile access guide](MOBILE-REMOTE.md). Keep the server on loopback unless you deliberately enable access on a trusted network with TLS. The interface controls real hardware. An authenticated phone still cannot perform local-only tasks such as board backups or drive selection.
