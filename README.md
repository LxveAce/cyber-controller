# Cyber Controller

Cyber Controller helps you test firmware and radio equipment. With several boards on the bench, you can see which board is on each port, read an ESP32's USB output and back up its flash before trying another build. The same workspace runs on the desktop and in a browser.

**[Download v2.1.0-beta.1](https://github.com/LxveAce/cyber-controller/releases/tag/v2.1.0-beta.1)**, a prerelease published on December 16, 2026. [v2.0.1](https://github.com/LxveAce/cyber-controller/releases/tag/v2.0.1) is still the latest final release.

This source is 2.1.0-beta.3, the next prerelease. Its downloads appear on the [releases page](https://github.com/LxveAce/cyber-controller/releases) once it is published. See [what's new](#new-in-210-beta2) or [choose a download](#download-cyber-controller).

![Device dashboard with connection controls and an empty Device Health table](assets/dashboard.png)

Use only equipment, networks and data you own or have explicit permission to test. Read the [disclaimer](DISCLAIMER.md) before connecting hardware.

## Try the workspace

To try the beta without a board, open **Offline Data** and choose **Transcript replay (simulated)**.
Load the [sample transcript](tests/fixtures/transports/lxveos-passive-v1.json) from this checkout and select **Replay**.
You'll see two incoming lines and a disconnect.

Keep secrets out of transcripts. The app sends them to its server.

<details>
<summary>See the five events in the simulated replay</summary>

![Offline Data shows one scripted write and two received lines between connection and disconnection](assets/replay.png)

</details>

With a board connected, start in **Device → Dashboard**. If **Identify** gets conflicting replies, check the board before choosing a firmware name. Your choice tells the app how to read replies and which commands to show. It doesn't change what's on the board.

- In **Device → Firmware**, compare builds and queue writes. The app runs one job at a time. Check **Kept downloads** for the exact ESP build and boot files before going offline.
- In **Terminal**, read what a board prints. **Operate → Macros** lets you record commands and preview a run without sending them. Check saved steps for passwords.
- In **Drive**, compare two survey sessions. Open a saved trail in **Map** to check where a reading came from. You can also import Nmap XML in **Recon** to review earlier results.
- In **Radio**, compare spectrum snapshots with a receiver's live sweep. **Alerts** shows the evidence behind a detection. Check the age of a reading before you rely on it.

<details>
<summary>Compare device reports, mesh messages and sensor nodes</summary>

| What you want to do | Where to look | What the result tells you |
| --- | --- | --- |
| **Observe connected devices** | **Hunt** shows Wi-Fi channel counts and Bluetooth LE signal history. It has no page for Meshtastic node messages. | Check the source and age of each report. Nearby devices can supply misleading names. |
| **Meshtastic node** | **Device → Mesh** has a status card and a list of nodes and channels. The app sends a message to a peer or channel. Messages sent and received while it runs stay in memory. | Sending does not confirm delivery. Messages are gone when the app closes. The topology shows who heard whom, but the positions of other nodes are not shown. There's no page yet for editing radio settings. |
| Scanner boards | **Scanner Nodes → Hub** lists members and pending requests. | Check each board's reply under **Plan**. A board can reject a survey plan. |
| Wireless sensors | **Device → Mesh → Provisioned Nodes** shows why the [sensor sketches](firmware/README.md) cannot exchange messages with the app. | The app cannot put a key into a node. The two sides use different keys. |

</details>

## New in 2.1.0-beta.3

These changes are in 2.1.0-beta.3. Some have no controls in the app yet.

- Recon saves results from a new network inventory scanner in its scan history.
- The capture code reads and writes PCAP and PCAPNG files. Packet records keep exact timestamps. Display filters match packets by field value.
- New readers summarize saved UNO Q and StackChan surveys and separate optical and radio events in XIAO logs.
- A beta opens the new workspace after sign-in. Settings / Appearance can make the existing pages the default again.
- New preview pages in Scan, Capture, Analyze, Followers and Operate run on offline, synthetic or sample data. Their target actions are simulated reviews, and they send nothing to a device yet.

See the [changelog](CHANGELOG.md#210-beta2-2026-12-16) for more detail.

## Hardware and firmware

The `dev` catalog has [**53 firmware profiles** across several board families][firmware%20profiles-53-catalog]. It pairs ESP boards with esptool, Flipper Zero with qFlipper and the Realtek BW16 with ImageTool. The Orbic RC400L has a separate RayHunter installer.

[firmware%20profiles-53-catalog]: site-data.json

Check the exact board before you write. For example, the [Meshtastic profile](src/config/profiles/meshtastic.json) lists an ESP32-S3 for both Heltec LoRa boards, with 8 MB of flash on the V3 and 16 MB on the V4. The chip alone can't tell you the display or pin layout.

**Marauder on ESP32-C5 and C6 installs in full.** Each board gets its own bootloader, partition table and OTA data from upstream's v1.21.1 installer archive, each pinned by SHA-256. Writes to real C5 and C6 boards still await hardware verification.

The catalog includes `lab-only` and `illegal-tx` warnings. Use a controlled lab for authorized testing. Never operate a jammer on air.

<details>
<summary>See the firmware picker, local files and backup controls</summary>

![Narrow Firmware view with the Bruce profile, build selector and backup option](assets/firmware.png)

![Firmware on a desktop showing kept downloads, board backups, local file inspection and the job queue](assets/backups.png)

</details>

<details>
<summary>Compare all 53 profiles by board and flash tool</summary>

53 firmware profiles ship in `src/config/profiles/`. Each JSON file counts once, including the custom file option. The `boards` arrays contain 149 entries in total. A board can appear under several profiles. Some profiles also find builds by release filename.

The [project count](scripts/site_data_manual.json) includes 5 flash backends. It counts esptool, qFlipper, ADB, SD images and Realtek ImageTool. The firmware list has no general ADB flash button. Use **SD card images** for Raspberry Pi images.

The table names the tool associated with each profile. **Source only** means there's no image to download here. The app checks a download against a SHA-256 hash when the profile provides one. Some builds need a local file.

Flashing with cc2538-bsl, hackrf_spiflash, nRF DFU and dfu-util has yet to be validated on real silicon. The workspace withholds the ordinary Flash button for these tools.

| Firmware | Purpose | Chips / boards | Backend |
| --- | --- | --- | --- |
| **ESP32 Marauder** | Wi-Fi and Bluetooth LE research | ESP32 / S2 / S3 / C5 / C6 | esptool |
| Bruce | Wireless and infrared tools | ESP32, S3, C5, C6, P4 | esptool |
| GhostESP | Wi-Fi and Bluetooth LE tools | ESP32, S2, S3, C3, C5, C6 | esptool |
| ESP32-DIV | Wireless tools with on-board controls | ESP32 CYD or DIV v1, S3 for v2 | esptool |
| ESP-AT | AT command modem | ESP32, S2, S3, C3 | esptool, local file |
| M5Launcher | Firmware and SD app launcher by bmorcelli | ESP32, S3, C3, C5, C6, P4, S31 | esptool |
| M5Stick NEMO | Wireless tools | StickC Plus2, Cardputer, StickS3 | esptool |
| T-REX | Handheld terminal | T-Deck and T-Deck Plus | esptool |
| ESP32 Bit Pirate | Hardware bus tools | XIAO ESP32-S3, Cardputer, T-Embed | esptool |
| LxveOS | Security panel and serial interface | ESP32, S3 | esptool |
| HaleHound | Wi-Fi tools | ESP32 Cheap Yellow Display | esptool, source only |
| M5Gotchi `lab-only` | Wi-Fi monitor | Cardputer, Stick-S3 | esptool |
| MinigotchiV3 `lab-only` | Wi-Fi monitor | Dual-core ESP32, S3 | esptool, source only |
| ESP32 Dual-Band Wardriver | Passive survey logger | ESP32-C5-DevKitC-1 | esptool |
| ESP32 BLE Collector | Bluetooth LE logging to SD | M5Stack Core2, Fire, Basic, CoreS3, Odroid-GO | esptool, app update only |
| Wi-Fi and Bluetooth LE scanner node | Reports nearby networks and devices over USB. Flashing clears the node's settings. | ESP32-C3, C5, C6, S3 | esptool |
| Meshtastic | Mesh messaging | Heltec LoRa V3 and V4, selected nRF52840, RP2040 and RP2350 boards | esptool or UF2 |
| MeshCore | Mesh companion and repeater | ESP32, S3, C3, C6 | esptool |
| MCLite | MeshCore fork | T-Deck Plus, T-Watch Ultra | esptool |
| RNode | Reticulum radio interface | ESP32, S3 | esptool |
| RNode Firmware (nRF52) | Reticulum radio interface | RAK4631, T-Echo, Heltec T114 | nRF DFU |
| Nautilus | Sub-GHz radio | T-Embed CC1101 | esptool |
| CatSniffer V3 | Radio traffic capture | CC1352P7 radio with RP2040 bridge | cc2538-bsl for the radio |
| Z-Stack Coordinator | Zigbee coordinator | SONOFF Zigbee 3.0 USB Dongle Plus (ZBDongle-P, CC2652P) | cc2538-bsl |
| Sniffle `lab-only` | Bluetooth LE capture | CC2652P, CatSniffer V3 | cc2538-bsl |
| WHAD ButteRFly `lab-only` | Wireless protocol research | Nordic and Makerdiary nRF52840 dongles | nRF DFU |
| nRF Sniffer for 802.15.4 | Passive capture for Wireshark | Nordic PCA10059 | nRF DFU, no fixed download |
| AirTag Scanner | Tracker detection | ESP32, S3 | esptool, source only |
| Chasing Your Tail NG | Tracker analysis | ESP32 listing, no prebuilt image | esptool, source only |
| Flock-You | Camera detection | ESP32-S3 | esptool, source only |
| OUI-Spy | Device identification | ESP32-S3 | esptool, source only |
| Sky-Spy | Drone Remote ID receiver | ESP32-S3, C5 | esptool, source only |
| WiFi Drone Remote-ID Detector | Passive Remote ID receiver | XIAO ESP32-C3 and S3 | esptool |
| RayHunter | Cell site monitoring | Orbic RC400L | Network installer |
| Flipper Zero Momentum | Alternative firmware | Flipper Zero | qFlipper |
| Flipper Zero RogueMaster | Alternative firmware | Flipper Zero | qFlipper |
| Flipper Zero Unleashed | Alternative firmware | Flipper Zero | qFlipper |
| Pwnagotchi `lab-only` | Wi-Fi monitoring | Raspberry Pi | SD image |
| RaspyJack | Software overlay | Raspberry Pi | SD profile, install script only |
| Kali Linux ARM | Operating system | Raspberry Pi | SD profile, no single image |
| POSEIDON `illegal-tx` | Includes jamming functions | M5Stack Cardputer-Advance | esptool |
| PortaPack Mayhem `illegal-tx` | Receiver and transmitter applications | HackRF with PortaPack | hackrf_spiflash |
| BW16 Deauther | Deauthentication, authorized lab only | BW16 RTL8720DN | Realtek ImageTool |
| Hydra32 | Deauthentication, authorized lab only | ESP32 DevKit V1 | esptool |
| ESP8266 Deauther | Deauthentication, authorized lab only | D1 mini, NodeMCU, DSTIKE | esptool |
| WiFiDuck | Keyboard emulation, authorized lab only | ESP8266 | esptool |
| ESP32 WiFi Penetration Tool | Wi-Fi security testing, authorized lab only | ESP32 DevKit | esptool |
| M5PORKCHOP | Wireless security testing, authorized lab only | M5Cardputer | esptool |
| BlueJammer-V2 (BW16) `illegal-tx` | LAB-ONLY / illegal to operate | BW16 | Realtek ImageTool |
| BlueJammer-V2 (ESP32) `illegal-tx` | LAB-ONLY / illegal to operate | ESP32 | esptool |
| nRF BlueNullifier 2 `illegal-tx` | LAB-ONLY / illegal to operate | ESP32 | esptool |
| BlueStress `illegal-tx` | LAB-ONLY / illegal to operate | ESP32 | esptool, unpublished and unavailable to flash |
| Custom / local `.bin` | Your own image | Matching ESP board | esptool, local file |

</details>

<!-- STATUS-ROADMAP:START -->
## Download Cyber Controller

### v2.1.0-beta.1 prerelease

| Platform | Beta download |
| --- | --- |
| Windows x64 installer | [cyber-controller-v2.1.0-beta.1-windows-x64-setup.exe](https://github.com/LxveAce/cyber-controller/releases/download/v2.1.0-beta.1/cyber-controller-v2.1.0-beta.1-windows-x64-setup.exe) |
| Windows x64 portable | [cyber-controller-v2.1.0-beta.1-windows-x64.exe](https://github.com/LxveAce/cyber-controller/releases/download/v2.1.0-beta.1/cyber-controller-v2.1.0-beta.1-windows-x64.exe) |
| Linux x64 | [cyber-controller-v2.1.0-beta.1-linux-x64](https://github.com/LxveAce/cyber-controller/releases/download/v2.1.0-beta.1/cyber-controller-v2.1.0-beta.1-linux-x64) |
| Linux ARM64 | [cyber-controller-v2.1.0-beta.1-linux-arm64](https://github.com/LxveAce/cyber-controller/releases/download/v2.1.0-beta.1/cyber-controller-v2.1.0-beta.1-linux-arm64) |
| macOS on Apple Silicon | [cyber-controller-v2.1.0-beta.1-macos-arm64](https://github.com/LxveAce/cyber-controller/releases/download/v2.1.0-beta.1/cyber-controller-v2.1.0-beta.1-macos-arm64) |

Before running the beta, compare the SHA-256 of your download with the entry for that filename in [SHA256SUMS.txt](https://github.com/LxveAce/cyber-controller/releases/download/v2.1.0-beta.1/SHA256SUMS.txt).

**Both Windows builds are unsigned.** See [how to check a Windows download](docs/WINDOWS-SECURITY.md) if you get a warning.

### v2.0.1 stable

For the latest final release, choose your platform under **Assets** on the [v2.0.1 release page](https://github.com/LxveAce/cyber-controller/releases/tag/v2.0.1). Check your download against that release's `SHA256SUMS.txt`.

On Linux, make the downloaded file executable. Here's how to start the stable x64 build.

```sh
chmod +x cyber-controller-v2.0.1-linux-x64
./cyber-controller-v2.0.1-linux-x64
```

Linux x64 needs glibc 2.35 or later. ARM64 needs glibc 2.39 or later. See [host requirements](docs/RECOMMENDED-SPECS.md) for desktop dependencies.
<!-- STATUS-ROADMAP:END -->

## Run from source

A default checkout uses `dev`. To match a download, check out the [v2.1.0-beta.1 tag](https://github.com/LxveAce/cyber-controller/tree/v2.1.0-beta.1) or the [v2.0.1 tag](https://github.com/LxveAce/cyber-controller/tree/v2.0.1) before installing.

Use Python 3.12 or later. In a virtual environment, run these commands from the repository root to open the workspace in your browser.

```sh
python -m pip install -e .
cyber-controller --ui web
```

On first launch, read the authorized-use notice and check the startup console for sign-in details.
The default address is `127.0.0.1:5000`. To leave the browser closed, run `cyber-controller --ui web --no-browser`.
Before allowing another device to connect, read [phone access and TLS](docs/MOBILE-REMOTE.md).

For a desktop window, install the desktop dependencies and start the same workspace.

```sh
python -m pip install -e ".[desktop]"
cyber-controller --ui desktop
```

For the interactive serial console, run `cyber-controller --ui terminal` and type `/help`.

## Limits and safety

**No new feature in 2.1.0-beta.1 or 2.1.0-beta.3 has been verified on hardware.** The [bench records](docs/HARDWARE-FIRMWARE-MATRIX.md) cover earlier builds. Where the app tracks evidence for a build, **Tools** can show "Proven on real hardware." or "Not proven on real hardware yet." The app lists no proven builds for cc2538-bsl, hackrf_spiflash, nRF DFU or dfu-util. Even a verified write doesn't tell you whether the board booted.

- **Wireless sensors cannot exchange messages with the app yet.** This limit doesn't apply to Meshtastic messages or scanner boards connected by USB.
- **Back up before writing.** Use the computer running the app with remote access off. An estimated flash size can leave an incomplete backup. The CYD display probe writes to the board. Wrong offsets or an interrupted write can leave a board unable to boot.
- **Check the drive.** An SD or OS image overwrites the entire selected drive. A successful UF2 copy doesn't tell you whether the board accepted the file.
- **Dead Man's Switch** setup prepares a bundle on the computer. It does not flash or protect a board. One wrong unlock answer can erase a board permanently.
- **STOP ALL** requests a stop. Read each board's result and check the equipment directly. A disconnected or locked board may still transmit. Do not rely on software to stop it.
- **Keep sensitive data local.** Persistent Bluetooth LE history and the activity log are readable text. A signed-in phone can control hardware and retry uploads. Inspect reports before sharing them. Use **Crack** only for offline recovery on data you're authorized to test.

The app uses two warning levels for dangerous commands.

- `lab-only` means **CONTROLLED-LAB-ONLY WARNING**. Deauthentication, brute force and spam require an authorized, controlled lab.
- `illegal-tx` means **ILLEGAL TRANSMISSION WARNING**. The app warns that on-air jamming is illegal under U.S. law (47 U.S.C. §333). Restrict study to an authorized, RF-shielded enclosure. The workspace has no BlueJammer-V2 control panel. Its profiles pin download hashes and the app does not bundle those firmware images.

You are responsible for lawful use. This hobby project comes without a warranty. You assume the risk.

### Current development priorities

A page for the Meshtastic node list and messages is available under **Device → Mesh**. Hardware verification remains open for the new work. Check [development status](docs/DEVELOPMENT-STATUS.md) for the limits of each feature and the [roadmap](docs/ROADMAP-FUTURE.md) for open questions.

## Guides and support

The full workspace has 15 pages, counting each top-level item in the [sidebar](src/ui/web/templates/reform.html) once. Press **Ctrl+K** to find a page or command. **Ctrl+M** switches between Simple and Pro. In **Settings → Help** you can read the guides offline.

<details>
<summary>See the keyboard shortcuts in Settings</summary>

![Help with keyboard shortcuts open for navigation, alerts, radio and other views](assets/shortcuts.png)

</details>

- [How to check a board, back up flash and restore it](docs/HOWTO.md)
- [Replay a saved transcript](docs/TRANSCRIPT-REPLAY.md)
- [Review network scans in Recon](docs/RECON.md)
- [Read RuView measurements](docs/ruview-workspace-operator.md)
- [Changes by version](CHANGELOG.md)

Report security issues privately using the address in [SECURITY.md](SECURITY.md). For other bugs, [open an issue](https://github.com/LxveAce/cyber-controller/issues) with the app version, your operating system and the steps that led to the problem. Remove personal details from logs first.

## License

Cyber Controller is a LxveLabs project by LxveAce. Copyright © 2026 LxveAce. [MIT license](LICENSE).

## Credits

Firmware and tools belong to their respective authors. Their inclusion does not imply endorsement. See [third-party credits and licenses](CREDITS.md). Trademarks belong to their owners.

Thanks to ESP Terminator for helping shape the ESP32 firmware list and to JustCallMeKoko for maintaining ESP32 Marauder and documenting its boards and commands. RedneckNetrunner from GOS Discord asked for M5 and Cardputer support and tested real devices. PCBWay supported the hardware work.

LxveLabs credits wirebits' nrfBlueNullifier (GPL-3.0) as a source for BlueStress and smoochiee's Noisy-boy as a reference for behavior and pin assignments.

## Contact

**Discord:** [discord.gg/lxvelabs](https://discord.gg/lxvelabs) · **GitHub:** [@LxveAce](https://github.com/LxveAce) · **Email:** LxveLabs@proton.me (business) · lxveace@proton.me (direct) · **Sites:** [lxvelabs.com](https://lxvelabs.com) · [cybercontroller.org](https://cybercontroller.org)
