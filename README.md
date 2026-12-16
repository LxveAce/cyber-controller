<div align="center">

<img src="assets/cc-logo.png" alt="Cyber Controller Logo" width="380">

# Cyber Controller

**53 firmware profiles** across 5 flash backends. The desktop window and browser share a workspace.

Development source can differ from the release you download. Check the limits for your board before writing to it.

[![Latest](https://img.shields.io/github/v/release/LxveAce/cyber-controller?style=for-the-badge&label=release&color=39FF14)](https://github.com/LxveAce/cyber-controller/releases)
[![Firmwares](https://img.shields.io/badge/firmware%20profiles-53-success?style=for-the-badge)](#supported-firmware)
[![Platform](https://img.shields.io/badge/Windows%20·%20Linux%20·%20macOS%20·%20ARM-blue?style=for-the-badge)](#interfaces)
[![License](https://img.shields.io/github/license/LxveAce/cyber-controller?style=for-the-badge)](LICENSE)
[![GitHub stars](https://img.shields.io/github/stars/LxveAce/cyber-controller?style=for-the-badge&logo=github)](https://github.com/LxveAce/cyber-controller/stargazers)

[Download](https://github.com/LxveAce/cyber-controller/releases/latest) · [Website](https://cybercontroller.org) · [Hardware guides](https://github.com/LxveAce/cyber-controller-guides) · [Changelog](CHANGELOG.md) · [Discord](https://discord.gg/lxvelabs)

<img src="assets/cc-dashboard.png" alt="Cyber Controller single-window dashboard" width="900">

<sub>Dashboard in an earlier development build with no devices connected.</sub>

</div>

---

I built Cyber Controller to manage boards on my bench. You can identify connected devices, write firmware and read serial output in the same window. Which controls work depends on the firmware. A chip ID alone cannot tell you which display or pinout a board uses.

> ⚠️ Lawful, authorized use only. Use it only on hardware and networks you own or have explicit permission to test. This self-taught hobby project is for authorized security research and education. Provided as-is, with no warranty. You assume all risk. See [DISCLAIMER.md](DISCLAIMER.md).

[Quick start](#quick-start) · [Firmware](#supported-firmware) · [Hardware](#supported-hardware) · [Interfaces](#interfaces) · [Security](#security) · [Help](#learn-more-and-get-help)

<!-- STATUS-ROADMAP:START -->
## Release and development source

The [v2.0.1 release](https://github.com/LxveAce/cyber-controller/releases/tag/v2.0.1) keeps flash output visible beside the firmware controls and adds a collapsible target list. See the [changelog](CHANGELOG.md) for changes to Flipper controls, RayHunter reports, connection recovery, web sessions and Linux packaging.

This tree identifies itself as `2.1.0-beta.1`, and the [v2.1.0-beta.1 prerelease](https://github.com/LxveAce/cyber-controller/releases/tag/v2.1.0-beta.1) is built from it. The features below describe this source. A later change here does not replace a [release download](https://github.com/LxveAce/cyber-controller/releases).
<!-- STATUS-ROADMAP:END -->

## Workspace

Use Ctrl+K to find a page or command. The [how-to guide](docs/HOWTO.md) covers common tasks and the [development status](docs/DEVELOPMENT-STATUS.md) lists limits.

| Where | What you can do | What to check |
|---|---|---|
| Device → Dashboard | Identify boards, check port use and see work the app started. Inspect Flipper controls and RayHunter reports. | A reported firmware name and a detected chip tell you different things. STOP ALL shows an outcome for each board. A disconnected board may still transmit. |
| Device → Firmware | Compare builds, inspect files, queue flashes and check kept downloads for updates. | Review the tool and hardware warnings separately. The five core backends are esptool, qFlipper, ADB, SD images and Realtek RTL8720. ADB has no general flash button here. |
| Device → Software OS | Prepare a local or downloaded image and review its verification result before writing. | Writing erases the entire target drive. |
| **Observe connected devices** | Hunt shows Wi-Fi channels, BLE signal history, shared targets and a graph. Search redacted AntiHunter incident summaries from a local `incidents.jsonl` file. | Names in reports can be misleading. Persistent BLE history stores plaintext. For a Meshtastic node, use Device → Mesh. There is no page for a permanent chat archive. |
| **Meshtastic node** | Device → Mesh has a status card, a list of nodes and channels, topology and an inbox. The app sends a message to a channel or peer and keeps recent messages sent and received while it runs in memory. | Sending to a node does not confirm delivery. The positions of other nodes are not shown in this topology. Messages are gone when the app closes. There is no page yet for editing the node’s radio settings. |
| Operate and Terminal | Read a port, review command results and record or preview macros. Cross-Comm shows rules and their outcomes. | Commands can affect real equipment. Check the warning and your authorization before sending. |
| Crack | Review local captures, wordlists and offline password recovery jobs. | Use only data you have authority to test. Recovered keys are shown only at the computer running the app. |
| [Recon](docs/RECON.md) | Compare authorized scans, import Nmap XML and review hosts and services in Inventory. | Nmap is optional and separate. The built-in scanner uses TCP connections. Marauder surveys and sweeps have simulated coverage only. |
| Drive and Scanner Nodes | Record surveys, compare saved sessions and review files. Check Quartermaster boards, hub membership and survey plans. | Check GPS quality and the source of each report. The separate wireless sensor sketches cannot exchange keyed messages with the app. |
| Map | Show session tracks, open local GPS logs and cache street tiles for an area. | Local observations and community camera data have different sources. |
| Radio and LoRa | Check receiver availability, inspect spectrum and aircraft reports, listen and record audio. LoRa has its own node list and public chat. | Receiver support varies. Respect radio and privacy laws. Public messages can be read by others. |
| Alerts and [RuView](docs/ruview-workspace-operator.md) | Review detector evidence and Finder signal traces. Connect to a RuView server to check sensing results and recordings. | A missing or stale reading cannot tell you a room is empty. |
| Offline Data | Inspect saved samples, SigMF data and PCAP files or replay a [simulated transcript](docs/TRANSCRIPT-REPLAY.md). | Replay provides no evidence of hardware behavior. |
| Settings | Choose visible tools, read offline help, review logs and preview diagnostics before sharing. | The activity log is readable text. See [Security](SECURITY.md) for what it retains. |

At the [computer running the app](docs/MOBILE-REMOTE.md) you can back up and restore boards, write SD images, select a UF2 drive, import firmware, set up uploads and change the web password. These controls are unavailable on a phone. A signed-in phone can still control hardware, request an upload retry or submit an existing WiGLE CSV.

## Supported firmware

53 firmware profiles ship in `src/config/profiles/`. These are download and board definitions, not a bundled image library. Depending on the profile, the source is the latest upstream release, a named or pinned build, or a local file. Some entries have no downloadable image yet. The firmware list marks HaleHound, MinigotchiV3, AirTag Scanner, Sky-Spy, OUI-Spy, Flock-You and Chasing Your Tail NG as source only.

Flashing with cc2538-bsl, HackRF (`hackrf_spiflash`), nRF DFU or dfu-util has not been validated on real silicon. Finding the program does not prove it works on your board. UF2 copies also fall outside the five-backend count. Check the [historical bench results](docs/HARDWARE-FIRMWARE-MATRIX.md).

Device → Firmware lists Kept downloads for offline reuse with esptool. Check that the required build and its files are present before disconnecting. The old Firmware Vault folder setting does not select this store. Use the separate SD card images panel for SD releases and the Orbic card for RayHunter.

Check the exact board variant before flashing, especially for display, pinout and flash-size differences. The ESP flash path reads the chip. When several builds match, choose the exact board before writing.

> [Hardware Guides](https://github.com/LxveAce/cyber-controller-guides) contains selected firmware, operating-system, and detector guides with PDF copies. Coverage is incomplete. Check the guide repository for the hardware you need.

<details>
<summary>See all 53 firmware profiles</summary>

<br>

| Firmware | Purpose | Chips / boards | Backend |
|----------|---------|----------------|---------|
| **ESP32 Marauder** | Wi-Fi/BLE recon + attack suite | ESP32 / S2 / S3; C5 / C6 app update only | esptool |
| GhostESP | Wi-Fi/BLE/SubGHz multitool | ESP32 / S2 / S3 / C-series | esptool (zip) |
| Bruce | Pentest multitool | ESP32 / S3 / C-series | esptool (merged) |
| M5Launcher | Firmware launcher and SD app loader by bmorcelli | ESP32 / S3 / C5 / C6 | esptool (merged) |
| POSEIDON ⚠ *illegal-tx* | Keyboard-first pentest multitool with 2.4 GHz CW and sub-GHz jamming, deauthentication and BLE spam. Authorized lab only. The app supplies no transmit code | ESP32-S3 (M5 Cardputer-Adv) | esptool (merged) |
| Nautilus | Sub-GHz RF (CC1101 300–928 MHz RX/TX) | ESP32-S3 (LilyGo T-Embed CC1101) | esptool (merged) |
| ESP32-DIV | Wi-Fi and RF firmware with on-device controls | ESP32 (CYD / v1) and ESP32-S3 (v2) | esptool |
| HaleHound | CYD-native Wi-Fi tool | ESP32 (Cheap Yellow Display) | esptool |
| MinigotchiV3 | Pwnagotchi-style handshake hunter | ESP32 dual-core / S3 | esptool |
| Meshtastic | LoRa off-grid mesh comms | Heltec LoRa V3 / V4, selected nRF52840 / RP2040 / RP2350 boards | esptool (zip) or UF2 |
| MeshCore | LoRa mesh (companion/repeater/room-server) | ESP32 / S3 / C3 / C6 | esptool (merged) |
| MCLite (MeshCore fork) | Off-grid mesh comms | ESP32-S3 (T-Deck Plus / T-Watch Ultra) | esptool (merged) |
| RNode | Reticulum LoRa radio interface | ESP32 / S3 (T-Beam / T3S3 / Heltec V3 / T-Deck / XIAO) | esptool (per-board zip) |
| T-REX | LilyGo T-Deck pentest terminal | ESP32-S3 (T-Deck / T-Deck Plus) | esptool (merged) |
| ESP32 Bit Pirate | Bus Pirate-style hardware hacking | ESP32-S3 (XIAO / Cardputer / T-Embed) | esptool (merged) |
| M5Stick NEMO | M5 multitool | ESP32 / S3 (StickC Plus2 / Cardputer / StickS3) | esptool (merged) |
| M5Gotchi | Pwnagotchi for M5Stack | ESP32-S3 (M5Cardputer / Stick-S3) | esptool (merged) |
| AirTag Scanner | Detect nearby AirTags / trackers | ESP32 / S3 | esptool |
| Chasing Your Tail NG | Counter-surveillance tail detection / *no prebuilt ESP32 image to flash yet (upstream is a Linux/Pi Python analyzer)* | ESP32 | esptool |
| OUI-Spy | Target device by MAC/OUI | ESP32-S3 | esptool |
| Sky-Spy | Drone Remote-ID sniffer | ESP32-S3 / C5 | esptool |
| Drone Mesh Mapper | Passive WiFi drone Remote-ID detector, RX-only (mesh node-relay) | ESP32-C3 / S3 (Xiao) | esptool (merged) |
| ESP32 Dual-Band Wardriver | Passive 2.4+5 GHz WiFi/BLE WiGLE logger (RX-only, SD) | ESP32-C5-DevKitC-1 | esptool (pinned) |
| Quartermaster Node | Wi-Fi/BLE scanner node (a flash is a first install and clears the node's settings) | ESP32-C5 / C3 / C6 / S3 (Seeed XIAO, Espressif DevKit) | esptool (SHA-256-pinned) |
| ESP32 BLE Collector | Passive BLE advert logger to SD (app-only update) | M5Stack Core2/Fire/Basic, Odroid-GO, CoreS3 | esptool (pinned) |
| RNode (nRF52) | Reticulum LoRa transport (nRF52840) | RAK4631 / T-Echo / Heltec T114 | nrf_dfu (Nordic DFU) |
| WHAD ButteRFly | BLE, Zigbee, ESB, Unifying, Mosart and ANT research firmware. Active functions require authorization | nRF52840 (Nordic dongle / Makerdiary MDK) | nrf_dfu |
| Sniffle ⚠ *lab-only* | BLE 4.x/5.x link-layer sniffer (follow/relay) | TI CC13xx/CC26xx (SONOFF CC2652P / CatSniffer V3) | cc2538_bsl |
| Z-Stack Coordinator | Zigbee 3.x coordinator/router | TI CC2652/CC1352 (SONOFF Zigbee 3.0 USB Dongle Plus, ZBDongle-P) | cc2538_bsl |
| CatSniffer V3 | Passive 802.15.4/Zigbee/Thread/BLE/sub-GHz sniffer | TI CC1352P7 + RP2040 bridge | cc2538_bsl (radio) |
| nRF Sniffer for 802.15.4 | Passive Zigbee/Thread capture into Wireshark (RX-only) | Nordic nRF52840 Dongle (PCA10059) | nrf_dfu (no fixed download) |
| PortaPack Mayhem ⚠ *illegal-tx* | HackRF+PortaPack SDR firmware / RX recon (ADS-B, POCSAG/ACARS, TPMS, spectrum) + on-device TX apps on protected bands (authorized lab only. CC flashes firmware, authors no TX) | HackRF One / Pro / PortaRF (LPC43xx) | hackrf_spiflash |
| Flock-You | Passive ALPR / Flock camera detector | ESP32-S3 | esptool |
| LxveOS | Security-panel OS / passive Wi-Fi/BLE recon + defensive detectors, capture, arm-gated ops, LXVEOS/1 serial control bridge | ESP32 / S3 | esptool |
| RayHunter | IMSI-catcher / cell-site detector | Orbic RC400L (LTE hotspot) | network |
| Flipper Zero / Momentum | Flipper custom firmware | STM32WB55 | qFlipper |
| Flipper Zero / Unleashed | Unlocked Flipper custom firmware | STM32WB55 | qFlipper |
| Flipper Zero / RogueMaster | Flipper custom firmware | STM32WB55 | qFlipper |
| BW16 Deauther ⚠ | Dual-band 2.4/5 GHz Wi-Fi + BLE deauther (authorized testing) | RTL8720DN (AmebaD) | rtl8720 |
| Pwnagotchi | Handshake capture firmware | Raspberry Pi | SD image |
| RaspyJack | Pi drop-box / LAN implant / *install-script overlay, not a prebuilt flashable image* | Raspberry Pi (LCD/GPIO HAT) | SD image |
| Kali Linux ARM | Full pentest distro / *image URL pending (no auto-resolved download yet)* | Raspberry Pi (ARM64) | SD image |
| Hydra32 / ESP32-Deauther ⚠ | Wi-Fi deauth (authorized testing) | ESP32 DevKit V1 | esptool (SHA-256-pinned) |
| ESP8266 Deauther ⚠ | Spacehuhn classic (authorized testing) | ESP8266 (D1 mini / NodeMCU / DSTIKE) | esptool (merged) |
| WiFiDuck ⚠ | Wi-Fi BadUSB (authorized testing) | ESP8266 (DSTIKE WiFi Duck / Malduino W) | esptool (merged) |
| ESP32 WiFi Penetration Tool ⚠ | PMKID / handshake attacks (authorized) | ESP32 (DevKit / WROOM) | esptool (SHA-256-pinned) |
| M5PORKCHOP ⚠ | M5 offensive multitool (authorized) | ESP32-S3 (M5Cardputer) | esptool (merged) |
| BlueJammer-V2 (ESP32) ⚠⚠ *lab-only* | BT/BLE jammer / flash-and-study only | ESP32-WROOM-32U | esptool |
| BlueJammer-V2 (BW16) ⚠⚠ *lab-only* | BT/BLE jammer / flash-and-study only | RTL8720DN (AmebaD) | rtl8720 |
| nRF BlueNullifier 2 ⚠⚠ *lab-only* | 2.4 GHz nRF24 RF stress / flash-and-study | 2× nRF24L01 + ESP32 | esptool |
| BlueStress ⚠⚠ *STAGED / illegal-tx* | 2.4 GHz/BLE disruption (LxveLabs, GPL-3.0, derived from wirebits/nrfBlueNullifier + smoochiee Noisy-boy) / staged/preview: firmware not yet published, cannot flash in this build | ESP32 + nRF24L01 | esptool |
| ESP-AT | Espressif AT-command Wi-Fi/BT modem firmware | ESP32 / S2 / S3 / C3 | esptool (local file) |
| Custom / local `.bin` | Flash your own build | matching ESP32 | esptool |

</details>

> ⚠ marks firmware that can transmit and is included for authorized testing only. ⚠⚠ BlueJammer-V2 is a flash-and-study target for an authorized, RF-shielded lab. Operating an RF jammer on air is illegal (FCC 47 U.S.C. §333). The profiles pin SHA-256 hashes for downloads at flash time. The app does not bundle those binaries. The workspace has no jammer operation panel. The parser reads telemetry. Do not rely on software to stop a transmitter.

## Supported hardware

Available profiles and backends cover these hardware classes. Flashing and live-control support depend on the selected firmware and board:

- ESP32 family: ESP32 (WROOM/WROVER/PICO), ESP32-S2, S3, C3, C6, and the dual-band Wi-Fi 6 ESP32-C5 (2.4 + 5 GHz).
- ESP8266: D1 mini, NodeMCU, DSTIKE (Deauther / WiFiDuck).
- Realtek RTL8720DN / BW16: dual-band 2.4/5 GHz Wi-Fi + BLE, via the AmebaD ImageTool (`rtl8720` backend).
- Flipper Zero: STM32WB55, via `qFlipper` (Momentum / Unleashed / RogueMaster).
- Raspberry Pi / SBC images: supported paths depend on an available compatible image. Some catalog entries are source/install overlays or still lack an automatically resolved image. A profile listing does not guarantee a flashable download.
- Qualcomm LTE: Orbic RC400L hotspot for RayHunter IMSI-catcher detection (installs over the network via the official rayhunter installer, needs a deactivated SIM to capture).

Board examples vary by firmware and operation. Examples include Lonely Binary ESP32 Gold · Cheap Yellow Display (2.4″/2.8″/3.2″/3.5″, use the resistive `2432S028R`) · M5Stack Cardputer / Cardputer ADV / StickC Plus2 / Stick-S3 · LilyGo T-Deck / T-Deck Plus / T-Embed CC1101 / T-Dongle-S3 · Seeed XIAO ESP32-S3 · Heltec LoRa V3 (915 MHz US) · Waveshare ESP32-C5 · Marauder Mini / Mini v3 · Flipper Zero Wi-Fi Dev Board (ESP32-S2) · Ai-Thinker BW16.

The [hardware test matrix](docs/HARDWARE-FIRMWARE-MATRIX.md) records earlier bench results. Listing a board here does not mean every firmware, display variant or operation has been tested on it.

<details>
<summary>ESP flash offsets (wrong offsets can brick a board)</summary>

| Chip family | bootloader | partitions | boot_app0 | app |
|-------------|-----------|-----------|-----------|-----|
| ESP32, ESP32-S2 | `0x1000` | `0x8000` | `0xE000` | `0x10000` |
| ESP32-S3, C2, C3, C6, C61, H2, H21, E22 | `0x0` | `0x8000` | `0xE000` | `0x10000` |
| ESP32-C5, P4, H4, S31 | `0x2000` | `0x8000` | `0xE000` | `0x10000` |

For merged images, use the offset specified by the build. The ESP flash path checks the chip and attempts to read the flash size. These offsets are for separate components. They do not supply a missing bootloader.
</details>

## Interfaces

The desktop window uses WebView2 on Windows, QtWebEngine on Linux or WebKit on macOS. Web mode serves the workspace to a browser. Ctrl+M switches between Simple and Pro. A separate interactive terminal runs without a browser. See [host requirements](docs/RECOMMENDED-SPECS.md).

## Quick start

```bash
# From the checkout with Python 3.12 or later
python -m pip install -e ".[desktop]"
cyber-controller --ui desktop
cyber-controller --ui web
cyber-controller --ui terminal
```

Choose one launch command. Without `--ui`, the app normally offers a picker. Linux without a graphical display defaults to web mode. The default browser address is `127.0.0.1:5000`. Use `--ui web --no-browser` to serve without opening a browser. See [phone access and TLS](docs/MOBILE-REMOTE.md) before enabling network access.

For a prebuilt copy, choose your platform on the [release page](https://github.com/LxveAce/cyber-controller/releases/latest). Check the file against `SHA256SUMS.txt` and review any VirusTotal report. Windows SmartScreen may warn about unsigned files. See [Windows download checks](docs/WINDOWS-SECURITY.md).

The Linux x64 binary requires glibc 2.35 or later and is built on Ubuntu 22.04. The Linux ARM64 binary requires glibc 2.39 or later and is built on Ubuntu 24.04. A graphical session is required for the desktop window. Use `--ui web` on a headless machine. The two Linux downloads have different compatibility floors.

After downloading on Linux, grant executable permission and launch from a terminal. For x64:

```bash
chmod +x cyber-controller-v2.0.1-linux-x64
./cyber-controller-v2.0.1-linux-x64
```

Use the `linux-arm64` filename for ARM64. If startup fails, keep the terminal error with your distribution and version when reporting it.

### Update the app

In Settings → Updates, press Check now. An automatic check never installs anything. In the Windows single-file build's own window, press Download and check update for the offered stable release. Press Restart when safe to install it after the app closes. Check the running version when it reopens.

The app keeps one previous program beside the new one. Choose Go back to the kept version and confirm to put an identified copy back. This changes the program only. Installer users need the new installer. For other builds use the release page, or update your source checkout.

## Security

The application includes authenticated web access, CSRF protection, restricted download handling, integrity checks where profiles provide hashes, and optional access controls. Their scope and remaining limits are described in [SECURITY.md](SECURITY.md). These controls are not a blanket security certification. Please use the reporting address there for sensitive findings instead of posting them in a public issue.

## Dead Man's Switch

[Dead Man's Switch](https://github.com/LxveAce/deadmans-switch) is a submodule for owner-controlled provisioning. Setup prepares a bundle on the computer. It does not protect or flash a board by itself. Device can answer a board's unlock request. A wrong answer can cause irreversible erasure. Read the project's safety and compatibility documentation first.

## Current development priorities

A page for the Meshtastic node list and messages is now part of Device → Mesh. Hardware verification remains separate for each board and operation. See [open questions](docs/ROADMAP-FUTURE.md). There are no delivery dates for proposed hardware or kits. The [browser flasher](https://cybercontroller.org) is a separate tool with its own browser and board requirements.

## Learn more and get help

| For… | Go to |
|------|-------|
| Firmware library and downloads | [cybercontroller.org](https://cybercontroller.org) |
| Selected hardware and firmware guides, with PDFs | [cyber-controller-guides](https://github.com/LxveAce/cyber-controller-guides) |
| Full version history + what changed | [CHANGELOG.md](CHANGELOG.md) · [Releases](https://github.com/LxveAce/cyber-controller/releases) |
| Security posture + reporting | [SECURITY.md](SECURITY.md) |
| Windows download trust / verification | [`docs/WINDOWS-SECURITY.md`](docs/WINDOWS-SECURITY.md) |
| Which UI for which machine | [`docs/RECOMMENDED-SPECS.md`](docs/RECOMMENDED-SPECS.md) |
| Network scans with Recon, and what it does beside Nmap | [`docs/RECON.md`](docs/RECON.md) |
| Questions, help, or just to talk it through | [discord.gg/lxvelabs](https://discord.gg/lxvelabs) |

## Ecosystem

| Project | What |
|---------|------|
| [headless-marauder-gui](https://github.com/LxveAce/headless-marauder-gui) | Retired standalone predecessor, archived for reference |
| [Universal Flasher](https://github.com/LxveAce/universal-flasher) | Retained firmware/catalog and web-flasher supporting work |
| [deadmans-switch](https://github.com/LxveAce/deadmans-switch) | Anti-forensic firmware provisioner |
| [cybercontroller.org](https://cybercontroller.org) | Project site, firmware library and downloads |
| [esp32marauder.com](https://esp32marauder.com) | ESP32 security-tools hub |

## Contributing

Issues and PRs welcome. Run `python -m pytest` before submitting. The suite covers the flash core, protocols, backends, the security hardening, and the broadcast engine.

## Credits

Cyber Controller flashes, drives, and coordinates firmware and tools it did not write. It builds on the work of many upstream authors, none of whom endorse it. Firmware images are normally downloaded from upstream sources. Profiles with known SHA-256 pins enforce them. Verification coverage varies by profile. Bundled tools and dependencies retain their upstream licenses and credits. Full acknowledgments + licenses in [CREDITS.md](CREDITS.md).

These contributors helped shape the project.

- [ESP Terminator](https://espterminator.com) helped shape the ESP32 firmware list.
- [JustCallMeKoko](https://github.com/justcallmekoko/ESP32Marauder) maintains ESP32 Marauder. Its project and wiki document the commands, boards and offsets used here.
- RedneckNetrunner (GOS Discord) contributed coverage requests and real-device testing that shaped the M5 / Cardputer support.

Trademarks belong to their respective owners.

## License

MIT. Copyright © 2026 [LxveAce](https://github.com/LxveAce). See [LICENSE](LICENSE).

## Connect

**Discord:** [discord.gg/lxvelabs](https://discord.gg/lxvelabs) · **GitHub:** [@LxveAce](https://github.com/LxveAce) · **Email:** LxveLabs@proton.me (business) · lxveace@proton.me (direct) · **Sites:** [lxvelabs.com](https://lxvelabs.com) · [cybercontroller.org](https://cybercontroller.org)

---

<div align="center">

Built by [LxveAce](https://github.com/LxveAce) · a LxveLabs project

Hardware supported by [PCBWay](https://www.pcbway.com).

</div>
