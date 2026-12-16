# User guide

## Current workspace

For the current controls, start with [How to use Cyber Controller](HOWTO.md) or the [Workspace guide](WORKSPACE_GUIDE.md). You can also read the local guides under Settings → Help.

Press Ctrl+K to find a page. Device replaces RIG, and Drive handles surveys. Under Device → Firmware you can choose a profile or a local firmware file. The old custom JSON picker and Qt layout below no longer apply.

## Earlier Qt interface

The remaining sections reproduce the earlier Qt help for reference. Its shortcuts, settings and procedures describe that interface only. The current launcher does not open it. In particular, the current setup prepares a host bundle. It does not install a wipe, and the app cannot verify what a board would erase or whether a board could be reflashed. A wrong unlock attempt may cause irreversible loss. See [Security](../SECURITY.md) for the separate app access gate and duress wipe.

## Layout

The top nav is five job surfaces, read left to right as the mission arc, plus a pinned Settings:

- RIG — get a rig ready: Devices, Health, Nodes, Firmware, Software OS, Mesh.
- HUNT — see what's out there, passively: the Wi-Fi and BLE analyzers, Targets, the node Graph.
- OPERATE — the action surface: the Home launcher, the Control console, Macros.
- CRACK — capture to key: the offline Crack Lab.
- MAP — one map canvas: Wardrive, Multi-Wardrive, the Flock map.

Each surface holds its tools as sub-views. Press Ctrl+Shift+P for the command palette to jump straight to any of them.

## Flash Firmware

Firmware flashing lives under RIG → Firmware — write firmware to connected ESP32 and similar devices.

### Getting Started

- Select Port — Pick the serial port your device is connected to. Click Refresh to re-scan if it does not appear.
- Choose Firmware Profile — Select a built-in profile (Marauder, GhostESP, Bruce, etc.) or click Browse to load a custom JSON profile.
- Board / Variant — If your board has a display or a non-standard chip, pick the matching variant. 'Auto' uses the firmware default.
- Flash — Click to begin. Progress is shown in the bar below.

### Advanced Features

- Backup — Saves the current flash contents to a .bin file before overwriting.
- Erase Flash — Wipes the entire flash memory (useful before a clean install).
- Batch Queue — Queue multiple port+profile combos and flash them sequentially.
- Firmware Vault — Download firmware binaries for offline use. Clear the cache when you need disk space.

## Device Control

RIG → Devices provides a serial terminal for real-time device communication.

### Connecting

- Select a device from the list on the left.
- Click Connect to open a serial connection.
- The terminal on the right shows all serial output from the device.

### Sending Commands

- Command Palette — The dropdown lists all known commands for supported protocols (Marauder, GhostESP). Select one to auto-fill the input.
- Manual Input — Type any command in the text field and press Enter or click Send.
- Disconnect when done to free the serial port.

## Health Monitor

RIG → Health displays real-time metrics for your system and connected devices.

### System Health

- CPU % — Current processor utilization.
- RAM % — Memory usage percentage.
- Disk % — Storage utilization.

### Thresholds

- Green (0-59%) — Normal operation.
- Yellow (60-79%) — Elevated, monitor closely.
- Orange (80-89%) — Warning, consider closing other apps.
- Red (90-100%) — Critical, may affect flash reliability.

Device health (when supported) shows per-device firmware, uptime, signal strength, and last-seen time.

## Targets

HUNT → Targets shows discovered Wi-Fi access points and clients from scanning devices.

### Understanding Targets

- RSSI — Received Signal Strength Indicator. Higher (less negative) values mean stronger signal. Typical: -30 dBm (excellent) to -90 dBm (weak).
- BSSID — The MAC address of the access point.
- SSID — The network name (may be hidden).
- Channel — The Wi-Fi channel the AP operates on.

### Filtering

- Use the search box (Ctrl+F) to filter targets by SSID, BSSID, or channel.
- Click column headers to sort.
- Targets are shared across all connected devices via the TargetPool.

## Cross-Comm

Cross-device communication lets multiple connected devices work together automatically.

### Architecture

- EventBus — A publish/subscribe message bus. Devices, tabs, and the auto-router all communicate through events.
- TargetPool — A shared, de-duplicated collection of all discovered targets. Multiple devices feed into the same pool.
- AutoRouter — Rule-based routing engine. When a target appears on device A, AutoRouter can automatically send a command to device B.

### Ingest Loop

The TargetIngestor continuously parses serial output from each connected device, extracting APs and clients. These are added to the TargetPool, triggering target.added events on the EventBus, which the AutoRouter picks up and applies routing rules to.

## Macros

Record, edit, and replay serial command sequences for automation.

### Recording

- Select a port and click Record.
- Send commands manually — each one is captured as a macro step.
- Click Stop when done.
- Click Save to persist the macro as a JSON file.

### Variables

- TARGET_MAC — Substituted into commands containing ${TARGET_MAC}.
- TARGET_SSID — Substituted for ${TARGET_SSID}.
- CHANNEL — Substituted for ${CHANNEL}.

### Playback

- Load a macro, set variables, pick a port, and click Play.
- Speed multiplier adjusts delay between steps (0.25x to 10x).

## Dead Man's Switch

The following is historical Qt help. On the current Device page, Unlock sends the entered password to the board. The old statement about never transmitting it does not apply to Unlock. The firmware decides what to erase. Do not assume permanent damage or successful erasure from an app message.

Owner-only defensive anti-forensic mechanism for hardware you own.

### What It Does

When enabled, the board implements a Dead Man's Switch (DMS). If the correct boot password is not entered within the configured number of attempts, the board wipes all flash memory and (optionally) bricks the boot chain, leaving no recoverable data.

### Dead-Man Gate

- An arming GPIO pin determines whether the DMS is active.
- When armed, the boot password must be entered via serial within the configured attempt limit.
- If attempts are exhausted, all memory regions are wiped and overwritten.

### Password Setup

- The boot password is hashed host-side using PBKDF2-HMAC-SHA256.
- Only the hash, salt, and parameters are sent to the device.
- The plaintext is never stored, logged, or transmitted.

### Duress Mode

- A separate duress password can trigger immediate wipe when entered.
- Useful if compelled to unlock — entering the duress code destroys data while appearing to comply.

### T2 Brick Mode

If enabled, the wipe also corrupts the bootloader, making the board permanently non-reflashable. Use with extreme caution.

## Settings

The Settings tab controls application-level preferences.

### Available Settings

- Serial baud rate — Default baud rate for new connections (115200 typical for ESP32).
- Flash baud rate — Baud rate used when flashing firmware.
- Updates — Automatically check GitHub for new releases.
- Safety & disclaimers — Confirm dangerous commands and suppress repeat warnings.
- Access Gate — Passphrase-lock the app and its saved data.
- Secure Container — Encrypt your saved macros at rest.
- Firmware vault path — Location of the offline firmware cache.

Settings are persisted across sessions.
