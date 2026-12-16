# Open questions and hardware coverage

The [catalog](../site-data.json) lists 53 firmware profiles, 15 protocol parsers and 5 core flash backends. Those counts don't tell you which boards passed a hardware test. See [development status](DEVELOPMENT-STATUS.md) for what's in the source today. There's no release date for the work below.

## Which writes still need hardware evidence?

The app distinguishes a missing program from a flash that has no hardware evidence. In particular, cc2538-bsl, HackRF, nRF DFU and dfu-util remain unproven on real hardware. UF2 drive detection and a successful copy do not establish that the device accepted the file. Each result needs the exact board, build and operation before it can support a compatibility claim.

Earlier work on classic ESP32 boards cannot qualify an S3 or C5 display variant. A Marauder C5 or C6 full flash, with each board's pinned boot files, still needs a run on real hardware. The [hardware matrix](HARDWARE-FIRMWARE-MATRIX.md) records the earlier work.

## Which proposed features are absent?

- The app cannot set a matching key on a node running the bundled wireless sensor firmware. Until the keys match, the node and the app cannot exchange messages. USB scanner boards and Meshtastic nodes use separate protocols.
- The current workspace has no general plugin manager or graphical mission planner. The command-line mission preview reads a schedule without sending commands.
- A HackRF firmware profile does not provide a general transmit bridge. There is no dedicated BlueJammer control panel in this workspace. Operating a jammer on air is illegal. Limit study to authorized, RF-shielded facilities.
- A phone connects through the browser. This distribution includes no native companion or standalone appliance image.
- The Windows single-file build has a manual update and return path. Other builds lack that in-place replacement. An installer upgrade still needs a new installer.
