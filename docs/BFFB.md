# BFFB expansion boards for Flipper Zero

The Marauder profile distinguishes two boards. Marauder Dev Board Pro (BFFB) uses the classic ESP32. BFFB v2 (ESP32-C5-DevKitC-1) uses the dual-band ESP32-C5. Check the revision before choosing a build.

The v2 profile lists GPS, two CC1101 radios for the 400 MHz and 900 MHz ranges, and an Ebyte NRF24 module. See the [Marauder BFFB wiki](https://github.com/justcallmekoko/ESP32Marauder/wiki/bffb) for board details.

## Flashing the ESP32-C5 with Cyber Controller

Only the ESP32-C5 is flashed. The CC1101 and NRF24 modules are peripherals.

1. Connect the C5 board over USB.
2. In Device → Firmware, select ESP32 Marauder. Look for the ESP32-C5-DevKitC-1 (BFFB v2) build.
3. For a board that already runs Marauder, flash the build as the **app alone**. CC reads the board's own partition table, writes the build into the app partition that table names, and empties the data that says which slot to start, so the board starts the new version. The bootloader, the table and the rest of the flash stay as they are. If the board has no partition table, or its app partition is too small for the build, CC writes nothing and offers a full flash.
4. For a blank board, or one running other firmware, flash it **in full**. CC writes the board's own bootloader at 0x2000, partition table at 0x8000 and OTA data at 0xe000, then the build at 0x10000, in one write. Those three files come from upstream's installer archive of release v1.21.1 (`marauder-installer-assets.zip`), which upstream built with Arduino-ESP32 3.3.4. CC holds each against the SHA-256 its profile pins and writes nothing if one differs. A full flash puts a new partition table on the board, so settings kept in flash may not survive it. The SD card is not touched.

CC downloads the build from the Marauder release and never vendors the binary. A build whose own header names another chip than the board's is refused before anything is written.

## Which controls belong to the Flipper?

Cyber Controller communicates with Marauder over USB serial. Available Wi-Fi, BLE and GPS reports depend on the build. The standard serial interface does not give the workspace direct control of the CC1101 or NRF24 modules.

The WiFi Marauder app by 0xchocolate runs on the Flipper. Its menus and GPIO connection are separate from the Cyber Controller workspace. See the [upstream Flipper Zero guide](https://github.com/justcallmekoko/ESP32Marauder/wiki/Flipper-Zero) for compatibility. Momentum, Unleashed and RogueMaster are separate Flipper firmware projects.

## Antenna safety

The 400 MHz and 900 MHz CC1101 radios and the NRF24 can transmit. Transmission is regulated. Restrict use to an authorized lab, follow the hardware maker's antenna guidance and check the law before powering radio equipment. Cyber Controller does not generate the RF signal. A board can transmit in response to a command.
