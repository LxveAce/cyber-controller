# Development status

The default branch, [`dev`](https://github.com/LxveAce/cyber-controller/tree/dev), holds 2.1.0-beta.3, the prerelease after [v2.1.0-beta.1](https://github.com/LxveAce/cyber-controller/releases/tag/v2.1.0-beta.1). [v2.0.1](https://github.com/LxveAce/cyber-controller/releases/tag/v2.0.1) is the latest final release. For the code behind each download, use the [beta tag](https://github.com/LxveAce/cyber-controller/tree/v2.1.0-beta.1) or the [final tag](https://github.com/LxveAce/cyber-controller/tree/v2.0.1).

## New in 2.1.0-beta.3

| Area | What changed since 2.1.0-beta.1 |
| --- | --- |
| Recon | A new network inventory scanner records results in Recon history. Offline reports compare a planned inventory with saved scan results. |
| Packet captures | Readers and writers handle PCAP and PCAPNG files. Packet records keep exact timestamps. Display filters can match fields by value or range. |
| Saved logs | Readers summarize UNO Q surveys in CSV or JSON, count missing GPS fixes in StackChan surveys and distinguish optical from radio events in XIAO logs. |
| Workspace | A beta, and running the source, open the new workspace after sign-in. The existing pages stay at `/reform?workspace=legacy`, and Settings / Appearance can make them the default again. Set `CC_WORKSPACE=0` to keep the existing pages or `CC_WORKSPACE=1` to open the workspace in any build. The workspace has a command bar with history and tables with sorting, column controls and pages of results. New preview pages in Scan, Capture, Analyze, Followers and Operate run on offline, synthetic or sample data. Their target actions are simulated reviews, and they send nothing to a device yet. |

Some of this code has no controls in the app yet. The [changelog](../CHANGELOG.md#210-beta2-2026-12-16) lists these changes under 2.1.0-beta.3.

## What you can check in the beta

None of the new features in this beta has been verified on hardware.

| Area | Current behavior | Limit |
|---|---|---|
| Updates | Settings checks for releases. In the Windows single-file app's own window, you choose whether to download and check an offered stable release, then whether to restart and install it. | One previous program is kept beside the new one. Going back requires confirmation and an identified copy. Other builds do not replace themselves. |
| Firmware | Device shows requirements, compares builds and tracks each flash. Local files and kept downloads have separate lists. | The catalog contains 53 profiles. Some lack images. Offline reuse depends on the saved esptool build and its required files. |
| Storage | Board backups can be checked and restored. The computer running the app handles backups, SD and OS writes, UF2 drive selection and new upload jobs. | A readback or completed file copy cannot establish that a board booted. |
| Hunt | BLE history can stay in memory or persist to disk after consent and restart. | Disk history is plaintext. Full history refuses more reports. A nearby transmitter can supply misleading names. |
| Device → Mesh | The Meshtastic view shows status, channels, peers, topology and messages. | A reported link says who heard whom. Delivery is unconfirmed. The inbox lasts for this run only. |
| Drive and Map | Sessions leave files and reports. Map displays fixes, tracks and local survey data. | Check the time and confidence of each position. Offline tiles cover only saved areas. |
| Scanner Nodes | Check which boards belong to the USB-connected hub and how each board responded to a survey plan. | Flashing the scanner firmware clears the node's settings. |
| Device → Mesh → Provisioned Nodes | The app explains why the [wireless sensors](../firmware/README.md) cannot exchange messages. | The app cannot put a key into a node. The sensor firmware and the app use different keys. |
| Offline Data | You can review saved samples and simulated transcripts without a board. | Replays cannot demonstrate physical behavior. |

## Evidence and limits

Check the operation and version in the [earlier bench records](HARDWARE-FIRMWARE-MATRIX.md). Each result applies only to that combination. Flashing with cc2538-bsl, HackRF, nRF DFU and dfu-util remains unproven on real hardware. Tool detection, file validation and simulated tests do not qualify a board or a packaged build.

See the [how-to guide](HOWTO.md) for current controls and the [remote access guide](MOBILE-REMOTE.md) for tasks unavailable from a phone.
