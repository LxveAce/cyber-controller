# Credits & Acknowledgments

I built Cyber Controller to flash and control hardware. The firmware comes from
the projects below. Thanks to the firmware authors, tool maintainers, OS projects
and library developers whose work makes the profiles, flash backends and parsers
in this app possible.

**None of the projects, people, or organizations listed below endorse, sponsor, or are
affiliated with Cyber Controller.** I'm LxveAce, a self-taught developer. Cyber Controller is my independent hobby
project. All firmware, tools, distributions, trademarks, logos,
and copyrights named here belong to their respective owners. Firmware and OS images are normally
downloaded from their upstream sources rather than bundled with the app. Profiles with known SHA-256
pins enforce them. Signature and checksum coverage varies by image. A locally computed download hash
alone does not establish upstream authenticity. Bundled tools and dependencies retain their own
licenses and acknowledgments.

I checked the licenses against each project's published metadata where I could.
I marked unconfirmed entries with **`verify:`**. If I got your project's license
wrong, [let me know](#notes) and I'll correct it.

---

## Firmware projects (flashed / controlled)

These projects provide firmware that Cyber Controller can flash or communicate with. Profiles may
use the latest release, a named or pinned build, or a local image. Some entries need a separate local
build or have no downloadable image yet; a catalog entry is not a bundled firmware binary.

### ESP32 family (esptool / rtl8720 backends)

| Firmware | Author / Org | Upstream | License |
|----------|-------------|----------|---------|
| ESP32 Marauder | justcallmekoko (JustCallMeKoko) | https://github.com/justcallmekoko/ESP32Marauder | `verify:` (no LICENSE file detected in repo) |
| Bruce | BruceDevices / Pr3y & contributors | https://github.com/BruceDevices/firmware | AGPL-3.0 |
| GhostESP | GhostESP-Revival project | https://github.com/GhostESP-Revival/GhostESP | GPL-3.0 |
| HaleHound (CYD) | Jesse C. Hale (JesseCHale) | https://github.com/JesseCHale/HaleHound-CYD | `verify:` (custom / unrecognized LICENSE in repo) |
| ESP32-DIV | CiferTech | https://github.com/cifertech/ESP32-DIV | MIT |
| MinigotchiV3 | dj1ch | https://github.com/dj1ch/minigotchi-V3 | `verify:` (no LICENSE file detected in repo) |
| Meshtastic firmware | Meshtastic project | https://github.com/meshtastic/firmware | GPL-3.0 |
| Flock-You | colonelpanichacks (Colonel Panic) | https://github.com/colonelpanichacks/flock-you | `verify:` (no LICENSE file detected in repo) |
| OUI-Spy (unified-blue) | colonelpanichacks (Colonel Panic) | https://github.com/colonelpanichacks/oui-spy-unified-blue | `verify:` (no LICENSE file detected in repo) |
| Sky-Spy (drone RemoteID) | colonelpanichacks (Colonel Panic) | https://github.com/colonelpanichacks/Sky-Spy | `verify:` (no LICENSE file detected in repo) |
| AirTag Scanner | Matthew KuKanich (MatthewKuKanich) | https://github.com/MatthewKuKanich/ESP32-AirTag-Scanner | `verify:` (no LICENSE file detected in repo) |
| Chasing Your Tail NG | Argelius Labs | https://github.com/ArgeliusLabs/Chasing-Your-Tail-NG | MIT |
| T-REX firmware | Abdallah Natsheh (abdallahnatsheh) | https://github.com/abdallahnatsheh/T-REX-FIRMWARE | AGPL-3.0 |
| MCLite (MeshCore fork) | laserir | https://github.com/laserir/MCLite | MIT |
| ESP32 Bit Pirate | geo-tp | https://github.com/geo-tp/ESP32-Bit-Pirate | MIT |
| Hydra32 / ESP32-Deauther | SameerAlSahab | https://github.com/SameerAlSahab/ESP32-Deauther | GPL-3.0 |

### RTL8720DN / BW16 (AmebaD, rtl8720 backend)

| Firmware | Author / Org | Upstream | License |
|----------|-------------|----------|---------|
| BW16 Vampire Deauther (pre-built bundles flashed by CC) | vampel | https://github.com/vampel/vampel.github.io | MIT (repo); firmware binaries are **pre-compiled** |
| RTL8720dn-Deauther (the upstream deauther codebase referenced by CC) | tesa-klebeband | https://github.com/tesa-klebeband/RTL8720dn-Deauther | GPL-3.0 |

### Flipper Zero (qFlipper backend)

| Firmware | Author / Org | Upstream | License |
|----------|-------------|----------|---------|
| Momentum Firmware | Next-Flip / Momentum team | https://github.com/Next-Flip/Momentum-Firmware | GPL-3.0 |
| Unleashed Firmware | DarkFlippers | https://github.com/DarkFlippers/unleashed-firmware | GPL-3.0 |

### Single-board computers & devices (SD-image / ADB backends)

| Firmware / Image | Author / Org | Upstream | License |
|------------------|-------------|----------|---------|
| Pwnagotchi (maintained fork) | jayofelony (Jayofelony) | https://github.com/jayofelony/pwnagotchi | `verify:` (custom / unrecognized LICENSE in repo; pwnagotchi lineage is GPL-3.0) |
| RaspyJack | 7h30th3r0n3 | https://github.com/7h30th3r0n3/RaspyJack | MIT |
| RayHunter (IMSI-catcher detector) | Electronic Frontier Foundation (EFF) | https://github.com/EFForg/rayhunter | GPL-3.0 |
| Kali Linux ARM images | OffSec (Offensive Security) | https://www.kali.org/get-kali/ · https://kali.download/arm-images/ | distribution of many packages under their own licenses; "Kali Linux" is a trademark of OffSec |

### Closed-source / pre-compiled firmware

These ship as vendor binaries only; there is no open build to compile from. Cyber
Controller fetches the official release binaries (pinned + SHA-256 verified) and never
redistributes them. They are included strictly as flash-and-study targets; CC exposes no
transmit/operate control for them.

| Firmware | Author / Org | Official source | License / status |
|----------|-------------|-----------------|------------------|
| BlueJammer-V2 (ESP32 engine + BW16 controller) | EmenstaNougat (@emensta) | Official site: https://emensta.pages.dev · Repo: https://github.com/EmenstaNougat/BlueJammer-V2 | **closed-source / pre-compiled** (no LICENSE file detected; binaries pinned, never vendored) |
| BW16 Vampire Deauther (binary bundles) | vampel | https://github.com/vampel/vampel.github.io | **pre-compiled** bundles (repo is MIT; the flashed `.bin` images are prebuilt) |

---

## Field survey, radio nodes & alerts

The drive survey, the survey files, the SDR and LoRa receivers and the alert categories cover
ground that other projects covered first. The code for them here was written for this app and
none of these projects is bundled or copied. Where a file layout, a wire format or a list of
names has to match theirs so that their files and hardware work with Cyber Controller, it does.

| Project | Author / Org | Upstream | License | What Cyber Controller owes it |
|---------|-------------|----------|---------|-------------------------------|
| Quartermaster | Valleytech Custom Solutions | https://github.com/valleytechsolutions/Quartermaster | GPL-3.0 | The shape of the drive survey and its session files, the idea of a fleet of scanner nodes with a hub, upload queueing, and much of the SDR, LoRa and aircraft feature set. Its wardrive, mesh and aircraft files import here. The scanner node firmware in the flash list is theirs, unchanged: Cyber Controller downloads the published image from their repository when you flash a node, checks its SHA-256, and then talks to the node in the firmware's own line protocol. |
| SquachWatch (through SquachWatch-CYD) | Talking Sasquach; CYD port by skizzophrenic | https://github.com/skizzophrenic/SquachWatch-CYD | GPL-3.0 | The detection types that the alert categories follow, by name. |
| Dragon Detector | Valleytech Custom Solutions | https://github.com/valleytechsolutions/dragon-detector | MIT | The adult-device and car-alarm alert kinds, and the alert lines a detector prints over USB, which Cyber Controller reads. |

---

## Flashing & tooling

These tools write the bytes to the device. Cyber Controller calls them directly
instead of implementing its own versions.

| Tool | Author / Org | Link | License |
|------|-------------|------|---------|
| esptool | Espressif Systems | https://github.com/espressif/esptool | GPL-2.0 |
| Realtek AmebaD ImageTool / `upload_image_tool` | Realtek Semiconductor | https://www.realtek.com (Ameba IoT SDK) | `verify:` (proprietary Realtek SDK tooling) — **provided by the user, not bundled or redistributed by this project** |
| qFlipper | Flipper Devices Inc. | https://github.com/flipperdevices/qFlipper | GPL-3.0 |

---

## Python libraries

I wrote Cyber Controller in Python. Thanks to the authors and maintainers of these
open-source libraries listed in `pyproject.toml`.

### Runtime dependencies

| Library | Author / Org | Link | License |
|---------|-------------|------|---------|
| PyQt5 | Riverbank Computing | https://www.riverbankcomputing.com/software/pyqt/ | GPL-3.0 (or commercial) |
| pyserial | Chris Liechti | https://github.com/pyserial/pyserial | BSD-3-Clause |
| esptool | Espressif Systems | https://github.com/espressif/esptool | GPL-2.0 |
| requests | Kenneth Reitz & the Python Software Foundation | https://github.com/psf/requests | Apache-2.0 |
| psutil | Giampaolo Rodolà | https://github.com/giampaolo/psutil | BSD-3-Clause |
| cryptography | Python Cryptographic Authority (PyCA) | https://github.com/pyca/cryptography | Apache-2.0 OR BSD-3-Clause |

### Optional / extras dependencies

| Library | Author / Org | Link | License |
|---------|-------------|------|---------|
| Flask (`web` extra) | Pallets | https://github.com/pallets/flask | BSD-3-Clause |
| Flask-SocketIO (`web` extra) | Miguel Grinberg | https://github.com/miguelgrinberg/Flask-SocketIO | MIT |
| pytest (`dev` extra) | Holger Krekel & the pytest-dev team | https://github.com/pytest-dev/pytest | MIT |
| Ruff (`dev` extra) | Astral | https://github.com/astral-sh/ruff | MIT |
| setuptools (build) | Python Packaging Authority (PyPA) | https://github.com/pypa/setuptools | MIT |

---

## Operating-system images (Software-OS writer)

The OS writer can write these bootable operating systems to a removable USB drive. Images come from
the project's official source or a local file and are written **as-is**. The app reports whether it
verified a signature, matched only a checksum, or could not verify the image. Cyber Controller does
**not** host, mirror, repackage or redistribute these OS images.

| OS image | Author / Org | Official source | License / status |
|----------|-------------|-----------------|------------------|
| Kali Linux | OffSec (Offensive Security) | https://www.kali.org/get-kali/ | Debian-derived distribution; thousands of packages under their own licenses (GPL/BSD/MIT/…). "Kali Linux" is a trademark of OffSec. |
| Tails (The Amnesic Incognito Live System) | The Tails project | https://tails.net/ | `verify:` GPL-3.0-or-later (project code); bundles Debian packages under their own licenses |
| Arch Linux | The Arch Linux project & maintainers | https://archlinux.org/download/ | Distribution of packages under their own licenses; "Arch Linux" name/logo are trademarks |

---

## Community contributions & feedback

Thanks to **RedneckNetrunner** from GOS Discord for telling me which firmware he
carries every day, asking for support and testing it on his own hardware. His
reports helped me decide which profiles and controls to add.

- His daily firmware list led to the **M5PORKCHOP** and **M5Gotchi** profiles.
- He asked for **Evil-M5** support (Evil Cardputer, EvilM5Core and EvilM5Project).
- He reported on **GhostESP** and **ESP32 Marauder** on **M5Cardputer** and
  **M5StickC**. He said Marauder on Cardputer had "until recently been extremely
  rough" and confirmed GhostESP ran well on his M5StickC.
- He also uses **ESP32 Bus Pirate** and **Bruce** daily and asked me to keep
  supporting both.
- He wanted to control a Cardputer from a PC, much like qFlipper, and to open
  the connection and operation panels in a larger window. That led to these
  changes in Device View.

The pop-out keeps the firmware skin's aspect ratio as you resize it, without
letterboxing (DV1). Zoom options include Fit, nearest-neighbor scaling at
1×, 2× and 3×, and 1:1 (DV2). The Marauder, GhostESP and ESP32-DIV skins each
use their own colors. Each skin is a reconstruction (DV3). None is a screen capture.
He also uses Bruce. Each final menu item in the reconstructed Bruce skin maps
to a real serial command. Items that need arguments are marked to prevent an
incomplete command (DV4).

His Cardputer request also changed how the app sizes each view. Aspect ratio,
zoom and hit testing follow the board's resolution, such as 240×135 landscape
for Cardputer and 135×240 for M5StickC (CP1). Cardputer Remote combines the
skin with a raw CLI console (CP2). Both inputs go through the same firmware
match, safety confirmation and write checks.

The menus started in the Qt pop-out. The plain Tkinter build now uses the same
menu model and offers the same Device View controls as Qt and the web app
(DV-tk). Menu selections use the same guarded serial writes and safety checks.

## Notes

- **No endorsement.** None of the projects, authors, or organizations above endorse,
  sponsor, or are affiliated with Cyber Controller. Their inclusion documents
  interoperability, not partnership.
- **Image sources and bundled tools.** Firmware profiles and the OS catalog describe where to get
  images; they do not include an image library. Known SHA-256 pins are enforced where provided.
  Bundled tools and dependencies carry their upstream licenses; proprietary tools such as
  Realtek's `upload_image_tool` must be supplied by the user.
- **Trademarks & copyrights** belong to their respective owners. Project names, logos, and
  marks are used here only for identification and attribution.
- **Licenses marked `verify:`** could not be confidently confirmed from published metadata
  at the time of writing and should be checked against the upstream project before you rely
  on them. Corrections are welcome.
- If you're an upstream author, open an issue at https://github.com/LxveAce/cyber-controller/issues
  and I'll correct, expand or remove your project's attribution as requested.
