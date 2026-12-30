# Use Cyber Controller

Use only hardware, networks and data you own or have explicit permission to test. The app can erase drives and send commands to radio equipment. An on-screen warning or confirmation does not grant permission to transmit.

## Find a tool

The desktop and browser share a workspace. Press Ctrl+K to find a page or command. Ctrl+M switches between Simple and Pro. In Settings you can choose startup tools, restore the full layout and adjust text size, colors and touch controls.

To work beside the main window, pop out a view. Select Redock to bring it back.

For a browser on the same computer, run `cyber-controller --ui web`. For an interactive serial console, run `cyber-controller --ui terminal` and type `/help`. A phone has fewer controls. See [mobile access](MOBILE-REMOTE.md).

## Check a board

In Device → Dashboard, check the port and connection before you identify the firmware. The app groups boards by firmware. It can connect on arrival if you enable that preference. Check the chip and flash capacity separately. Neither identifies the display. A CYD panel probe writes to the board. Back it up first.

If identification is uncertain, review the replies before confirming a firmware choice. A name printed during a scan can come from someone else's device. Check the work the app lists for the port before disconnecting. The Orbic card has RayHunter status and report downloads. A Flipper can have the desktop qFlipper app installed without the command-line tool needed for a job.

### Stop work

Press STOP ALL to request a stop without waiting for confirmation. Read each board's result. A write to a port cannot tell you whether transmission stopped. Disconnected, unidentified, relayed or locked boards may receive nothing. If another action holds the port, the stop has not gone and the board may still be transmitting. When the port is free, the app checks whether it can send the stop. No stop is sent if you withdraw the request or the board disconnects first. Check the equipment and disconnect power if necessary. Removing a warning does not stop a board.

STOP ALL also tells the receivers, listeners and scans that are running to stop, and any drive, audio, aircraft or packet recording. It does not end a macro recording. It refuses a sensor decoder, spectrum sweep, receiver check, clock measurement, listening session, audio recording, Bluetooth listener or deep scan that was still on its way when you pressed it. On Windows a deep scan refused this way may already have checked its adapter once. If the page shows the adapter as not released, refresh the adapters. A start of another kind that you sent just before pressing it can still begin afterwards. Examples are a macro recording and a change of GPS source. This is not a complete list. An audio recording, an aircraft recording or a retry of a Wi-Fi adapter can also begin while STOP ALL is still ending the work it belongs to. The app asks these to stop too. A Wi-Fi adapter may remain busy after the drive ends. It also cancels a Device → Mesh message that has not yet been written to the board; one already written is not called back. For any other start, check the page you started it from. If it is running, stop it there or press STOP ALL again.

## Back up or restore flash

Use Device → Firmware at the computer running the app with network access to the workspace turned off.

1. Select Target Port. In Board backups, enter an optional label and press Make backup. If the app estimated the capacity, the copy may be incomplete.
2. Check the saved SHA-256 before restoring. A match checks file integrity. It cannot prove the backup covers the whole chip or belongs on the selected board.
3. To restore, check the port and backup again. Confirm only if you intend to overwrite the board. Keep it connected through the final result.

From a terminal, `cyber-controller --list-backups` lists the default folder. Pass a folder after the flag to check another location. Use `cyber-controller --verify-backup <path>` to compare a backup with its `.meta` file.

## Flash firmware

1. Open Device → Firmware. Select a free Target Port for serial firmware. A tool that finds its own device leaves the selected port alone.
2. Check Capabilities and Tools. An installed tool does not prove a board works. Flashes with cc2538-bsl, HackRF, nRF DFU and dfu-util remain unproven on real hardware.
3. Compare the builds and select the exact board, including its display. If several builds match a detected chip, the app asks you to choose. A missing image or incompatible chip stops the job.
4. For ESP boards, review Profile setting, App only or Full boot chain. A full flash can erase settings and user data. Marauder on C5 and C6 takes each board's own pinned boot files for a full flash. If offered, request a backup before flashing. For a connected Marauder board, press Read running version first. An older or unknown version is offered Update to the listed release, which writes the app alone and keeps the bootloader, the partition table, NVS, the SPIFFS settings and the SD card, with Flash in full beside it. A board on the listed release is up to date.
5. Press Flash and read Flash output. Setup preparation for Dead Man's Switch makes a host bundle only. It does not flash the board or add protection to an ordinary flash.
6. Leave the board connected. Request safe stop can take time. Interrupting a write can leave a board unable to boot. Check the final result before retrying the same build. If the tool cannot confirm whether it wrote, inspect the board first. Even Flashed and verified does not confirm a successful boot.

For several boards in the workspace, open Devices > Firmware > Jobs. Choose a board and firmware, then press Look up builds. Choose a build and press Flash build. Note the job ID in the start notice before you choose the next board and press Flash build again. The firmware and build stay chosen. Each board has its own review. Boards on different ports are written at the same time, and each has its own job in the job list. Nothing makes one board wait for another, so start the next one only when you mean both to be written at once. To request a safe stop for the first board, select its port under Job port, enter its ID in Job ID and press Request safe stop.

To review several boards together, open Existing pages, then Device → Firmware. In the Firmware queue, press Add selected port and firmware for each job. Review the queue and press Flash queue.

### Use a local file or a kept download

At this computer, inspect a local image before saving it. Your firmware files holds local files separately from Kept downloads. Review the file type, reported chip and destination before writing. An unknown binary has no reliable chip identification.

For offline esptool work, check Kept downloads for the exact build and all required boot files before disconnecting. The app checks saved files again. Removing a copy may require a new download. The old Firmware Vault folder setting does not move these files. Older files in that folder stay there.

Firmware updates checks GitHub for the firmware you have kept when you press Check for updates. The command-line equivalent is `cyber-controller --check-firmware-updates`. A pinned profile stays on its configured build.

### Write removable media

Use the computer running the app for these jobs. Check the drive name and capacity carefully. A removable drive can be an external SSD.

- In Firmware, use Find UF2 drives to identify the bootloader drive by its folder. Check the firmware's availability before expecting a write. A completed copy does not prove the board accepted it.
- For an SD image, choose the profile and release. Review the drive before confirming. The write overwrites the whole drive and runs through readback once started. Matching bytes do not prove the image boots. A profile with only an install script has no image to write.
- In Device → Software OS, choose the latest available release, a pinned release or a local image. Choose the target and press Prepare image. Preparation leaves the drive untouched. Review the verification status and confirm separately to erase every volume on the target.

A checksum alone does not authenticate a publisher. Check the image against the official source before writing. The catalog supplies definitions and links. Downloads require a connection. For offline work bring the matching image and any required verification files.

### Write an OS from a terminal

Run `cyber-controller --list-os` for catalog IDs. Use `cyber-controller --flash-os <id>` for a removable USB drive. Check the selected drive before confirming the destructive write.

- `--offline` selects the pinned version. Without `--os-image <path>` the app still needs a download. Use `--os-sig <path>` for a supported detached signature.
- `--flash-tails` accepts `--tails-image`, `--tails-sha256` and `--tails-sig` with their respective values.
- `--target` skips drive selection. `--yes` skips the destructive-write question. Either can put the wrong drive at risk.

## Review observations

Hunt → Wi-Fi shows channel counts and grades. In Targets, filter reports and check the source and age before drawing conclusions. In Node Graph, arrange devices and targets. Tail Detect lets you adjust persistence and ignore personal devices for that tab. Sense distinguishes rejected or stale readings from a clear room.

In Hunt → BLE, recent reports, session history and the signal plot are separate. The latest 200 reports stay in the recent list. Removing a report leaves shared targets and history intact. Pausing or clearing the plot changes only the graph.

Choose Off, Memory or Persistent disk for history and restart. Memory refuses new reports after 4,096 until cleared or restarted. Persistent history requires consent to plaintext storage. It holds up to four 16 MiB segments. A full history refuses new reports until you make room. Review older segments before removing any by name.

Use Incidents to import an AntiHunter `incidents.jsonl` file and filter redacted rows. The app does not fetch incidents from a live AntiHunter device. Offline Data summarizes saved Drone Remote ID, Sub-GHz and BLE samples and supports [transcript replay](TRANSCRIPT-REPLAY.md). PCAP bytes and SigMF samples stay in the browser. The app can preview up to 16 single-channel samples with a matching descriptor. Metadata, text samples and transcripts go to the server. A replay timeline proves nothing about a real radio.

## Read a mesh

Device → Mesh shows the connected Meshtastic node, reported peers and active channels. An arrow points toward the node that heard a peer directly. It says nothing about a return path. Use Read messages to refresh the inbox. A message can go to a channel or a listed peer. Sending to the node does not confirm delivery. Removing a message affects the local list only. Closing the app loses that list.

Provisioned Nodes is separate. Unlocking the vault cannot make the bundled wireless sensor sketches communicate with the app. They use incompatible keys.

## Record a survey

In Drive → Sources, review the available boards, host radios and position source. A Wi-Fi beacon survey logs metadata and location. It does not require deauthentication or traffic capture. Check each source separately. Active scans can transmit. Use only authorized sources and respect the privacy of people whose locations may appear in a log.

1. In Session, check readiness and GPS status. Start the survey and check which sources are reporting. Stop before disconnecting equipment.
2. Open Files to check saved parts, preview a local survey and review rejected rows. You can save and reopen named GPS trails.
3. Use Report to compare sessions. In Files, choose Analyze WiGLE CSV to review a local log and its channel coverage. KML, GPX and GeoJSON exports can include names, addresses and locations. Review them before sharing.
4. At this computer, open Share to check accounts, preview selected files and services, and confirm an upload. Check file eligibility for WiGLE, WDG Wars and Wardrift. Check each service's reply and the upload history before retrying. A signed-in phone can still request retries or submit an existing WiGLE CSV through the older upload control. Uploaded data leaves this computer.

Files previews WiGLE and ESP32-DIV CSV files, Kismet NetXML and Kismet databases on this computer. Close Kismet before opening its database. The preview limits are 16 MiB for text, 256 MiB for a database and 5,000 unique points.

To import survey logs from a compatible handheld, open **Drive → Files**. Select **Choose files** or enter a local folder path and click **Preview folder**. Check the **Damaged rows** column and tick the files you want to keep. Click **Save selected as one session**. The app saves the session locally without uploading the logs.

To preview logs directly from the device, use **Handheld setup link**. The setup page uses plain HTTP, so use it only on a trusted local network.

For a WiGLE CSV in a terminal, use `cyber-controller --wardrive-summary <CSV>` for counts or `cyber-controller --wardrive-plan <CSV>` for coverage. The `--wardrive-kml`, `--wardrive-gpx` and `--wardrive-geojson` options each take a CSV path and print the converted data.

In **Scanner Nodes**, open **Boards** to check each scanner's health and connection. The hub connects to the computer by USB and talks to other boards by radio. Open **Hub** to review members and pending requests. In **Plan**, check each board's reply to see whether it applied the survey plan.

In Operate → Survey, review the preview before confirming. Saved boards can join later. Start and Stop require a cable. If Stop is unconfirmed, the board may still be scanning. Stop it by USB in Scanner nodes.

Map shows session tracks and position sources. Check the age and confidence of a fix before centering the map. Street tiles already saved on this computer still show. The app saves no new ones, because the map providers' terms do not allow keeping areas for offline use. A local GPS heatmap and community camera records have different sources. Review camera GeoJSON and keep attribution with saved copies.

## Check radio reports

Operate → Antenna calculates element lengths. The command-line calculator accepts a frequency with `cyber-controller --antenna <FREQ>`.

In Radio, check receiver support and which service holds a device. Compare spectrum snapshots with live sweeps or inspect decoder output and aircraft reports. Listen offers audio and recordings for supported receivers. LoRa has separate listening and public chat controls. Respect local law and obtain permission before receiving, recording or transmitting. Treat public chat as public.

Alerts shows the feed and supporting evidence. You can export evidence, choose notification sounds or use Quiet 10 min. Finder plots recent signal strength and offers optional audio. A strong signal does not identify a person. For sensing results and recordings from your own server, see the [RuView guide](ruview-workspace-operator.md).

## Review authorized scans

Recon shows saved scans and surveys, compares results and links sightings in Inventory by hardware address. Addresses can be copied or shared. A missing result does not prove a host is down. Use only networks you own or have explicit permission to test. Intrusive and disruptive scans ask for confirmation. A board's Bluetooth scan can transmit requests. Board support has simulated coverage only.

Nmap is a separate installation. Custom commands and original XML downloads require this computer. Original XML can contain passwords. See the [Recon guide](RECON.md) at `docs/RECON.md` in the repository.

## Review commands and saved work

Operate → Macros lets you record, import and edit steps. Preview conditions with simulated devices, check placeholders and review playback speed. A preview sends nothing. For a saved mission schedule, `cyber-controller --mission <FILE>` also previews steps without device I/O. Recorded commands can contain secrets. Broadcast reports each board's result. Enabled Cross-Comm rules may act on incoming reports. Check the rules and their history before leaving devices connected.

Terminal keeps the displayed text separate from serial history used in reports. Clearing the display does not clear that history. In Settings, preview diagnostics before copying or saving them. Inspect the result for sensitive data.

Crack contains saved captures and offline password recovery tools. Use only data you have explicit authority to test. Recovered keys are visible only on this computer. Removing a capture also removes its saved alternatives.

### BlueJammer-V2 warning

Operating an RF jammer is illegal on air (47 U.S.C. §333). Restrict study to an authorized, RF-shielded enclosure. Cyber Controller supplies no jammer control frames. BlueJammer-V2 controls are not in the workspace yet. Do not depend on a software stop. Disconnect power if needed.

## Check the activity log

Settings → Activity Log shows the latest 200 records and can check the hash chain. Check any notices about unread files, missing records or storage limits. The log is plaintext. Older records and unrecognized commands may include passwords. Review the redacted export before sharing it. Clearing requires this computer and fresh proof if a gate is set. Check the result for any files left behind. See [the security policy](../SECURITY.md).

## Answer a board unlock request

Device holds writes while a board may be waiting for its Dead Man's Switch password. A wrong answer can erase the board, even on the first attempt. If a write was uncertain, check the board before trying again. Dismissing the question cannot unlock the board. The app cannot tell what the board would erase. Owners can review setup with `cyber-controller --prepare-flash`. The separate `--deadman-setup` command prepares a host configuration. It does not install it.

## Protect the app at startup

On this computer, open Settings → Access Gate in Pro view. The gate checks a password, a physical key or both before the app starts working with devices. Closing the unlock dialog cannot bypass the gate. The web login is separate.

1. Check the current policy with `cyber-controller --gate-status`. Changing an existing gate requires proof that opens it.
2. Set a password with `--set-admin-password` or create a physical key with `--create-physical-key --key-drive <dev>`. Use a drive you remove and keep with you. The key goes in its top folder.
3. Make a recovery code with `--new-recovery-code`. Write it down, keep it away from the computer and confirm it. Anyone with the code and a copy of the vault can read the protected data.
4. Use `--gate-policy` with `password`, `key`, `either` or `both`. Check the status again. It shows whether an older vault still accepts either factor alone.

Windows can report an external SSD or large stick as fixed. The list marks these drives as “reports as built in”. The app excludes the Windows and app-data volumes. A key left in the machine proves nothing about who started it.

To encrypt saved macros, enable Encrypt saved macros under Secure Container after unlocking the gate. This setting leaves logs, captures and shared exports unencrypted.

### Check recovery before requiring both factors

Without a recovery code, losing either required factor permanently loses access to a vault that needs both. The app requires a code that has opened this vault before converting it. Confirm the code when you make it or use it to unlock once. To complete conversion, unlock with both factors or apply `--gate-policy both` again. The console asks about recovery until conversion finishes.

Earlier copies can still open with one factor. If you change to a single factor, the other can still open the vault until you confirm recovery or accept the loss of that fallback. Check the actual vault status before relying on the new policy.

Under `both`, changing the password needs the key and replacing the key needs the current password. If you lose both, use the recovery code and `--set-admin-password` to establish a password alone. The Settings option is Set it as the only thing asked.

- If the settings file is damaged, `--recover-gate` rebuilds it from proof that opens the vault. A vault that requires both factors needs both together or the recovery code.
- `--remove-recovery-code` removes the code. Read any warning that a code removed from the gate may still open the vault file.
- `--clear-gate` retains the vault and starts the app without asking. Only account file permissions protect that data. Setting a gate again cannot protect copies taken in the meantime.

### Understand the duress wipe

The wipe is off by default. Before enabling it, keep a protected backup of the data folder elsewhere. In Settings → Access Gate, review what stays and what goes. The threshold is at least three consecutive wrong secrets. You must enter it twice.

A wrong password, a validly formatted but incorrect recovery code or another gate's key can count. A missing stick alone cannot trigger the wipe. The wipe destroys the vault, gate settings and secure container. It leaves other records, including logs. A complete wipe loses the protected keys permanently.

The app refuses normal startup afterward. If an interrupted wipe left a readable vault, check recovery before resetting. `--reset-after-wipe` destroys remaining protected data and starts fresh without a gate or vault. The packaged app offers the same choice in a dialog.

## Install an app update

Use Settings → Updates → Check now. In a Windows single-file build, use the app's own window to choose Download and check update. This step leaves the running program in place. Press Restart when safe to install the checked release once work finishes. Verify the version after restart.

One previous program stays beside the new one. To restore a recognized copy, select Go back to the kept version and confirm Go back when safe. Older versions may not open data saved by newer ones. The app never changes versions on its own. For an installer build use the new installer. Other platforms use the release page. Update source copies from source.
