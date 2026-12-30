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
| ESP32 Marauder | Just Call Me Koko (justcallmekoko) | https://github.com/justcallmekoko/ESP32Marauder | [MIT](https://github.com/justcallmekoko/ESP32Marauder/blob/master/LICENSE) |
| Bruce | BruceDevices / Pr3y & contributors | https://github.com/BruceDevices/firmware | AGPL-3.0 |
| GhostESP | GhostESP-Revival project | https://github.com/GhostESP-Revival/GhostESP | GPL-3.0 |
| HaleHound (CYD) | Jesse C. Hale (JesseCHale) | https://github.com/JesseCHale/HaleHound-CYD | HaleHound-CYD proprietary license. CiferTech's ESP32-DIV retains its MIT notice. |
| ESP32-DIV | CiferTech | https://github.com/cifertech/ESP32-DIV | MIT |
| MinigotchiV3 | dj1ch | https://github.com/dj1ch/minigotchi-V3 | `verify:` (no LICENSE file detected in repo) |
| Meshtastic firmware | Meshtastic project | https://github.com/meshtastic/firmware | GPL-3.0 |
| Flock-You | colonelpanichacks (Colonel Panic) | https://github.com/colonelpanichacks/flock-you | MIT |
| OUI-Spy (unified-blue) | colonelpanichacks (Colonel Panic) | https://github.com/colonelpanichacks/oui-spy-unified-blue | MIT |
| Sky-Spy (drone RemoteID) | colonelpanichacks (Colonel Panic) | https://github.com/colonelpanichacks/Sky-Spy | MIT |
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
| Pwnagotchi (maintained fork) | jayofelony (Jayofelony) | https://github.com/jayofelony/pwnagotchi | GPL-3.0 text in the fork's LICENSE |
| RaspyJack | 7h30th3r0n3 | https://github.com/7h30th3r0n3/RaspyJack | MIT |
| RayHunter (IMSI-catcher detector) | Electronic Frontier Foundation (EFF) | https://github.com/EFForg/rayhunter | GPL-3.0 |
| Kali Linux ARM images | OffSec (Offensive Security) | https://www.kali.org/get-kali/ · https://kali.download/arm-images/ | distribution of many packages under their own licenses; "Kali Linux" is a trademark of OffSec |

### Other projects in the profile catalog

These are the upstream projects named in the [board profiles](src/config/profiles/).
Thanks to the maintainers listed here. I use their project names to identify
the firmware each profile refers to. A repository license doesn't necessarily
cover every binary or third-party component in a release.

| Project | Author or project account | Repository license or notice |
|---|---|---|
| ESP32-BLECollector | tobozo | MIT |
| CatSniffer-Firmware | Electronic Cats | CERN Open Hardware Licence v1.2 in the repository. Check individual firmware terms. |
| drone-mesh-mapper | colonelpanichacks | MIT |
| ESP32DualBandWardriver | justcallmekoko | MIT |
| esp32-wifi-penetration-tool | risinek | MIT |
| esp8266_deauther | Spacehuhn Technologies | MIT text with an additional notice about marketing and redistribution |
| ESP-AT | Espressif Systems | Apache-2.0 |
| RogueMaster Flipper firmware | RogueMaster | GPL-3.0 |
| LxveOS | LxveAce / LxveLabs | MIT for the core |
| M5Gotchi | Devsur11 | MIT |
| Launcher | bmorcelli | MIT |
| M5Stick-NEMO | Noah Axon (n0xa) | GPL-2.0 or GPL-3.0 |
| Mayhem firmware | portapack-mayhem | GPL-3.0 |
| MeshCore | meshcore-dev | MIT |
| minigotchi-ESP32 | dj1ch | GPL-3.0 |
| Nautilus-Firmware | n0xa | GPL-3.0 |
| nRF-Sniffer-for-802.15.4 | Nordic Semiconductor ASA | Nordic Semiconductor's license with hardware-specific terms |
| nrfBlueNullifier | wirebits | GPL-3.0 |
| M5PORKCHOP | 0ct0sec | MIT |
| poseidon | GeneralDussDuss | `verify:` upstream terms unconfirmed |
| RNode_Firmware | Mark Qvist | GPL-3.0 |
| Sniffle | NCC Group | GPL-3.0 |
| butterfly | whad-team | MIT |
| WiFiDuck | Spacehuhn Technologies | MIT |
| Z-Stack-firmware | Koenkk | MIT for the repository |

For LxveAce's BlueStress, LxveLabs also credits wirebits' nrfBlueNullifier
(GPL-3.0) and smoochiee's Noisy-boy for the references described in the
[README](README.md#credits). I couldn't confirm separate license terms for
BlueStress or Noisy-boy.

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

These projects informed the drive survey, session files, SDR and LoRa support
and alert categories. I wrote the code for Cyber Controller. It follows the
file layouts, wire formats and names needed for compatibility. None of the
three projects is copied into the app or bundled with it.

| Project | Author / Org | Upstream | License | What Cyber Controller owes it |
|---------|-------------|----------|---------|-------------------------------|
| Quartermaster | Valleytech Custom Solutions | https://github.com/valleytechsolutions/Quartermaster | GPL-3.0 from 1.2.2, MIT on earlier releases | The shape of the drive survey and its session files, the idea of a fleet of scanner nodes with a hub, upload queueing, and much of the SDR, LoRa and aircraft feature set. Its wardrive, mesh and aircraft files import here. The scanner node firmware in the flash list is theirs, unchanged: Cyber Controller downloads the published image from their repository when you flash a node, checks its SHA-256, and then talks to the node in the firmware's own line protocol. |
| SquachWatch (through SquachWatch-CYD) | Talking Sasquach; CYD port by skizzophrenic | https://github.com/skizzophrenic/SquachWatch-CYD | GPL-3.0 | The detection types that the alert categories follow, by name. |
| Dragon Detector | Valleytech Custom Solutions | https://github.com/valleytechsolutions/dragon-detector | MIT | The adult-device and car-alarm alert kinds, and the alert lines a detector prints over USB, which Cyber Controller reads. |

---

## Flashing & tooling

These tools write the bytes to the device. Cyber Controller calls them directly
instead of implementing its own versions.

| Tool | Author / Org | Link | License |
|------|-------------|------|---------|
| esptool | Fredrik Ahlberg, Angus Gratton and Espressif Systems | https://github.com/espressif/esptool | GPL-2.0-or-later (5.6.0) |
| Realtek AmebaD ImageTool / `upload_image_tool` | Realtek Semiconductor | https://www.realtek.com (Ameba IoT SDK) | `verify:` proprietary Realtek SDK tooling. Users supply their own copy. Cyber Controller doesn't bundle or redistribute it. |
| qFlipper | Flipper Devices Inc. | https://github.com/flipperdevices/qFlipper | GPL-3.0 |

---

## Python libraries

I wrote Cyber Controller in Python. Thanks to the authors and maintainers of these
open-source libraries listed in `pyproject.toml`.

### Runtime dependencies

| Library | Author / Org | Link | License |
|---------|-------------|------|---------|
| PyQt5 (non-Windows) | Riverbank Computing | https://www.riverbankcomputing.com/software/pyqt/ | GPL-3.0 (or commercial) |
| pyserial | Chris Liechti | https://github.com/pyserial/pyserial | BSD-3-Clause |
| esptool | Fredrik Ahlberg, Angus Gratton and Espressif Systems | https://github.com/espressif/esptool | GPL-2.0-or-later (5.6.0) |
| requests | Kenneth Reitz & the Python Software Foundation | https://github.com/psf/requests | Apache-2.0 |
| psutil | Giampaolo Rodolà | https://github.com/giampaolo/psutil | BSD-3-Clause |
| cryptography | Python Cryptographic Authority (PyCA) | https://github.com/pyca/cryptography | Apache-2.0 OR BSD-3-Clause |
| Flask | Pallets | https://github.com/pallets/flask | BSD-3-Clause |
| Flask-SocketIO | Miguel Grinberg | https://github.com/miguelgrinberg/Flask-SocketIO | MIT |
| esp-idf-nvs-partition-gen | Espressif Systems | https://pypi.org/project/esp-idf-nvs-partition-gen/ | Apache-2.0 |
| pyzipper | Daniel Hillier | https://pypi.org/project/pyzipper/ | MIT |
| defusedxml | Christian Heimes | https://pypi.org/project/defusedxml/ | Python Software Foundation License |

Flask and Flask-SocketIO run the web interface. The base installation includes
both, and the `web` extra lists them too. Espressif supplies the NVS partition
generator. Thanks to Daniel Hillier for encrypted ZIP support and Christian
Heimes for safer XML parsing.

### Optional libraries and development tools

| Library | Author / Org | Link | License |
|---------|-------------|------|---------|
| Bleak (Bluetooth LE) | Henrik Blidh and contributors | https://pypi.org/project/bleak/ | MIT |
| PyUSB (USB) | Wander Lairson Costa and PyUSB contributors | https://github.com/pyusb/pyusb | BSD-3-Clause |
| pywebview (desktop window) | Roman Sirokov | https://pypi.org/project/pywebview/ | BSD-3-Clause |
| PyQtWebEngine (Qt browser bindings) | Riverbank Computing | https://pypi.org/project/PyQtWebEngine/ | GPL-3.0 |
| QtPy (Qt compatibility) | Colin Duquesnoy and the Spyder Development Team | https://pypi.org/project/QtPy/ | MIT |
| pythonnet (Windows .NET integration) | Python.NET contributors | https://pypi.org/project/pythonnet/ | MIT |
| PyInstaller (packaging) | Hartmut Goebel, Giovanni Bajo, David Vierra, David Cortesi, Martin Zibricky and contributors | https://pypi.org/project/pyinstaller/ | GPL-2.0-or-later with the PyInstaller exception |
| pytest (`dev` extra) | Holger Krekel & the pytest-dev team | https://github.com/pytest-dev/pytest | MIT |
| Ruff (`dev` extra) | Astral | https://github.com/astral-sh/ruff | MIT |
| setuptools (build) | Python Packaging Authority (PyPA) | https://github.com/pypa/setuptools | MIT |

---

## Browser assets and data

- The [Socket.IO team](https://www.npmjs.com/package/socket.io-client/v/4.7.4) supplies the MIT-licensed browser client. The [bundled copy](src/ui/web/static/vendor/README.md) lets the workspace load it offline.
- Thanks to Nordic Semiconductor for the [Bluetooth company table](src/config/ble_company_ids.SOURCE.md) (BSD-3-Clause). The identifiers come from the Bluetooth SIG.
- The [address prefix table](src/config/oui_table.SOURCE.md) uses IEEE Registration Authority assignments from Wireshark's `manuf` file. The source note records the attribution. I couldn't confirm a separate license for the assignments.
- The [wordlist notice](src/config/wordlists/README.md) credits Daniel Miessler and the SecLists contributors. The included subset retains the MIT license.

### Socket.IO browser client licenses

The [client license](src/ui/web/static/vendor/socket.io-LICENSE.txt) and
[dependency notices](src/ui/web/static/vendor/socket.io-NOTICES.txt) ship beside the browser client.

```text
Socket.IO client 4.7.4

Bundled npm packages

engine.io-client 6.5.2

(The MIT License)

Copyright (c) 2014-2015 Automattic <dev@cloudup.com>

Permission is hereby granted, free of charge, to any person obtaining
a copy of this software and associated documentation files (the
'Software'), to deal in the Software without restriction, including
without limitation the rights to use, copy, modify, merge, publish,
distribute, sublicense, and/or sell copies of the Software, and to
permit persons to whom the Software is furnished to do so, subject to
the following conditions:

The above copyright notice and this permission notice shall be
included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED 'AS IS', WITHOUT WARRANTY OF ANY KIND,
EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT.
IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY
CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT,
TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.


engine.io-parser 5.2.1

(The MIT License)

Copyright (c) 2016 Guillermo Rauch (@rauchg)

Permission is hereby granted, free of charge, to any person obtaining
a copy of this software and associated documentation files (the
'Software'), to deal in the Software without restriction, including
without limitation the rights to use, copy, modify, merge, publish,
distribute, sublicense, and/or sell copies of the Software, and to
permit persons to whom the Software is furnished to do so, subject to
the following conditions:

The above copyright notice and this permission notice shall be
included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED 'AS IS', WITHOUT WARRANTY OF ANY KIND,
EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT.
IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY
CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT,
TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

socket.io-parser 4.2.4

(The MIT License)

Copyright (c) 2014 Guillermo Rauch <guillermo@learnboost.com>

Permission is hereby granted, free of charge, to any person obtaining a copy of
this software and associated documentation files (the 'Software'), to deal in
the Software without restriction, including without limitation the rights to
use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of
the Software, and to permit persons to whom the Software is furnished to do so,
subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED 'AS IS', WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS
FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR
COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER
IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN
CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.


@socket.io/component-emitter 3.1.0

(The MIT License)

Copyright (c) 2014 Component contributors <dev@component.io>

Permission is hereby granted, free of charge, to any person
obtaining a copy of this software and associated documentation
files (the "Software"), to deal in the Software without
restriction, including without limitation the rights to use,
copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the
Software is furnished to do so, subject to the following
conditions:

The above copyright notice and this permission notice shall be
included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES
OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT
HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING
FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR
OTHER DEALINGS IN THE SOFTWARE.


@babel/helpers 7.22.5 (inserted during the client build)

MIT License

Copyright (c) 2014-present Sebastian McKenzie and other contributors

Permission is hereby granted, free of charge, to any person obtaining
a copy of this software and associated documentation files (the
"Software"), to deal in the Software without restriction, including
without limitation the rights to use, copy, modify, merge, publish,
distribute, sublicense, and/or sell copies of the Software, and to
permit persons to whom the Software is furnished to do so, subject to
the following conditions:

The above copyright notice and this permission notice shall be
included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE
LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION
OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION
WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

Embedded helpers

The client and its dependencies include adapted code in their contrib
directories. The bundle does not record separate versions for these helpers.
The versions below identify the reference packages.

has-cors 1.1.0 (Nathan Rajlich, CORS detection based on Modernizr)

The npm package gives only this license declaration in Readme.md.

## License

  MIT

backo2 1.0.2 (based on segmentio/backo)
License from https://github.com/mokesmokes/backo/blob/master/LICENSE

Copyright (c) 2014 Mark Mokryn <mokesmokes@gmail.com>
Copyright (c) 2014 TJ Holowaychuk <tj@vision-media.ca>

Permission is hereby granted, free of charge, to any person obtaining a copy of
this software and associated documentation files (the 'Software'), to deal in
the Software without restriction, including without limitation the rights to
use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies
of the Software, and to permit persons to whom the Software is furnished to do
so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED 'AS IS', WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

base64-arraybuffer 1.0.2

Copyright (c) 2012 Niklas von Hertzen

Permission is hereby granted, free of charge, to any person
obtaining a copy of this software and associated documentation
files (the "Software"), to deal in the Software without
restriction, including without limitation the rights to use,
copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the
Software is furnished to do so, subject to the following
conditions:

The above copyright notice and this permission notice shall be
included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES
OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT
HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING
FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR
OTHER DEALINGS IN THE SOFTWARE.


yeast 0.1.2

The MIT License (MIT)

Copyright (c) 2015 Unshift.io, Arnout Kazemier,  the Contributors.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.



parseqs 0.0.6

The MIT License (MIT)

Copyright (c) 2015 Gal Koren

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.


parseuri 0.0.6
@author Steven Levithan <stevenlevithan.com> (MIT license)

The MIT License (MIT)

Copyright (c) 2014 Gal Koren

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.
```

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
letterboxing. Zoom options include Fit, nearest-neighbor scaling at
1×, 2× and 3×, and 1:1. The Marauder, GhostESP and ESP32-DIV skins each
use their own colors. Each skin is a reconstruction. None is a screen capture.
Each final menu item in the reconstructed Bruce skin maps
to a real serial command. Items that need arguments are marked to prevent an
incomplete command.

His Cardputer request also changed how the app sizes each view. Aspect ratio,
zoom and hit testing follow the board's resolution, such as 240×135 landscape
for Cardputer and 135×240 for M5StickC. Cardputer Remote combines the
skin with a raw CLI console. Both inputs go through the same firmware
match, safety confirmation and write checks.

The menus started in the Qt pop-out. The plain Tkinter build now uses the same
menu model and offers the same Device View controls as Qt and the web app. Menu selections use the same guarded serial writes and safety checks.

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
