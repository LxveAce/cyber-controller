# Historical flash tests

These results describe an earlier run with Python 3.12 and esptool v5.3.0. The test checked the flash tool's output and the board's boot response separately. It did not exercise today's workspace. The [board matrix](HARDWARE-FIRMWARE-MATRIX.md) covers additional work.

## Release lookup for 14 profiles

The table records the tags and variant counts returned during that run. The current catalog has 53 profiles. A matching release name alone cannot establish compatibility.

| Firmware       | Latest tag   | esp32 | s3 | c5 | Notes                                  |
|----------------|--------------|-------|----|----|----------------------------------------|
| marauder       | v1.12.1      | 15    | 3  | 2  | classic-esp32 flashable                |
| bruce          | 1.15         | 36    | 19 | 3  | classic-esp32 flashable                |
| halehound      | v3.5.5       | 11    | 0  | 0  | CYD-native, classic-esp32 flashable    |
| esp32-div      | v1.6.0       | 1     | 1  | 1  | flashable                              |
| ghostesp       | v1.9.10      | 0     | 0  | 0  | S3-only asset naming -> no esp32 asset |
| meshtastic     | v2.7.15.56   | 0     | 0  | 0  | per-board naming, not matched as esp32 |
| momentum       | mntm-012     | 3     | 3  | 3  | Flipper Zero firmware (not ESP32)      |
| unleashed      | unlshd-089   | 6     | 6  | 6  | Flipper Zero firmware (not ESP32)      |
| flock-you      | source-only  | 0     | 0  | 0  | no binary release (build-from-source)  |
| oui-spy        | source-only  | 0     | 0  | 0  | no binary release                      |
| sky-spy        | source-only  | 0     | 0  | 0  | no binary release                      |
| airtag-scanner | source-only  | 0     | 0  | 0  | no binary release                      |
| cyt-ng         | source-only  | 0     | 0  | 0  | no binary release                      |
| minigotchi-v3  | (404)        | -     | -  | -  | release endpoint 404                   |

The engine handled missing assets without crashing. It returned a clear `[error] no firmware asset for chip <x>` instead.

## Flash and boot results

| Board            | Port | Chip  | Firmware  | Variant chosen                         | Flash           | Boot                                   |
|------------------|------|-------|-----------|----------------------------------------|-----------------|----------------------------------------|
| Blank ESP32      | COM7 | esp32 | Bruce 1.15| merged 3.4 MB image @ 0x0              | OK, hash verify | executes (jumps to app; no serial banner, normal for Bruce on a display-less board) |
| CYD 2.8"         | COM5 | esp32 | HaleHound v3.5.5 | CYD build                       | OK, hash verify | banner OK, `Hale` / `HaleHound` / `Found` |
| 4" board         | COM8 | esp32 | Marauder v1.12.1 | esp32 old_hardware (app @ 0x10000) | OK, hash verify | banner OK, `ESP-IDF` / `SD`           |
| Blank ESP32      | COM7 | esp32 | GhostESP   | (none, S3-only)                      | correctly refused | n/a, engine reported no esp32 asset   |

Marauder itself was already checked on hardware in earlier runs (CYD + bare ESP32-D0WD),
so this sweep adds Bruce and HaleHound as two additional firmware families flashed and
booted through the same engine, plus a negative test (GhostESP correctly refused on classic esp32).

## Conclusion

This run recorded hash checks for 3 firmware families on 3 classic ESP32 boards and a rejected incompatible build. It did not cover
ESP32-S3 / C5 targets, the ADB/SD/qFlipper backends, and the PyQt5 GUI runtime.

## Pwnagotchi on the Pi Zero 2 W

The earlier run recorded 100% packet loss for 10.0.0.1 and 10.0.0.2. The host saw neither a USB Ethernet adapter nor a new serial device. The cause was unresolved. Possible explanations included use of the power port instead of the USB data port, a power-only cable or missing USB gadget configuration. A Waveshare V4 display also needs its own configuration.
