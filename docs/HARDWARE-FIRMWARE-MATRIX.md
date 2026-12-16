# Hardware and firmware matrix

These results, including the [earlier flash tests](FLASH-TEST-MATRIX.md), apply only to the boards and builds listed. The tests used Python 3.12 and esptool v5.3.0. They can't establish whether current downloads or other board variants work. No result here establishes a hardware flash with cc2538-bsl, HackRF, nRF DFU or dfu-util.

Tested means the recorded build was flashed and booted. Compatible means a potential match without a bench result. Blocked means the image or hardware was unavailable. N/A indicates the wrong chip or board class.

## Board observations

- HaleHound uses touch controls. In the earlier run it printed startup and sensor reports without a serial command interface.
- ESP32-DIV v1.1.0 targeted classic ESP32 (chip ID 0). The headers checked for v1.5.0, v1.5.3 and v1.6.0 identified ESP32-S3 (chip ID 9). The 1.8 MB classic app used the existing boot chain and started at `0x10000`. Stock firmware uses local controls. The serial fork has a parser but no released build here.
- BW16 uses the Realtek RTL8720DN. The app has an AmebaD ImageTool backend. The earlier boot banner alone cannot confirm a successful write.
- The earlier lookup found no matching release file for MinigotchiV3, AirTag Scanner, Sky-Spy, Flock-You or OUI-Spy. Chasing Your Tail NG is a Linux application without an ESP32 image.

## Matrix by board

### 1. Lonely Binary ESP32 Gold ×3, classic ESP32 (WROOM-32E, 16 MB, CH34x)
| Firmware | Status | Flash detail |
|---|---|---|
| Marauder | ✅ Tested | esp32 `old_hardware`, app @0x10000, boot chain 0x1000/0x8000/0xe000 |
| Bruce | ✅ Tested | merged `Bruce-*` @0x0 (use a headless/generic build; no display) |
| ESP32-DIV v1.1.0 | ✅ Tested | classic app @0x10000 + standard boot chain (peripherals absent on bare board) |
| Minigotchi / AirTag / Sky-Spy / CYT-NG | ⛔ Blocked | No matching release image. CYT-NG is a Linux application. |
| GhostESP / DIV v2 / Flock / OUI | ➖ N/A | S3-only |

### 2. ESP32 WROOM-32 dev board, classic ESP32 (CP210x, currently ESP-AT)
The earlier check reported difficulty entering download mode. Check the board’s BOOT and reset instructions before retrying.

### 3. CYD 2.8" 2432S028 ×2, classic ESP32 + ILI9341 + XPT2046 touch
| Firmware | Status | Flash detail |
|---|---|---|
| Marauder | ✅ Tested | `cyd_2432S028` variant (boots clean; display OK) |
| Bruce | ✅ Tested | `Bruce-CYD-2432S028.bin` @0x0 (display build) |
| HaleHound | ✅ Tested | `HaleHound-CYD-FULL.bin` @0x0 (native CYD target) |
| ESP32-DIV v1.1.0 | 🟢 Compatible | classic + ILI9341 present, pinout may differ from DIV's expected wiring |

### 4. AITRIP 4.0" ST7796, classic ESP32 (8 MB, 320×480)
| Firmware | Status | Flash detail |
|---|---|---|
| Marauder | ✅ Tested (serial) | booted over serial (`ESP-IDF`/`SD`); display variant TBD (ST7796 4" not a standard Marauder variant) |
| Bruce | 🟢 Compatible | The 4" ST7796 panel mapping remains unconfirmed. |
| HaleHound | 🟢 Compatible | 3.5" QDtech variant exists; 4" not native |

### 5. Heltec LoRa V3, ESP32-S3 (SX1262, Meshtastic-dedicated)
| Firmware | Status | Flash detail |
|---|---|---|
| Meshtastic | 🟢 Compatible | Heltec V3 factory build. Reflashing interrupts Meshtastic service. |
| GhostESP / DIV v2 / Bruce-S3 / Marauder-S3 / Flock / OUI | 🟢 Compatible | Reusing the board interrupts Meshtastic |

### 6. Waveshare ESP32-C5 ×2, ESP32-C5 (WiFi 6, N16R8)
| Firmware | Status | Flash detail |
|---|---|---|
| Marauder-C5 | 🟡 Full flash and app update, untested on hardware | full: the board's own bootloader at 0x2000, table at 0x8000 and OTA data at 0xe000 from upstream's v1.21.1 installer archive, SHA-256 pinned, then the build at 0x10000. App update: the app alone, into the app partition of the board's own table |
| Bruce-C5 | 🟢 Compatible | `Bruce-*c5*` merged |
| GhostESP-C5 | 🟢 Compatible | C5 build exists |

### 7. BW16, Realtek RTL8720DN (dual-band 2.4/5 GHz + BLE, CH340)
| Firmware | Status | Flash detail |
|---|---|---|
| Bad-BW16 (deauther) | 🟡 No bench result | Ameba toolchain (not esptool); Realtek backend present, no bench result here |
| AmebaZ2 SDK apps / native WiFi scanner | 🟢 Compatible | Use only for lawful, authorized work. No separate scanner profile. |
| Marauder / Bruce / ESP32 firmwares | ➖ N/A | different architecture (Cortex-M4, no ESP32 port) |
| Antenna note | N/A | unpopulated U.FL/IPEX: reposition the 0Ω/solder-jumper from PCB-antenna to U.FL, add IPEX→SMA pigtail |

### 8. Raspberry Pi Zero 2 W, pwnagotchi (SD-image backend)
| Firmware | Status | Flash detail |
|---|---|---|
| Pwnagotchi (jayofelony) | ⛔ Blocked | SD image; board reported damaged, replacement required. Waveshare 2.13" V4 e-ink needs `ui.display.type=waveshare_v4` |

### 9. Raspberry Pi 5, SD-image backend
| Firmware | Status |
|---|---|
| RaspyJack / Kali ARM / Pwnagotchi | No bench result. RaspyJack is an install script. Kali ARM has no automatic image here. Check Pwnagotchi release availability. |

---

## Coverage summary

- This matrix records 4 firmware families on classic ESP32 boards (Marauder, Bruce, HaleHound, DIV v1.1.0), all hash-verified, all booted, plus one refusal (GhostESP refused on classic).
- **Untested but compatible:** all **S3** builds listed here, all **C5** builds, 4" ST7796 display variants. This designation is an earlier estimate. Check the exact build separately.
- The run lacked images for source-only profiles, a BW16 write result and a working Pi Zero.
- Further checks would need a spare 8 MB ESP32-S3, an IPEX to SMA pigtail for the BW16 and a working Pi Zero 2 W.
