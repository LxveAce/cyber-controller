# Development status

This source identifies itself as `2.1.0-beta.1`. The [2.1.0-beta.1 entry of the changelog](../CHANGELOG.md) describes this tree, and the [v2.1.0-beta.1 prerelease](https://github.com/LxveAce/cyber-controller/releases/tag/v2.1.0-beta.1) is built from it. The published 2.0.1 package has its own release notes. A source change does not update an installed program.

## What you can check in the app

| Area | Current behavior | Limit |
|---|---|---|
| Updates | Settings checks for releases. In the Windows single-file app's own window, you choose whether to download and check an offered stable release, then whether to restart and install it. | One previous program is kept beside the new one. Going back requires confirmation and an identified copy. Other builds do not replace themselves. |
| Firmware | Device shows requirements, compares builds and tracks each flash. Local files and kept downloads have separate lists. | The catalog contains 53 profiles. Some lack images. Offline reuse depends on the saved esptool build and its required files. |
| Storage | Board backups can be checked and restored. The computer running the app handles backups, SD and OS writes, UF2 drive selection and new upload jobs. | A readback or completed file copy cannot establish that a board booted. |
| Hunt | BLE history can stay in memory or persist to disk after consent and restart. | Disk history is plaintext. Full history refuses more reports. A nearby transmitter can supply misleading names. |
| Device → Mesh | The Meshtastic view shows status, channels, peers, topology and messages. | A reported link says who heard whom. Delivery is unconfirmed. The inbox lasts for this run only. |
| Drive and Map | Sessions leave files and reports. Map displays fixes, tracks and local survey data. | Check the time and confidence of each position. Offline tiles cover only saved areas. |
| Scanner Nodes | The Quartermaster view shows boards and hub membership and reports survey plan results. | The separate wireless sensor firmware under `firmware/node` cannot exchange messages with the app using its current keys. |
| Offline Data | Saved samples and simulated transcripts can be inspected without a board. | Replays cannot demonstrate physical behavior. |

## Evidence and limits

The [earlier bench records](HARDWARE-FIRMWARE-MATRIX.md) apply only to the operations and versions listed. Flashing with cc2538-bsl, HackRF, nRF DFU and dfu-util remains unproven on real hardware. Tool detection, file validation and simulated tests do not qualify a board or a packaged build.

See the [how-to guide](HOWTO.md) for current controls and the [remote access guide](MOBILE-REMOTE.md) for tasks unavailable from a phone.
