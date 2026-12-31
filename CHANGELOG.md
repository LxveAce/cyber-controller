# Changelog

This log covers notable changes to Cyber Controller. Releases follow [Semantic Versioning](https://semver.org/).

## Unreleased

- Analyze > Followers lists recent sightings with persistence scores; while visible, it requests another read five seconds after each successful read. Set the minimum persistence, and hide your own devices in this tab without changing what other tabs or Tail Detect show. A repeated sighting does not prove that someone is following you.
- Operate > Rules lists every rule with its masked line, how it reads on its board, wait and last act; you can add, enable under its label, disable, turn all off or remove. A rule added on the older page under a name in use now replaces the old one.
- Workspace command result tables let you resize columns, copy picked rows and download loaded matches as CSV.
- Viewers now see web sign-in status, a matching password can be replaced and stale reconnect warnings are cleared. Settings rejects unusable login names without counting an attempt, and RuView rejects non-ASCII tokens without replacing saved settings.
- Devices and Dashboard now ask before opening a serial port, even with warnings turned off.
- When WDG Wars returns a job number, the app keeps it if polling is interrupted and warns before another upload of the same file. The job and later answer count as one attempt. The offline Library preview identifies unconfirmed uploads and labels their job numbers correctly.
- Importing log files, recovering aircraft files and saving radio pairs now check each saved original and the number of saved rows before the recording appears in Library.
- A delayed discard can no longer delete a drive resumed after STOP ALL.
- Fixed incorrect Remote ID alerts and numeric overflow; valid positions are kept and IDs that are not text are ignored. Both SD card views mark the Pwnagotchi image lab-only; it can still be chosen. History recognizes Linux Bluetooth and serial device names.
- nRF DFU checks verify the manifest and its referenced files for missing files and damaged ZIP data before confirming package structure.
- Firmware checks now reject UF2 files that contain only RP2350-E10 workaround blocks.
- Fixed a false truncation error when checking whole ESP images with a large bootloader and a partition table above `0x8000`.
- Added license notices for the code bundled with the offline Socket.IO browser client.
- Operate > Survey previews, starts and stops scanner-board surveys and names boards whose stop is unconfirmed. Starting another survey after Stop no longer skips boards that accepted the previous plan.
- Drive and Evidence now skip scanner boards that cannot scan any selected band or Bluetooth LE. Evidence names a skipped board, and does not start when no other input can run.
- Stopping a scanner run now reaches a board that kept scanning after it refused a later plan or start, and asks again any board that did not confirm the last stop. The older Scanners preview shows the plan the next run sends.
- HaleHound Wi-Fi and BLE reports use uppercase MAC addresses and omit signal strengths outside -128 to 127 and Wi-Fi channels outside 1 to 233.
- The app takes no report from a HaleHound line over 65,536 characters, and no network or status from a BW16 line that long. The end of such a line can still appear as plain text, and the line can still make a BW16 scan doubtful.
- The offline folder checker reports structural errors in recognized UF2 and Intel HEX files up to 64 MiB, with the offset of the affected block, record or end of file.
- On Windows, STOP ALL now prevents a pending deep scan from claiming another adapter for a check.
- STOP ALL now also refuses a receiver, sweep, check, listening session, audio recording, host Bluetooth or deep scan start that was still on its way when you pressed it.
- Tail Detect counts sightings when they are received, treats an address written in either case as one device, keeps complete names and reports failed reads.
- The Bluetooth page shows which of your boards heard each device, with each board's own signal and age, and how many devices and reports the live lists dropped. You can remove one live scan report or clear them all.
- STOP ALL no longer waits for slow survey, radio or scanner starts. Failed deep scan listeners no longer prevent another start.
- Pi image downloads now reject incomplete files, check published hashes and keep checked images for reuse.
- Firmware lists now mark M5Gotchi, MinigotchiV3 and Pwnagotchi `lab-only`, because they send deauthentication frames without asking for a target. Nothing is blocked.
- Evidence now shows drone detector board reports alongside Dragon reports. Surveys include Drone by default. For drives, enable Drone in Notifications.
- A drive no longer loses its rows when one sighting, such as a network with an unreadable name, cannot be saved. That sighting is counted as missing.
- One aircraft or mesh node that cannot be written no longer stops a whole drive from being saved; it is left out, counted, and the drive says some rows are missing.
- When the app sends a GhostESP board `scanap`, `scanall`, `sweep`, `stopscan` or `reboot`, or tries to and fails, the old list numbers come off that board's networks and stations. Deauth AP comes back once the board lists the network again, and Deauth Client once it then lists the station again. A scan started on the board itself does not take the old numbers off.
- On Windows, Devices > LoRa can list a USB LoRa radio and listen on it, given PyUSB, the libusb 1.0 library and the WinUSB driver. Setup installs only PyUSB. When a library is missing, the page says which. A radio is shown by name only when Windows gives one that clearly belongs to it.
- Desktop Library can map a local WiGLE CSV or KML without saving a recording. Review WiGLE exports before saving a copy.
- Reset settings in Preferences keeps upload keys, scanner boards, receiver corrections, LoRa names and the RuView connection. Check what changes before confirming, including encryption for new macros.
- Operate, Macros in the workspace now lists your saved macros, opens one or a file in an editor, and saves, copies or deletes it after a review. Save as new keeps a macro only in the store its review named, or saves nothing and says so. An edit made while a save is under way is not dropped without asking.
- Record, check, play and stop macros in the workspace. Each step shows its class on the chosen board before anything is sent, and a macro that changes or endangers a board asks first. History keeps the last twenty runs until the app closes, with how each ended and which steps were not sent. The unavailable Start Macro shortcut is gone.

- Name a board backup in Firmware Jobs. Files, Restore and `--list-backups` show the label. The activity log records the SHA-256 of labeled backups on restore and deletion.

- Searching a running firmware job keeps your reading position as new lines arrive.

- Firmware files now points to Jobs for restore and erase. Duplicate menu entries for quiet mode and resetting receiver corrections are gone.

### Added

- In the workspace, open STOP ALL plan to see what the app would try on each board, which boards it would skip and where an earlier stop is still waiting or going out. Viewers can read and refresh the plan too. Opening it sends nothing to the boards. A stop may still reach a board after the wait ends.
- With remote access off, a local operator can see in Devices > OS images the space used by kept images, with sizes and dates for reusable copies and older files, and delete one copy at a time. Delete asks even with Safety warnings off. Prepared copies and drives stay as they are. On Windows the list skips folders reached through a junction.
- With an access gate set, a WiGLE, WDG Wars or Wardrift key you save goes into the app's encrypted vault and not into the settings file. Older keys move there at a start in which the vault is open. A key stays in the settings file, not encrypted, when that file cannot be written or holds a different key from the vault's. Tools > Settings > Upload keys says where each key lies and has a button that moves or removes what is left. It also says when a damaged settings file, set aside earlier, may still hold one. Uploads then need the app unlocked.
- Tools > Settings > Upload keys has a switch, Upload on its own. With it on, a drive you end with Stop and save on the older Drive page sends its finished files to every service with a key, without asking again. Ending a drive in the workspace, STOP ALL and a survey's save and stop keep them on this computer. An older settings file with the choice on no longer stops a drive or a survey from starting, and Stop works.
- Capture > Library > Device history looks for one address in your saved drives and shows when and where it was heard, newest first, at most 500 sightings at once. It is off until you switch it on. A search reads whole drives from the newest back and opens no further one once it has read 1,000,000 rows; a button goes on with older drives. It stores nothing new and sends nothing. The page says when an address is one a device makes up.
- In Settings > Access, set or change the password the app asks at its start, make a key file on a USB drive, or remove the gate. The page says what a start asks for, what opens the vault and, before each change, what could be lost. With a password and a key, either one is enough unless you choose otherwise. Removing the gate takes away the password, the key, the recovery code and the wipe together. A start then asks for nothing, and the app opens the vault by itself. To make a recovery code, choose what is asked or set the wipe, use the older Settings page.
- Sign out of a browser from the header of the workspace and of the older pages. It ends every tab of that sign-in. Work that is running goes on.
- In Analyze > Evidence, tick the inputs of a Recon survey: this computer's Wi-Fi, Bluetooth and deep scan, each board, each detector and the ready scanner nodes. The table shows how fast each one reports, which one was lost and when it came back. Stop after a set time, by hand or with STOP ALL. A Recon log keeps addresses and names only if you ask for it.
- Analyze > Evidence > Recon history lists the log of every survey, when it ended and why. Open one to read it from the newest entry back, and save up to 16 MiB of it as JSON lines or CSV. Addresses, names, makers, places and evidence are left out unless you tick them, and are not shown while the app is locked.
- In Devices > Inventory, unlock a board that waits at its password prompt. The review says how many tries are left, and one review sends one password. Boards without a proven firmware are listed beside it: identify one or name it by hand. These replace the identity view and the note button that Inventory had, and links to that view open at these boards.
- The device view asks before it sends a board's password and shows how many tries are left. In every page of the app, a password goes only to the gate as it was reviewed: after another try, a restart or a reconnect, nothing is sent until you review it again.
- A new name no longer always drops a STOP ALL that waits for the board's port. The reviews and the older naming controls say what it can send under each name.
- Naming a board no longer cuts short a STOP ALL of several lines. While its lines go out, the app refuses the name and says so.
- Review dialogs wrap their text, so a warning is readable to its end on a narrow window.
- In the workspace dock's Terminal, choose This computer to open a shell and send it reviewed lines, once the host shell is turned on (`CC_WEB_HOST_SHELL=1`, this computer only). Each shell belongs to its page and ends when the app detects that the page is gone.
- In Analyze > Evidence, use Finder to follow a device by its signal. Choose one Finder has heard in the last minute, or type its address. Finder hears from the moment Evidence is first opened. See the level, the peak and what each receiver reports. A Bluetooth beacon lying still stays live once Finder has a reading of it. Look back over the last 30 seconds as a graph and a table. Finder says near, a few metres or far for an iBeacon or Eddystone beacon that is being heard, once this computer's Bluetooth has received the power it states. Other devices get no range. If a device changes its address, choose it under Lookalikes, which lists devices with the same name and maker.

- Firmware Jobs shows masked tool output for the selected job. Find a line, pause scrolling or save the log with its verdict.

- In Devices > Receivers, review a completed clock measurement in Receiver diagnostics, even after leaving the page. Measuring leaves the correction unchanged. Choose Replace correction and confirm to save it.
- In Devices > Receivers, choose a local receiver program or restore automatic lookup. A missing saved program now blocks new starts instead of running another copy. Check aircraft readiness shows which programs answered and their versions.
- In Devices > LoRa, choose a USB radio, confirm the receiving frequencies and stop listening from the workspace.
- In Devices > Accessories, get qFlipper on Windows, update official firmware, and back up or restore Flipper Zero internal storage. Interrupted backups stay listed without a restore button. Erase and wipe each explain what will be lost. If an operation fails, check the latest qFlipper messages on the page.
- In Devices > Accessories, check an Orbic RC400L and its network, open the rayhunter dashboard, and see battery, storage and recordings. Read or download a redacted report for any listed recording. Install rayhunter after reviewing the address, the device that answers there, network conflicts and the restart. If the installer ends unclearly, the app asks you to check the device.
- In Library, unlock a handheld once and choose completed logs to preview. Save selected copies as a new recording, even after disconnecting.
- In Capture > Library, preview interrupted aircraft journals with matching exports. Recover just the missing files in a separate recording, up to 32 inputs and 64 MiB together.
- In Capture > Library, preview up to 100 logs together. Choose which originals to save as a new recording and see which rows could not be read.
- In Capture > Library, view a recording's GPS trail while it grows. Save the displayed points privately on this computer and reopen them with gaps preserved.
- In Operate > Messages, review and send a Meshtastic message through a connected board. See local write results and remove messages from the app's in-memory list.
- In Capture > Library, inspect a saved recording to map a log offline. Analyze WiGLE CSV files and save a local KML, GPX or GeoJSON copy.
- In Devices > Firmware > Files, choose or drop one file up to 64 MiB. Check its header and SHA-256 before saving a local copy. The selection expires after ten minutes.
- In Devices > Inventory, read Positioning to see which GPS receiver is in use and why a fix was lost. Review a receiver choice for this run or stop shared positioning.
- Choose the workspace theme and row density in Settings > Appearance. A theme saved in this browser applies to every workspace page and detached tab.
- Name a scanner board, set its light, choose Bluetooth and undo the last removal in Devices > Scanner nodes.
- Open and close USB ports in Devices > Scanner nodes. See each board's reports, rejected lines and why a link closed.
- In Settings > Preferences, review and change this computer's preferred port, serial speed and flash speed. In Updates, turn automatic release checks on or off.
- In Settings > Updates, check GitHub for releases, retry a failed check and see the last successful answer. The local build notice reports changes to the program file or, for source copies, the version file.
- In Settings > Updates, view release notes on GitHub and dismiss a failed update notice without removing the kept program.
- In the Windows single-file app, download and check a release in Settings > Updates, restart when work is safe to leave or go back to the kept version.
- In Settings > Preferences, choose Refresh ports under This computer to list serial ports and their descriptions without opening a connection.
- In Notifications, open an individual notice, compare drive totals and quiet detection banners for ten minutes across all windows. Recording faults and stop notices stay visible.
- Choose separate storage and position warning sounds for this tab from Drive or Notifications. New recording faults can sound on any workspace page, even during quiet time.
- Set local quiet hours for Drive alerts. Held alerts stay in the feed, and Drive announces each device the next time it is heard after quiet hours end.
- Evidence, under Analyze, reviews the latest or another saved Drive recording, recent Drive notices, or recent survey notices. It shows how many alert candidates were queued over a second or dropped, how many notices were suppressed and what a recording lost, and lists a saved recording's references. A redacted export saves a fixed set of fields from each row shown as a private JSON file. Names, addresses, locations, source IDs and report text are left out.
- The workspace's status line counts recordings, running jobs and transmissions as the app reads them. A `+` after a count means it may be higher, and "Unknown" means there is no reliable count.
- The dock's Tasks, Log and Alerts panes show running tasks, recent log headings (time, level and source) with launcher faults, and current alerts. A task that can be stopped has a Stop button. They used to say they were unavailable.
- A command still in flight when you leave its page is noted on the next page: its result was not seen, and you are asked to check before repeating it.
- Set `CC_DATA_DIR` to the full path of a new or empty folder before you start the app, and it keeps its data there, on another drive for example. Nothing already kept is moved, and a folder with a variable of its own, such as `CC_TOOLS_DIR`, still lies where that one says. The app marks the folder as its own with the file `cyber-controller-data.txt`. The app refuses a path blocked by a file or on a missing drive. It also refuses a nonempty folder without the mark. If such a folder does hold the app's data, put an empty file of that name in it. With the variable set, an account without a home folder can start the app too. On Linux and macOS, images for SD cards and USB drives are not kept in the folder when another account can write in it or replace a folder above it, as is usual on a stick every account can write on.
- In Operate > Broadcast, Stop checked devices sends a stop to the checked boards and shows a receipt for each one. It leaves other boards and the app's own work alone.
- Every workspace page and popped-out window warns when a radio may still be sending. If the connection or reading fails, the warning stays marked "Last known". Choose Details to see the evidence for each board.
- In Settings > Preferences, save, replace or forget a WiGLE, WDG Wars or Wardrift key. Upload keys shows which services have a key without displaying it.
- In Devices > Inventory, Equipment health shows board connections, driver evidence and the age of cached adapter and receiver checks without contacting any device.
- In Equipment health, inspect one board's HAT reports to follow battery, USB mode, supply and clock readings. Each reading expires a minute after it arrives.
- In Capture > Library, inspect saved recordings, see which could not be read and download a file or export after checking what it contains.
- Delete a saved file or recording from Library after checking what will go. If a file is busy, close the program using it and try again.
- Resume a saved drive from Library after checking its sources, board connections and automatic uploads.
- The workspace shows urgent recording faults before other alerts. Dismiss a notice in one tab and bring it back from Alerts, where you can also see this drive’s totals and the previous drive’s results.
- In Settings > Help, choose what to include in a bug report and read the redacted text before copying or saving it. You can exclude earlier serial lines on every port from future reports.
- In Devices > Firmware > Files, check a backup against its saved SHA-256, see which firmware is available offline and review a backup or firmware file before removing it.
- See kept downloads in Firmware > Files, remove a build or check for updates. You can see which firmware will be checked before the app asks GitHub.
- In Devices > Scanner nodes, identify or restart a board, stop a wired board immediately, manage radio hub pairing and check a local firmware folder.
- In Tools > Settings > Safety, review when commands ask first, how boards connect and whether new macros are encrypted.
- Identify a CYD display in Firmware > Jobs or follow the link from Files. Detection overwrites the board's firmware. Install working firmware again separately.
- In Capture > Listen, choose whether to keep the receiver running when you leave. Recording turns this on automatically. Return to finish the same take or stop the receiver, and see when the receiver is free even if the WAV is still saving.
- In Settings > Help, search the guides, terms, workspace credits and licence without an internet connection. Open About and licence to see the running version and the full licence text.
- In Reports > History, watch live events, filter past activity, check a log's chain, export a redacted copy and manage logs after a confirmation.
- In Reports > Incidents, open an incident log from this computer, filter it by line, and save the whole report, the matching rows or selected case references.
- In Scan > Sensing, see the room readings, rejected samples and RuView measurements together, manage profiles, calibration and recordings, and look over local history.
- In Reports > Diagnostics, the local preview shows each feed reader's mailbox use, dropped records, omitted lines and slowest completed call.
- From a source checkout, `python -m src.core.firmware.images <folder>` checks the ESP firmware files in a folder offline. It reports damaged images and does not take a missing hash for a wrong one.
- The app keeps one bounded live table of the access points, clients and Bluetooth devices its boards hear, and which boards heard each.
- The flash preview, which no page shows yet, plans a UF2 copy when no board on a port answers. A file that is one board's own names that board.

### Changed

- Capture > Library flags missing originals and changes in file size as soon as you open the list. The saved rows remain available. Preview also checks the contents.
- Reports > Sharing asks for a fresh review of an aircraft or mesh summary if you save the drive again before sending it.
- After five wrong answers at the access gate, the older pages start nothing and show nothing until the wait is over, and say how long that is. STOP ALL and every other stop, disconnect and close still work.
- A line typed to one board asks once before it restarts the board, resets its settings, starts a firmware update or joins it to a network. In Console and the dock's Terminal such a line is marked WRITES. A stop still goes at once.
- With safety warnings off, sends from the workspace no longer ask either: typed lines, broadcasts, a mesh message, the start of a drive. Connecting, flashing, erasing, sharing, files, settings and access still ask, and so do making a hub, admitting a board to it and setting a board's light. The activity log says when a command went without a question. Tools > Settings > Safety lists what stops asking.
- STOP ALL, a stop of checked boards, a typed stop and the workspace's stop buttons no longer wait while the settings file is being written. That holds for Stop and save in Capture > Drive too.
- The duress wipe also takes the WiGLE, WDG Wars and Wardrift keys out of the settings file and keeps the other settings. A settings file that cannot be read or rewritten is destroyed whole when it may hold a key.
- Recon starts and stops in the workspace, under Analyze > Evidence. The Recon tab of the older Alerts page keeps its device list and export.
- OpenStreetMap camera imports now ask you to zoom in if the area spans more than two degrees of latitude or longitude.
- Follow GPS on the camera map now shows the server's reason when an import is refused and keeps the cameras already shown. A failure without a reason shows its HTTP status when there is one, and a 401 asks you to sign in again. It also works beside longitude 180 and the poles.
- Finder no longer moves to another address by itself. A device with the same name and maker can be a different one. Choose it under Lookalikes in Analyze > Evidence.
- In Firmware Jobs, the review of a flash left to "Profile decides" names App only or Full when esptool writes the firmware. For firmware another tool writes, choosing App only or Full says the mode does not apply.
- App only is refused for an esptool profile that names its own local file, because the file is written from the start of the flash. Full is still offered.
- Choose Larger text or Smaller text in the desktop View menu. Preferences shows the same saved text size.
- Removed unavailable shortcuts from the workspace menus and command palette. Drive inputs now points to Drive when sources are unavailable.
- Macros are checked when they load. A macro whose reply check the app cannot run, such as one that looks ahead, repeats a group by number or is too large, is refused on load with the reason and an example of what to write instead. Valid macros still load.
- A macro step's reply check reads the last 1,024 characters of the reply and can no longer hold up the rest of the app, however its pattern is written. STOP ALL interrupts the search immediately. Even if the check finishes at the same time, the run ends as stopped. It used to report a reply mismatch.
- Tasks in the dock names each job, such as "Backup of COM5", and gives every Wi-Fi or Bluetooth survey its run number, so you can tell which one a Stop is for. A title opens the job's page where it has one. Password recovery and tool installs no longer read "Background work". Someone without operator access sees the kind of job but not its port or run.
- The safety lamp, the status line and the dock follow the app's readings every five seconds, even on a quiet page. If a status reply is lost, the app tries again five seconds later.
- A second command that needs review is refused while the first still waits for its result. The message names the waiting command.
- The Wi-Fi analyzer now identifies open networks the same way as the rest of the app.
- When you stop a drive, the recording counts missing board rows and warns if a row was still being saved.
- Drive alerts now use the Bluetooth maker number reported by a board. For example, maker 76 rules out a Flock alert for a device named Flock-ABCDEF. An incomplete name no longer triggers a watched-name match on its first 64 characters.
- Settings saves the choices you change and lets you confirm the values shown for damaged settings. Older files keep their switches. Other values that match a past default now follow the current default, including a flash speed of 921600, which becomes Auto.
- The older Flash page asks before it overwrites a board, following your Safety settings, and it, the Firmware tab and the flash queue name the write mode a profile chooses and flash in that mode.
- The README lists P4 for Bruce, and C3, P4 and S31 for M5Launcher. Flask is held below version 4. The build and its resource check now choose tool packs by one rule.
- On Linux and macOS, the app now locks a serial port while it uses it, and says so when another program holds the port. A mission sends only on the connections it opened and checked.
- The full MIT license notices for the bundled Socket.IO client and SecLists wordlists now come with the app.
- While the app stays open, the OS page reuses a downloaded image when its version and download address match. It checks the copy just as it would a new download. If a signature or checksum check fails during preparation, the next try downloads the image again. The app checks the image’s SHA-256 again before writing to the drive. Downloaded images stay on this computer, and the app has no way to list or delete them yet.

### Fixed

- Turning on sleep prevention now fails with a message after two seconds if its first check stalls, instead of waiting; STOP ALL is not held up, and you can try again.
- Incoming drone detector reports now keep their other fields when a position is unreadable.
- History now shows Linux serial port names that contain punctuation or escaped spaces.
- On the older page, the question before an SD card is written under Device > Firmware now repeats the selected profile's warning.
- You can stop listening to LoRa, end a listening session or stop a sensor decoder while the app reads upload keys at the start of the first drive.
- A delayed STOP ALL no longer ends a listening session, decoder or receiver check you asked for after the press. A second press reaches receiver work started between the two presses, even while the first stop is still under way.
- The STOP ALL result for an LxveNode now says that the app sent no stop through its terminal. A separate link can still carry a stop to the board behind it.
- With Safety warnings on, Play on the older Macros page asks before the first step if a saved macro updates firmware, resets settings, joins a network or restarts the board. It lists the affected steps without showing values you typed and checks them again when you confirm. To allow transmission, tick "authorized use" separately.
- On the older Macros page, a second Play on the same board now explains the wait and sends nothing more until the first request gets an answer. The page also says when the app refuses to play a macro because it is closing.
- If the sightings in a saved drive change while Analyze > Map checks coverage, the page asks you to reopen Map. Devices > Mesh no longer combines packets from one save with nodes from another.
- Downloading one WiGLE part keeps the readable sightings even if a row is damaged or its date cannot be written. A skipped date no longer pulls a sighting from the next part into the download.
- On the older Drive page, Download file now finds an imported WiGLE part in the saved originals. If you edited the file, choose the original itself to download your edited copy.
- Reports and comparisons on the older Drive page now explain why they cannot give totals when a sighting was withheld or belongs to another recording. Capture > Drive refuses a report with withheld sightings too.
- On Capture > Drive, picking another row while a drive report loads now keeps that row's positions when the report arrives. If you change the drive under Saved drives meanwhile, the late report no longer shows its totals there.
- With "Upload on its own" turned on, Stop and save on the older Drive page keeps readable rows in the upload and leaves a warning on the drive if it skips unreadable ones. The app can still prepare aircraft and mesh summaries if a receiver clock is far ahead.
- A link in place of one recording's originals folder no longer hides the other aircraft and mesh summaries in Reports > Sharing.
- On Windows, opening a drive's alert evidence no longer drops an entry the app is saving at the same time.
- When you specify the chip, the offline folder checker now reads the chip number from the bootloader of a whole ESP image even if the partition table lies past `0x8000`. If it does not recognize the number, it still checks for damage and counts an otherwise sound image as unknown.
- On macOS, writing an image to an SD card or USB drive now fills the rest of the last 512-byte sector with zeros if the image ends partway through it.
- If the app opens a drive but cannot read the first block of the image, the older Software OS tab no longer says the drive needs to be written again.
- On Windows, a second copy of the app waiting to record a RuView start no longer resets the folder's permissions before its turn, which could refuse the first copy's start. Other saves in that folder at the same moment, such as the activity log's, can still do that.
- A drive that listened with this computer's Bluetooth is no longer discarded, or reported as ended, while that scan has not stopped or its adapter was not confirmed released, also when STOP ALL or closing the app stopped the radios first. The drive is kept and its stop fails; the error shown does not name Bluetooth yet. A radio start that fails part-way asks what it had switched on to stop.
- In the workspace, a start that was asked for before STOP ALL or a disarm and is still waiting for the same board is no longer sent after it. It is refused and says the stop came first. One write to a board can answer more than one press of the same kind, as long as the board's firmware choice has not changed since that write. STOP ALL presses that give up waiting for a busy board share one pending stop, which the app tries to send before it lets the board go.
- The Orbic card now installs rayhunter only at this computer, after you confirm which device the password goes to. It stops if that device or the network changes first, and on macOS, where the app cannot confirm the device. Installer lines with the password are left out. Reports of a running recording or an unfinished analysis are marked incomplete.
- Aircraft captures keep the right times when the disk is slow as recording starts. The delay no longer moves every saved time.
- An aircraft capture started after the GPS fix is lost now gives new raw frames the right times.
- A delay while a received GPS message is checked or decoded no longer moves GPS-corrected aircraft times.
- A first GPS fix as an aircraft capture starts no longer misplaces its live frames.
- A drive that starts as the GPS fix lapses now waits for the fix to return. It no longer times its aircraft by the system clock.
- An aircraft capture no longer shows GPS time after its GPS time correction failed.
- If a Flipper's DTR line was low while a command or STOP ALL was written to it and rose just after, the result now says that the Flipper's command line was not open. For STOP ALL it also says to press it again. Before, the result did not mention the line.
- The workspace dock can be resized with its top edge or the arrow keys. The edge did nothing before.
- Once the local shell of the older Terminal page has ended, each further line is answered with "host shell not open". They used to be dropped without a word. Reload the page for a new shell.
- An AirTag or other Find My tag away from its owner, heard by this computer's Bluetooth, is now graded as a tracker. Headphones and offline Apple devices send the same kind of broadcast, so Drive notices and Recon history name the kind its status byte states: AirTag, Find My accessory, Find My headphones, or "Apple device or homemade tag", because a homemade tag usually looks like an offline Mac. Lists of alert categories call them all AirTag / Find My, and your choice for that category is kept.
- A crowd of offline Apple devices or headphones no longer mutes Drive notices for AirTags and marked Find My accessories. A flood of new devices that goes on for more than five minutes is now muted again instead of filling the notice list.
- A virus scanner or backup tool that holds one of the access gate's files for a moment no longer ends a sign-in in an error, makes the gate look damaged or hides the key. A gate change is refused while the gate file cannot be read, instead of dropping the key and the recovery code; `--clear-gate` still works on a file that is damaged or closed to this account, and refuses one that another program holds. Gate commands and `--help` no longer stop at a character the terminal or a pipe cannot show.
- Receiver checks now explain when STOP ALL cancels a check before it starts.
- In Scanner nodes, you can make a wired board the hub again after unpairing it. Repeated pairing requests from the same board no longer cancel its review. Check board explains when the hub refuses to relay a request.
- A status update could take the keyboard focus or a tap away from a Stop in Tasks. The list now stays put during a press, and a press never passes to another job.
- STOP ALL pressed while a Recon survey is starting, or while it saves the running drive first, keeps the survey from starting.
- One input that refuses, fails or is unplugged no longer ends a Recon survey for the others, and a start that is refused keeps the results of the last one.
- A drive can start as soon as a Recon survey has stopped. It was refused for up to a minute.
- Recon checks for a device that travels with you in what this computer's radios and boards hear, not only in what scanner nodes hear.
- Workspace tables no longer widen the page when you shrink the window or switch panes.
- The Terminal link to exclude earlier serial lines now focuses the history field even when Help is already open. Reloading keeps that field in focus.
- If a page clears a command's inputs while the palette or a menu is open, choosing the command now shows the page's instructions for completing it.
- In the older views, the latest tab link opens when the last dialog closes. Choosing another tab in Simple mode cancels a pending Pro tab link.
- Changing the web password now also disconnects a page that is still signing in at that moment.
- Input errors such as an invalid wipe threshold or an overlong wireless node label no longer use up password attempts.
- Workspace results now separate labels from values when displayed or copied. Table filters name what they filter, and columns resize when the text size changes.
- On Windows, checking the system name, processor or version no longer flashes a command window when WMI is unavailable.
- Boards you did not select can no longer crowd out your Drive readings or inflate the lost reading count.
- In small windows, Inventory and Health keep a full row of controls in view after a failed read, even at the largest text size.
- A web page can send commands and receive live updates only after its connection passes the sign-in checks. If those checks fail, the app refuses the connection.

- Settings > Notifications: STOP ALL pressed just after Save preferences now cancels that save. Before, its review could still open after the stop.
- STOP ALL results scroll separately. In a small window the radio warning, results and a row of touch controls stay in view together. Packets shows more rows when space allows.
- You can now select the MeshCore companion build for Station G2 on its ESP32-S3. The app previously listed it for the older ESP32 and refused it on Station G2.
- You can now select these Bruce builds on their own boards: Freenove FNK0104AB, Lilka, LilyGo T-Watch Ultra, M5Stack AtomS3, StackChan and Tab5, and the S3 Super Mini (madara). The app previously listed them for the older ESP32 and refused them on the board they were made for.
- GhostESP: the builds for the CrowPanel Advance 2.4 to 7 inch, the CrowPanel 1.28 inch rotary, the 4.2 and 5.79 inch e-paper CrowPanels and both halves of the GhostLink P1 can now be selected on their own boards. The builds for ESP32-S2 and ESP32-C3 boards, which were missing from the list, now appear in it. The three CrowPanel Advanced P4 archives are no longer offered for the older ESP32. The app cannot write them, because they hold no whole image.
- M5Launcher: 27 builds can now be selected on their own boards. They are for the M5Stack AtomS3R, Tab5, Paper Color, Paper DIY and Paper Mono; Seeed Studio reTerminal D1001, E1001 and Sticky, SenseCAP and Wio Tracker L2; LCDWiki ES3C28P, ES3C35P and ES3C40P; Elecrow 7 inch ESP32-P4 and ThinkNode M9; LilyGo T-Display P4; Heltec LoRa32 Expansion V2; Waveshare ESP32-C3-LCD-1.47 and ESP32-P4 5 inch; CYD 3248W535C; Xteink X3, X4 and X4 Pro; Espressif Korvo with the ESP32-S31; RenPhone Accretion; Marauder v8; Pancake; and WaveSentry R1. The builds for ESP32-C6 boards such as the Arduino Nesso N1, which were missing from the list, now appear in it.
- The command line refuses to write a drive or change the access gate when you also ask it to run another command. Run each command separately.
- The Share panel now explains which action needs to be done at the computer running the app.
- If a request hangs or a cleanup step fails when you close the app, the app still tries to stop the remaining work and reports what failed.
- Changing the web password now disconnects a device even if its page reported that it had already left.
- With safety warnings turned off, an automatic rule could send a dangerous command that a nearby device had put in its own name. The name is now checked whatever your warning settings are. A rule that uses the name skips a device whose name reads as a dangerous command, and that can be an ordinary name with such a word inside it. Your other rules fire as before.
- Settings > Help opens the workspace guide automatically. You can now read all ten previously disabled topics offline.
- Drive saves the first readings while an input is still starting. The next start recovers saved rows even if the session file or journal was interrupted. Drive skips a locked recording and tries again at the next start.
- A refused Drive start no longer leaves a blank recording. Drive tells you if it kept a recording or could not confirm that it saved the recording and stopped the inputs.
- A tool that has finished is no longer reported as stopped, timed out, silent or holding its output open because the page was slow to show its last lines.
- When the app cannot see a tool end, it says that it asked the tool to end. It used to say that it had ended it.
- A program that exits during a final check keeps its exit result. If the app has to stop a program left behind, it records that separately. Error logs shorten file paths in chained exceptions.
- After a program exits and closes its output, the app allows up to 1.6 seconds for its console helper to finish before reporting a stop. Error logs keep fractions, URLs and words like read/write intact.
- A tool that cannot be started because of a character no program can be given is reported as not started. It used to end the job with an error.
- On Linux and macOS, where a program that a tool left running still holds the tool's output, the port stays busy until the app is closed. It used to be free at once, though that program could still be using it.
- Firmware and drive pages keep the final result separate from progress and stop requests. An interrupted erase with an unknown outcome no longer says it never started.
- The map shows each Drive alert once, at its latest recorded position.
- After STOP ALL, a Flipper's line that reads like a stop answer no longer removes the lamp's "not seen to stop" note when something that may print other devices' messages, such as a Sub-GHz chat, could be running on its connection, or when the app cannot tell. The note stays until you put it aside or the connection ends. A line printed before the stop went out is no longer taken as its answer.
- STOP ALL keeps a network scan or a macro from starting when its request was still on its way as you pressed it. Some of these used to start right after the stop.
- Page and tab links open the matching tab in the existing pages, including after you accept the first-run notice or switch to Pro. Unavailable panes link to their page.
- The workspace explains when it cannot read a newer command list and asks you to reload if the page was already open.
- Deep scan records a protected network as protected. It used to save every network it heard as open.
- Deep scan reads captures on Windows. Every reader used to stop at once with "OSError".
- The evil twin alert fires for an open copy of a protected network heard by the host Wi-Fi sweep, deep scan or a scanner node, not only by a board. A network whose security is unknown is never counted as open.
- A later sighting with an unknown security label no longer replaces a known one in the WiGLE and summary files.
- Scanner node sightings are placed only at a GPS fix from the last five seconds, like every other source.
- A field subscriber that fails is logged with its cause, and the drive status names it and the type of its error.
- Quarantining a saved drive part says that its rows stay in the drive's records and exports until the whole drive is deleted.
- The network scanner reports a port as open when its service resets or closes the connection after accepting it, and counts a host that refuses connections as up. A host that gives no answer is counted as down and shown as seeming down, since a filtered host is silent too.
- UDP scans accept any port, so `--udp top:20` and lists such as `snmp` work. Ports without a known request get an empty datagram, and each result says which probe produced it.
- A host scanned for the first time gets its hardware address, and MySQL on port 3306 is named.
- The built-in scan sends its HTTP request only to web ports, so a network printer on 9100 no longer prints it. The scan request's `probe_every_port` option still sends it to every silent open port, and the review of the scan says a printer will print it.
- Offline recordings keep source interfaces and snapshot lengths. Merging simple packets from different interfaces uses separate PCAPNG sections when required.
- Packets opens complete frames before a cut record and shows the offset where reading stopped.
- The map rejects cut captures so a partial list of places cannot appear complete.
- Capture history labels recovered recordings and counts only yours. The sole configured account can review and remove older recordings without an owner. If ownership is unclear, the page shows the folder instead.
- Update checks read further release pages when needed and can report the latest installed version as up to date.
- A failed configuration migration leaves the previous version recorded for a retry on the next start.
- Field services explain startup failures without showing exception details and retry on the first request after 30 seconds.
- Saving notification preferences keeps other changes made in Alert audio, and vice versa.
- The analyzer file pickers now reject the same reserved Windows names.
- Writing an OS image to a card refuses the disk the computer runs from. Before the first byte it lists the cards again and checks the chosen card's size and identity, then checks the drive it opened: its size on Linux and macOS, its disk identity on Windows. It refuses a card whose volumes are still mounted.
- Downloaded OS images are kept in a private folder inside the app's own folder, not in the shared temporary folder. An image kept from an earlier write is checked against its recorded hash before it is used again.
- The safety lamp waits for a fresh reading before showing SAFE when a page opens, after STOP ALL and after any command that can change what the app is doing. If the read fails, the reading is over 30 seconds old or a newer change has overtaken it, the lamp shows NOT SURE and explains why.
- A workspace command that fails says that it failed and gives a reference to its log entry, in words different from an interrupted one.
- When the access state cannot be read, stop commands still go through and every other command is refused with that reason. The page no longer treats the person as a viewer without saying why.
- Calculator works in the workspace.
- A workspace page that holds only previews no longer shows sample data as if it were the app's own. History, Incidents, Sensing, Followers, Graph, Survey, Recovery, Targets and Rules open the existing page for the same subject, and Missions says it is not built in this version.
- A saved layout that cannot be read is reported on the page once, with the cause in the log.
- A receiver stop that could not be confirmed when leaving a page is reported on the next page.
- STOP ALL from any screen, the desktop windows as well as the web page, stops a macro playing on a port, then tries the port's stop line once the macro lets go of it. A macro started on that port while STOP ALL is under way is stopped before its first step. A macro playing from the desktop used to keep its port while STOP ALL waited for it to end.
- A macro that ends early after a step may have reached the board still sends its stop steps for the board it plays on. Its end says which stop steps went, which were tried and failed, and when the stop was picked from the macro's label because the board's firmware is not known. An early end could skip them, and a stop that failed was called sent.
- A macro step whose filled-in value would put a line break or another control character into its line is not sent, and the run ends naming the step and the variable that supplied it. Those characters used to go to the board.
- When a macro ends early, the report names any step that may have reached the board and lists the steps the app did not send.
- Routing rules fire when a target is added or sighted again, not when the target list tidies itself. A rule refused for a target is recorded once a minute for the same reason. It used to be recorded on every report.
- A board whose firmware is not named yet has its lines kept as they came. They used to be read as Marauder and turned into targets. A STOP ALL that had to wait for a busy port now describes the board the same way as one sent at once.
- A page refresh no longer closes the confirmation you are reading.
- Reading one map view no longer cancels a different map read already in progress.
- If the app cannot keep a note of a command whose result is still awaited, it tells you to stay on the page until the result arrives. It used to give no warning.
- In Listen, changing the frequency or mode clears the notice acknowledgement and says why beside it. The tick used to stay set.
- Starting, tuning and recording in Listen each need the notice acknowledged for the frequency and mode in use, also after another page retuned the receiver. Tuning and recording used to have no such check.
- Listen commands in the menus and the command palette point to the notice when it needs acknowledging. They used to give a general message about command input.
- Live readings on Drive, Listen, Bluetooth, Hosts, Spectrum and Wi-Fi keep updating while a confirmation opened from another panel, a menu, the command palette or a key is on screen. They used to stop behind any open dialog. A panel may still hold its own reading while its own command is being confirmed.
- Before a Flipper flash with a custom profile on the esptool backend, the app finds or fetches qFlipper-cli. You can cancel that preparation without confirmation. A missing CLI, a failed fetch or a bad package is reported with nothing written. These used to be reported as a flash that may have written.
- On Windows, the `full` and `qtweb` extras hold PyQt5 below 5.15.12 and PyQtWebEngine below 5.15.8 after a PyQt5 5.15.12 install failed at Qt application startup in testing.
- On both the qFlipper and custom esptool backends, cancelling a qFlipper-cli download stops it within a quarter of a second once the server begins to answer, even if it sends very little. The flash ends as cancelled with nothing written. The log shows download progress every few seconds. Previously, cancellation waited for the whole download and a failed download could mask the cancellation. The app refuses a package with empty firmware before writing. A custom esptool profile also refuses to write while another qFlipper run has the Flipper, and its errors name qFlipper-cli.
- A STOP ALL receipt and the activity log name a partner session and a live capture that were asked to stop. They used to be listed as other work in the app.
- Resuming a board drive no longer fails on a saved sighting the app cannot read, and the drive shows a count of the unreadable rows it found. Whole-drive survey exports keep the readable rows and report the skipped count in the `X-Drive-Damaged-Rows` response header.
- Firmware and board job messages now hide commands, local paths, MAC addresses and labelled passwords from pages on other devices. Pages on this computer still receive the original output.
- Correcting one receiver now keeps the corrections for your other receivers. Changing or clearing the path to one receiver program keeps the paths to the others.
- Saving a RuView server keeps your other servers and their tokens. If the settings file is temporarily unavailable, the app keeps your last known choices and Preferences tells you how to save pending changes.
- If the app cannot read your settings at startup, it retries before asking you to try again. Editing Watch leaves Silenced alone, removing a sound clears its assignments first, and adding a scanner after a reset no longer restores old boards.
- Drive scores can change with the new Wi-Fi security groups. Reports list unknown labels separately from open networks, group enterprise labels under EAP, count DPP as WPA3 and give WAPI zero points. WPA3-192 stays under WPA3. If RSN shows protection but the key method is unknown or given only as a number, reports list it separately at zero points.
- WiGLE summaries can show fewer open networks because they count only explicit open labels. Bluetooth rows, WAPI and missing or unrecognized labels count under Other or unknown. Wi-Fi exports leave AuthMode empty when the label is missing.
- New scanner recordings show code 8 as WAPI (0 points) and codes 17 and above as unknown (0 points). Older drives keep their saved WEP (5 points) and WPA2 (70 points) labels for those codes.
- The target list and Wi-Fi analyzer keep a known security label when a later reading is unclear. Unrecognized host summaries and older board rows without security details now leave the label blank.
- Windows networks using Open authentication with WEP encryption appear as WEP. Missing Linux capability and suite data or conflicting security fields leave the label unknown. Older board records retain personal, enterprise and mixed modes.
- Long tables opened from a workspace menu now scroll without sending you back to Inventory.
- If a job changes while you press STOP or Details, the table asks you to press again even when the browser omits the pointer ID.
- Drive counts TKIP and CCMP even when they appear in separate brackets. An unfamiliar detail no longer hides a known security mode in brackets. Hunt uses the same open labels as Drive.
- Linux and macOS now refuse a second start with the same account and data folder. Windows now lets you run separate copies with different `CC_DATA_DIR` folders. If the folder cannot be locked, the app warns you and starts.
- Listen now finishes the current WAV before changing frequency. A slow or incomplete save leaves the receiver at the old frequency. Listen reports empty takes, lost audio, the recording limit and unfinished files from an earlier run.
- A delayed Tune or Stop recording from the older Listen page leaves a newer recording alone. Stop receiver reports when it is still waiting and shows the final file once saving ends.
- STOP ALL now cancels pending prompts and sends while a page checks what to do next. If a request has already gone out, the page still shows its result.
- If the Qt check fails or hangs, automatic desktop startup uses your browser on a free local port by default. Use `--port` to choose the port. The app explains how to stop it and shows the address when no browser opens.
- Resuming a drive keeps readable aircraft and mesh rows, reports unreadable or excess rows, and saves the original snapshots as local .bak files before replacing them.
- Aircraft and mesh ZIPs report skipped rows. Dates past year 3000 no longer stop WiGLE, summary or GPX exports, and incomplete Unicode in a Bluetooth name no longer prevents resume or export.
- Drive labels the total number of dropped rows without attributing every loss to the recorder.
- Resume reports how many aircraft and mesh nodes are in use. Recovery keeps the latest damage notice and flags new backups, even when an older backup was acknowledged.
- Drive refuses a survey download if every saved row it needs is unreadable. A drive with no rows still exports normally.
- Recovery reads valid rows from a damaged drive journal, reports unreadable rows and keeps the original journal in a local .bak file.
- STOP ALL now prevents pending LoRa messages, Wi-Fi sweeps, board commands and board scans from starting. You can still send a stop or disarm a board. A line of one to three Ctrl+C presses goes out without a line ending.
- When the app cannot confirm that a flash tool exited, the result now says the board's contents are unknown and warns if the tool may still hold the port.
- Settings names unreadable choices and uses their defaults. If the encryption choice is damaged, new macros require the access gate until you choose again.
- Reset settings now warns that it clears alert lists, the drive ignore list and LoRa networks. It also tells you that your Bluetooth history storage choice stays.
- If another program holds a damaged settings file open, the app shows the system's reason without exposing the file path.
- Invalid safety choices keep warnings on. After settings damage, new macros stay protected until you choose. Turning encryption off leaves existing encrypted macros accessible with the gate unlocked.
- If the app loses access to your settings file, it asks before dangerous commands and turns off automatic board connection and identification. Choices you make for this run still apply.
- Reset settings explains why new macros still need encryption when the app has kept an unreadable settings file.
- `--list-backups` no longer crashes on a labeled backup when the app runs without a console.
- A successful retry clears the command's refusal at the top of the workspace as well as in its panel.
- If the desktop opens in a browser, use File > Quit in the tab that signed in automatically. Closing the tab leaves the app running.
- When a write keeps the desktop window open, the workspace shows what is running and what each close choice does. File > Quit works on every desktop page. In the workspace, Ctrl+Q does nothing while a text field, a list or the terminal has the focus.
- Ending work to close the app cuts only the writes the question showed. A write that began after it goes on to its end, for up to 15 minutes, before the app exits.
- On the older pages, the question about ending work is asked again when that work changes, and its buttons stay in reach below a long list.
- In Devices > Firmware > Jobs, hidden write choices no longer reach menus, a start's result stays when the page updates during its review, and the flash-size note names only full writes of separate files. The dock drops its readings as soon as a status read is refused.
- Fixed timing-sensitive tests for alert delivery, report redaction and process startup.
- The local version check in Firmware > Tools now recognizes legacy Nordic programs and keeps Adafruit post-release numbers. It shows an unknown version for qFlipper release candidates or when it cannot confirm that the program exited.
- The app now warns at startup and in Updates when it cannot save the installed version. Finder clears its last reading when the signal goes quiet. The Notifications picker names recognized tracker kinds.
- Quarantine now moves a log instead of copying it, Undo puts it back, and taken names, damaged quarantine records and unreadable upload history are shown instead of hidden.
- Desktop builds now include `CREDITS.md` and `DISCLAIMER.md` alongside `LICENSE`.
- Listen restores gain, volume and squelch together, steps the selected preset, keeps newer edits and lets you undo changes before saving.
- Recon's records no longer keep a password typed as `user:password@host`, or that of a proxy whose user name is a mail address. An imported Nmap command is cut short where an unquoted password may begin.
- When esptool ends a flash or restore with an error before it starts to erase or write, the result now says nothing was written instead of asking you to check the board.
- When another action holds a board's port, the STOP ALL result says the board may still be transmitting and no longer promises that the stop will be sent.
- Undo puts a quarantined log back in its place among the logs still there, also after an earlier log was deleted in Library. A log quarantined by an earlier development build, and any log quarantined after it, can come back too late in the list after such a deletion.
- STOP ALL, or a stop for that board, now cancels a mesh message that has not yet been written to the board, including one waiting for a busy port. The page says a stop came first, and you can send the message again. A message already written to the board is not called back.
- Ending a drive no longer stops or counts a deep scan started after its own. An adapter whose capture tool failed while starting is checked before it is called free. A paused USB Wi-Fi reader is retried only while both power readings are fresh. A deep scan asked for while the last one is still finishing says so. A USB retry called off because a power reading had gone stale no longer uses up one of the recording's retries.
- Resuming a drive after deleting or quarantining one of its parts no longer reuses that part's number, so Undo can still put a quarantined part back. Each new part is checked against its saved file, and only its own observations are offered for upload. Parts removed before this version are not covered.
- WiGLE and WDG Wars CSV and aircraft uploads now distinguish acceptance from uncertain delivery. Check your uploads before confirming another copy. Redirects are refused. Direct WiGLE uploads leave no receipt. Older builds drop unconfirmed rows and warn of incomplete history.
- On Ghost ESP boards, `karma stop`, `blespam -s` and `dhcpstarve stop` are sent without a confirmation question. `tplinktest off` is no longer sent after STOP ALL and no longer cancels other lines waiting for that board.
- A deeply nested line in an incident log counts as one bad line instead of failing the whole file.
- Pi, OS and Tails downloads check the address that is actually requested, so a redirect cannot pass the host check and connect somewhere else. Pi image listings check each redirect too.
- A LxveOS arm line carrying a stray answer field no longer raises an error or fills the log.
- In local-only mode, operators can use Tools > Settings > Updates > Check now for the same confirmed release check as the Updates page.
- Flashing checks the exact filename and any folder the build specifies in a release archive. It stops if a required file is missing or a requested filename appears more than once, even with different capitalization.
- STOP ALL now interrupts a Drive that is still starting, stops its inputs and keeps what it recorded. A pending request to start a Drive or LoRa Listen no longer starts it after STOP ALL. Stop listening responds even while a Drive is starting.
- STOP ALL now also holds back a scanner run, partner session, aircraft reception or recording, packet capture, passive board input or hunt whose request was still arriving, and says so. Identify, Set light, Make hub, Pair, Admit and Check board are not written after a stop and read as not sent. STOP ALL no longer waits for the scanner hub to save or a packet capture to look up an account.
- ESP32-DIV: a network or Bluetooth name that looks like a result line or the board's banner no longer changes what is listed, and a very long line no longer stalls the board's output.

### Removed

- The old desktop tab window is removed. The app's graphical interface is the web workspace, in a desktop window or a browser.
- Offline maps: the older pages no longer download street tiles, because the map providers' terms do not allow saving areas for offline use. Tiles already saved on this computer still show.
- The wheel no longer installs 32 icon files that nothing in the app read.

## [2.1.0-beta.3] (2026-12-16)

These changes landed on [`dev`](https://github.com/LxveAce/cyber-controller/tree/dev) after the [v2.1.0-beta.1 tag](https://github.com/LxveAce/cyber-controller/tree/v2.1.0-beta.1). Some have no controls in the app yet.

Nothing in this beta has been tried on hardware. Most of the new workspace pages are not wired to the app yet and show a one-line placeholder. To connect, flash or scan with a board, open the existing pages from Settings / Appearance.

### Added

- Recon records results from a new network inventory scanner in its history. Offline reports compare saved results with an expected inventory.
- Packet records preserve exact timestamps. Readers and writers handle both PCAP and PCAPNG files. Display filters can test whether a field exists, compare values and match ranges.
- New readers summarize UNO Q surveys in CSV and JSON and count missing GPS fixes in StackChan surveys. A reader for XIAO event logs separates optical and radio observations.
- Offline audio decoding converts recorded AM and FM signals to WAV files.
- Work has started on a new workspace. The command bar remembers previous commands. Tables with sorting, column choice and paging are built, but most pages do not show them yet.
- The workspace lists pages for Scan (BLE, LoRa packets, aircraft, spectrum, sensing), Capture (Packets, Listen, decoders, Drive sessions), Analyze (the map, evidence, offline data, packet statistics, Recovery, a device and target graph), Followers and an Operate console.
- In this beta, Hosts & services runs a host scan and Broadcast sends messages, each after a review. Packets opens a capture file and shows its frames and decoded fields. Inventory, Appearance and a few other pages show saved state or settings. The other pages show the placeholder until they are wired.
- Running the source now opens the new workspace after sign-in. Settings / Appearance links to the existing pages and can make them the default again, and the activity log records that choice. `CC_WORKSPACE=0` keeps the existing pages and `CC_WORKSPACE=1` opens the workspace in any build. A final release still opens the existing pages.
- The Firmware card can read the version on a connected Marauder board and compare it with the listed release.
- The Marauder device menu adds brightness, rainbow LED, SD directory, backup status and GPS checks.
- Marauder flashes in full to ESP32-C5 and ESP32-C6 boards. Each board gets the bootloader, partition table and OTA data that upstream's v1.21.1 installer archive holds for it, each checked against its pinned SHA-256 before anything is written.
- A Marauder board running an older release is offered "Update to" the listed release first, on the Firmware card of the existing pages (Device → Firmware). The update writes the app alone into the app partition that the board's own partition table gives. Where that table has an OTA data partition, the record of which app slot the board starts, the update writes it blank in the same write, so the board starts the new app even if it last started the other slot. It says what it leaves: the bootloader, the partition table, NVS, the SPIFFS settings and the SD card. A board on the listed release is up to date, and a board the app knows runs Marauder whose version does not come back is offered the update and the full flash. The workspace Firmware page shows the same offer only as a replay of sample answers and writes nothing to a board.
- Marauder gains the commands of v1.21.1 that do not disrupt, for recon, Remote ID, CSI motion, fox hunts by index, AirTag, Flipper, probe, Pineapple and multi-SSID lists, station selection, geofences, GPS output and points of interest. The device menu gains sniffers, lists, selection, clearing, tracking and GPS entries, and the parser reads their start lines, GPS answers and listings only behind the echo of a command the app sent.

### Changed

- A beta now opens the new workspace after sign-in, as running the source does, and so does an alpha or a release candidate. The existing pages are one click away in Settings / Appearance, which can also make them the default again. While the workspace is available, the existing pages have a Workspace button that opens that panel, so the choice can be undone from the desktop window. Starting with `CC_WORKSPACE=1` also opens the workspace.

### Fixed

- Wrong web passwords no longer lock the owner out. Before, five of them from anywhere refused every new sign-in, the owner's included, until the cooldown ended. Now the last sixteen addresses that signed in, and this computer, each have a count of their own; every other address shares one, and a refused one is told to sign in from a device that has signed in before, or at this computer.
- Web sign-ins sent at the same moment each count before their password is checked, so sending many at once gets no more tries.
- The access gate's state says how many of the app's files could not be made owner-only, and, at this computer, what each is and why.
- Unlock answers sent at the same moment each count toward the cooldown before they are checked, so sending many at once gets no more tries.
- A change of the access gate's settings that cannot take the lock it shares with the gate command in a terminal now fails with the reason instead of going ahead without it.
- The Rayhunter card accepts only an Orbic address on a local network, and says why it refused any other before anything is fetched or the installer starts.
- A firmware update offered from a version reading no longer ends with a server error when the version is read again at the same moment.
- STOP ALL also stops network scans started from this app, and its receipt says how many it asked to stop.
- A host scan confirmed just before STOP ALL no longer starts after it. Hosts & services says STOP ALL was pressed before the scan could start.
- STOP ALL for the checked devices on the Broadcast page no longer stops this app's network scans, and its receipt says so. The STOP ALL button in the top bar still stops them, and its receipt on the existing pages now says how many it asked to stop.
- A send, scan or stop whose answer arrives after another command was pressed is shown as it came back. When the app cannot know the outcome, the page says so and points to the log instead of saying nothing was sent.
- Stopping or cancelling a job is never refused by the request limit.
- A host scan leaves out an excluded address however it is written, so `0:0:0:0:0:0:0:1` excludes `::1`. Hosts & services refuses a scan that would still reach an excluded address.
- A typed Broadcast line from the workspace goes only to the board connections the review showed. A board that reconnects during the send is skipped, and its receipt says it changed after the review.
- Settings / Appearance alone decides whether the workspace or the existing pages open. A choice an earlier version kept in the browser no longer sends the app's addresses to the existing pages, and it is cleared.
- Saving the default GUI in Settings / Appearance works while the computer has no network, as long as the app runs on this computer.
- After a review, a workspace page says "Not sent" or "Not started" only when the app itself refused the command. A gateway timeout or any other unclear failure says the outcome is unknown and points to the log.
- The workspace shows the authorized use notice at every address, including a direct link to a page, until it is accepted, as the existing pages do. The notice has its own STOP ALL button, and Ctrl+Shift+F12 still stops everything while it is open.
- Every workspace page has an Existing pages link in its top line. It works even when the workspace fails to start, so the desktop window can always get back to the existing pages.
- A workspace page closed by newer pages says so and offers to reopen it.
- Workspace pages open with their saved theme, density and pane sizes.
- The Marauder build list shows the newest dated file for each board and counts the older builds it hides.
- Firmware pages explain when a profile lacks boot files or an image targets a different chip.
- Marauder no longer offers bare list commands as shortcuts for saving or loading settings.
- The ESP32 DIV command list identifies the inactive NRF24 jamming command.
- The bundled CYD display probe no longer contains the builder's home directory.
- Broadcast points to the Send panel for sending and viewing receipts.
- The web flasher manifest labels restricted firmware and its board variants for authorized testing only.
- Marauder's select -s selects SSIDs and select -c stations, as the firmware reads them; the app had named select -s for stations.
- Diagnostic reports count withheld terminal lines even after the private key header leaves the history.
- Setting up the access gate on a computer that cannot lock the vault store no longer warns that an old password might open a vault that does not exist.
- Replaying an old message from a node no longer clears or renews proof of its identity. The app discards replays and reports their count periodically in the diagnostic log.
- Command records keep longer names that contain a password, such as a network name with a suffix. They still hide the password on its own, on a password flag and in repeated fields.
- Marauder help now identifies the selected stations at risk of disconnection during deauthentication.
- Passive iBeacon listening appears under Scanning without a transmit warning. Beacon transmit commands keep their warnings.
- Marauder now warns about network traffic before joining a saved network or running a ping, ARP, service or full port scan.
- A full flash of firmware made of separate files, such as Marauder, needs the board to report its flash size, and its partition table must fit that size. A board that reports no size is refused before anything is downloaded, and the app alone is offered instead.
- A full Marauder flash to an ESP32-C5 or ESP32-C6 writes the pinned v1.21.1 boot files only with a v1.21.1 build. A build of a later release, or a kept copy whose release is not known, is refused with the reason, so a new app is never paired with an older partition layout.
- On the Firmware card, a board the app does not know as a Marauder board is no longer offered "Update" after Read running version refuses it. The card says why, and an update is offered only after the version was read from a board the app knows runs Marauder.
- After a flash whose write is not known, the Firmware card says the board may have been written, not that it was. It still clears the version it read before.
- Each row after the first of a Marauder Remote ID list is marked as not sure, because a drone's label can write a whole extra row, including the last one, which no later row shows up.
- Recon asks for confirmation before a Marauder board scans its network. Changing the scan requires a fresh confirmation.

## [2.1.0-beta.1] (2026-12-16)

### Added

#### Workspace and startup

- First launch asks you to accept the authorized-use notice. Settings → Help opens the workspace, how-to and Recon guides and the terms offline.
- Ctrl+K finds pages and commands. Ctrl+M switches between Simple and Pro. You can choose startup tools, restore the full layout and redock a detached view.
- Settings offers larger text, touch controls, directional navigation and color choices. The browser remembers display preferences.
- `--ui web --no-browser` serves the workspace without opening a browser. `--ui terminal` opens an interactive serial console.
- Settings → Remote Access links to the touch remote. The home-screen app caches public files and still needs a live connection.
- Settings → Updates lets you download and check an offered stable release in the Windows single-file app's own window. Restart when safe installs it after closing. The app keeps one previous program and asks before putting it back.

#### Boards and firmware

- Dashboard groups boards by firmware and shows port use, work started by the app, drive recovery notices and recent faults. You can select a preferred port and enable connection on arrival.
- Identify reports conflicting replies. You can confirm or clear a firmware choice without writing to the board. That choice selects a parser and commands without proving the board's identity.
- A separate board check reads chip and flash capacity. A CYD display probe writes to the board and requires local confirmation. Erase has its own confirmation and result.
- Selected Device shows a possible Dead Man's Switch unlock request and reported attempts. A single wrong answer can erase a board. Dismissing the question does not unlock it.
- STOP ALL reports each board's outcome. A busy port can receive a pending stop when released. A board that did not receive a stop may still transmit.
- Device → Firmware shows each profile's capabilities and requirements. You can check installed tools, filter and compare builds and retry a failed lookup.
- Choose the profile default, an app update or a full boot chain where supported. An app update uses the board's partition table. A full flash can erase settings and data.
- Firmware accepts local files up to 64 MiB each. You can inspect a file without saving it, review offline coverage, keep or remove files and track a local flash. A raw write at a chosen address needs confirmation on this computer.
- Board backups reads the flash, checks saved hashes and restores a compatible copy on this computer. An estimated capacity can leave an incomplete copy. You can request a backup before an esptool flash.
- Firmware queue runs one job at a time. Progress identifies the job and build. Request safe stop waits for a safe point. Check the final result before retrying.
- Kept downloads lists saved builds, recovery warnings and removal options. Firmware updates checks kept releases on request. When GitHub is unreachable or rate-limited, esptool can reuse a matching build and show its age.
- The UF2 picker lists identified bootloader drives on this computer. Meshtastic profiles include nRF52840, RP2040 and RP2350 targets. Listing and selecting drives requires local access. A completed copy cannot confirm board acceptance.
- SD card images reviews the release and removable drive before overwriting the whole drive. Once writing starts, the job continues through readback.
- Device → Software OS prepares local or downloaded Tails, Kali Live, Arch and Parrot images. It shows verification, asks separately before erasing the drive and marks unfinished writes. An unanswered confirmation expires after 15 minutes.
- Scanner firmware for ESP32-C5, C3, C6 and S3 comes from a fixed revision. The app checks each image's SHA-256 hash before writing it. Installation clears the node's settings.
- `--prepare-flash` reviews Dead Man's Switch setup and prepares a host bundle. Preparation neither flashes nor protects the board.

#### Observations and reports

- Hunt shows Wi-Fi grades and channel counts, BLE signal traces and sortable reports. Nearby devices can supply misleading names or entire rows.
- BLE history can stay in memory or use up to four 16 MiB plaintext files after consent and restart. You can remove old segments by name. Full history refuses more reports.
- Targets offers filters, freshness and removal counts, actions for a selection and a macro input preview. Node Graph remembers positions. Tail Detect has per-tab persistence and ignore controls.
- Incidents filters redacted AntiHunter reports by status, category or reason. Sense separates rejected and stale readings from a clear room.
- Recon shows live output, compares saved scans and imports Nmap XML. It supports a built-in scanner, separately installed Nmap and compatible Marauder boards. Board coverage is simulated.
- Recon Inventory links hosts and survey sightings by hardware address and marks the links as inferred. Wi-Fi listening receives only. Bluetooth scans send requests. Silence cannot establish that a port is closed.
- Device → Mesh shows Meshtastic status, radio settings, channels, peers and last contact. Topology shows who heard a peer directly. The peer list excludes positions and keys.
- The Meshtastic inbox keeps the newest 1,000 messages per port in memory and counts older messages dropped. You can remove local messages or send up to 233 UTF-8 bytes to a channel or peer. Delivery is unconfirmed.
- RuView shows server readings, nodes, estimated vital signs, pose and training results with their age. Named profiles, operation checks and the model catalog help identify the selected server.
- RuView separates calibration requests from measurements. Recording previews check names again at start. Local history holds 1,024 start requests, including unanswered ones. Names can collide and Stop ends whatever the server is recording.
- Offline Data summarizes saved Remote ID, Sub-GHz and BLE samples. PCAP summaries and paired SigMF sample previews run in the browser. Transcript replay shows a simulated timeline without contacting hardware.

#### Surveys, maps and radio

- Drive checks source readiness, records sessions and shows saved parts after stopping. Files supports individual file management, local survey previews, rejected rows and named GPS trails.
- Drive reports compare sessions. Files summarizes WiGLE logs and offers coverage plans and map exports. Share previews eligible files and services, checks upload accounts and shows replies, history and statistics.
- Drive → Files previews survey logs from individual files or a local folder before import. You can also preview logs from a compatible handheld over plain HTTP. Use the setup link only on a trusted network.
- Scanner Nodes shows the firmware source, board health and each board's reply to a survey plan. It lists hub members and remembers the last hub. Live records from third-party hubs and 6 GHz bridge status are unavailable.
- Dashboard and Map show GPS source, age and confidence. You can choose a position source, center on a fix and review missing street tiles before caching an area.
- Map previews local surveys and trails. Timestamped GPS logs and heatmaps stay separate from community camera records. Camera GeoJSON can be reviewed and saved as an attributed CSV.
- Radio shows receiver support, reader capacity and service health. You can compare spectrum snapshots with live sweeps, review peaks by location, listen to audio and inspect recordings, decoders and aircraft reports.
- LoRa has separate radio, node, public chat, packet and operator views. Alerts adds evidence export, local sounds and a ten-minute quiet period. Finder adds a signal trace and optional audio.

#### Commands and saved work

- Operate → Macros creates, records, imports, edits and duplicates plain or encrypted macros. It lists skipped files and warns about unsaved edits and conflicting changes.
- Recording keeps pauses and counts steps beyond 128. Playback accepts a speed and asks for placeholder values. Reply checks time out after two seconds. Simulated previews send nothing.
- Broadcast previews a named action per board and records each result, including skipped or uncertain writes. Target actions and broadcasts do not retry or become recorded macro steps.
- Cross-Comm shows recent targets and redacted rule outcomes. Clearing one display leaves the other views intact.
- Terminal separates displayed text from serial history used in reports. An optional local shell can be reopened after a disconnect.
- You can remove individual captures, targets and BLE reports. Removing a capture waits for active work and leaves its source file. Unused downloaded wordlists can be removed separately from bundled or external lists.
- Settings → Diagnostics previews the redacted text before you copy or save it. The app shows omissions, size and SHA-256 and holds up to four reports in memory for 30 minutes.
- Activity Log shows the latest 200 records, archive details and chain checks. A separate redacted export lets you review what you share. Recent write counts appear separately from the audit trail.
- Application Logs keeps up to 32 files of 1 MiB each. At capacity it counts missed lines until you remove an older file. Console output continues.

### Changed

#### Launch, updates and packaging

- The web server opens the workspace by default. Older pages remain available. Closing the chooser quits. Windows uses native startup dialogs. The old `tk` and `tui` options open web and terminal mode respectively.
- File → Quit and Ctrl+Q use the desktop close check. You can wait for active work, retry or confirm immediate exit at the risk of an incomplete write. An OS image still under review is discarded before writing.
- Updates shows the running version and previous installation result. A completed check is reused for one minute. Connection failures allow immediate retry. Stable builds see final releases. Prereleases can see later candidates for their version.
- Release checks compare the tag with the source version and exercise the portable Windows app and installer. The Windows installer offers separate Bluetooth LE, USB radio and Wi-Fi tool components. It supports `/NOICONS`. The executable shows its version. Only Windows builds include the aircrack-ng pack.
- Builds omit the old tab window and the Tk and Textual extras. Package checks compare, install and start the wheel. Builds carry lookup-table credits and the Bluetooth table's BSD 3-Clause license.
- Settings remembers Dark and adds 19200, 38400 and 57600 baud for the next connection. Save and Reset report temporary changes. Reset identifies affected settings and credentials without deleting referenced files or server recordings.

#### Devices and downloads

- Connect listens by default. Automatic identification is optional. Identify reports a disagreement without replacing a manual choice. A name heard over the air can still resemble a reply.
- `/api/device/relayed-firmware` selects how to read a board behind an LxveNode. The choice lasts only while the device record exists. Relayed reports cannot establish a safe state.
- Wireless nodes: the app now says they cannot be used yet, and why. Earlier entries called them working. The app cannot put a key into a node, and the node firmware in `firmware/node` does not use the keys the app uses, so no message gets through. The node status, the Nodes page and the answer to each node action carry `usable` and `why`, and the firmware's README and protocol say the same. Nothing was removed and no action is refused.
- Firmware and the older flash page use local availability from `/api/firmware-list`. A missing program, an unpublished file and a flash without hardware evidence have different explanations.
- Flashing with cc2538-bsl, HackRF, nRF DFU and dfu-util remains unproven on hardware. A tool that finds its own device leaves the selected serial port alone. Only one flash runs per such tool.
- ESP checks the chip and capacity before downloading. Multiple matches require a build choice. Marauder distinguishes the original BFFB from BFFB v2 and lists the M5 Nano C6.
- Progress separates download size from writing. `/api/cancel` accepts a port or job ID. The result distinguishes a finished tool, a completed copy and a verified write.
- Downloads stream to account-private storage. The limits are 64 MiB per image, 256 MiB per archive and 2 GiB overall. Build lists last ten minutes. Each flash works from separate staged files.
- `--check-firmware-updates` checks Kept downloads. Older temporary downloads and Firmware Vault files stay in place. `--list-backups` now reads the app's own backups folder.
- Flipper distinguishes qFlipper from its CLI and asks which package to use. Custom and ESP-AT need local files. BlueStress and the nRF Sniffer lack fixed downloads.
- The Orbic card uses the RayHunter network installer and offers HTML report downloads. Selecting the profile no longer starts a legacy ADB installation.

#### Readings and limits

- GPS favors the latest trusted position and explains uncertainty. A map may still follow an uncertain fix. Hidden views stop polling for location.
- Live lists retain the newest 5,000 targets and 200 BLE reports and count displaced entries. Capture storage refuses new records at 5,000. Memory history refuses new BLE reports at 4,096 until cleared or restarted.
- GhostESP entries without a board-supplied number no longer offer actions that need one. Confirmations show the proposed commands where no board check is needed.
- Repeated STOP ALL requests skip a stop still being sent. A disconnected or skipped board may still transmit. Disarming alone does not stop an operation.

### Fixed

#### Startup and desktop

- Browser mode unlocks and signs in locally. Duplicate starts, unavailable unlock dialogs and failed launches now explain what happened. Bind errors name the address and port.
- A failed system webview falls back to Qt where available and then to a browser. Windows explains a missing WebView2 runtime. The fallback identifies a forced legacy renderer.
- Desktop downloads work and the window fits smaller screens. Device selectors keep keyboard focus during refresh. Action results are announced and focus remains visible in forced colors.
- Live updates work on IPv6 loopback, on older pages and with the port assigned by `--port 0`.
- Shutdown signals reach the app after a failed desktop launch. Safe close checks again for late work. A stalled update check or stuck tool no longer blocks unrelated stops.
- Closing refuses new jobs and cancels pending work. It waits for active writes, erases and CYD probes. Interrupting a write may prevent boot. An erase or RayHunter installation may already have changed the device.
- Automatic checks run at startup and daily when enabled. Alpha, beta and release-candidate builds recognize the final release. Invalid versions and incomplete release lists no longer produce a false “up to date” result.
- Older builds preserve newer or unreadable version records and warn when migration cannot run. Installer upgrades remove obsolete program files. Installation and removal ask you to close the app.
- Settings preserves custom baud rates and explains unusable folders. Drive scans, tool checks and Orbic requests wait for their panels. Hidden tools no longer open as the startup view.
- Damaged settings are set aside. First launch, Settings, Recon and RuView warn when a change lasts only until exit. Running `python -m build` in a checkout explains packaging instead of starting PyInstaller.

#### Flashing and files

- `/api/flash` checks the profile before disconnecting a port. Unavailable choices return 409 with a reason. Unproven jobs require explicit acknowledgement. Damaged profiles no longer hide unrelated builds.
- Chip checks distinguish port errors, missing tools and unknown chips. Backup and erase stop on an unknown chip. Backups can cover flash larger than 32 MiB.
- The backup list skips folders and incomplete copies. A replacement waits for both data and metadata. Restore checks SHA-256, chip and capacity and verifies the write.
- Local file lists tolerate simultaneous changes. Slow uploads retain their names. Abandoned reservations expire and stalled transfers time out. File errors include the operating system's reason.
- ESP checks reject empty, mismatched and oversized images, malformed boot records and conflicting or misaligned partitions, including newer ESP-IDF tables. A full erase waits for the build and tool checks.
- App updates protect the bootloader and partition table. Marauder labels distinguish C5 and Core2 for AWS builds. C5 and C6 require an existing installation. The release images lack a SHA-256 pin.
- Bootloader offsets match esptool for ESP32-H21, E22 and S31. No catalog build targets them. ESP8266 warnings and logs account for flash-size changes in boot images at address zero.
- Flash output handles non-ASCII paths, percent signs and terminal codes. It reports live progress, connection help and any required manual reset after native USB work on ESP32-S2 or S3.
- A flash result belongs to its job. A possible write triggers a warning in the card and desktop notification. Check the board before retrying. A cleanup failure names the folder without reversing a successful result.
- Windows retries temporary file conflicts. Failed replacements preserve the previous verified download where possible. Concurrent downloads share the storage limit and abandoned partial files no longer consume the allowance.
- Missing releases, malformed replies and disk errors no longer silently select older files. GitHub limits show when to retry. Incomplete downloads stop if less than 16 KiB arrives in a minute.
- Offline esptool flashes check build identity, hash and boot files without fetching a substitute. Firmware checks distinguish pinned and unknown versions from current releases and failed checks.
- Sniffle, Z-Stack, Mayhem, ButteRFly and RNode for nRF52840 resolve the selected release files. Ambiguous or unsuitable archives fail before writing. The SONOFF CC2652P model is ZBDongle-P.
- Firmware explains why RaspyJack and Kali Linux ARM have no single downloadable image here. The qFlipper check distinguishes a missing CLI from a missing application. Only Windows offers to fetch it.
- UF2 checks the selected archive member and recognizes mixed-case `INFO_UF2.TXT`. It counts duplicate mount paths once and rejects a drive with multiple matching files.
- Orbic prevents overlapping installs, rejects oversized RayHunter downloads and malformed hashes and protects files during extraction. Manual installs use separate temporary files with Unix line endings.
- Flash tools that cannot start report no write. After five silent minutes for esptool or ten for other flash tools, the app requests a stop and checks remaining output. Health distinguishes active work from a port a tool may still hold.
- Cancellation reaches tools started between steps and their child processes. Incomplete runs report uncertainty and name temporary files left behind.

#### Devices and results

- Identify checks firmware replies before changing a board's identity. It avoids duplicate Flipper probes, reports the actual DTR state and opens the command line on a recognized reply or manual selection.
- Marauder keeps station associations, incomplete names and screenless Bluetooth reports with the right scan. Probe and disconnect frames no longer appear as access points. Network names alone no longer create captures.
- GhostESP keeps the last access point and later security details. It checks complete sequences for stations and handshakes and ignores echoes. Filtering detector names can still miss a genuine row immediately afterward.
- BW16 replaces stale names, times and row numbers in Targets and CSV. It flags overlapping or malformed lists and retains the latest 256 names.
- Flock-You reports a camera once per valid address. Flipper chat stays in Terminal without creating targets. No connected-board parser currently supplies RFID targets.
- Flipper and Bruce identify controls that require a saved key or signal. Flipper's lab-only SubGHz Test Signal transmits a fixed signal. It does not replay a recording.
- The LxveOS parser recognizes colored and plain replies, ignores empty capture names and distinguishes intact scan rows from board events. Interrupted rows can still mislead it. Relayed lines retain their leading spaces.
- GPS rejects bad checksums. A valid checksum does not establish the sender. Sensing lists rejected readings separately.
- Meshtastic status explains incomplete setup and handles custom radio settings. Malformed peer fields no longer break the list. A removed local message stays separate from traffic elsewhere on the mesh.
- Clearing memory history invalidates old BLE cursors. Counts distinguish manual removals from reports displaced at capacity. WiGLE replies display punctuation literally.
- Console, Terminal and Broadcast distinguish zero bytes sent from an uncertain write. Macros stop at an uncertain step and list unsent steps. Check the board before retrying.

#### Recon and captures

- Recon keeps partial Nmap results after cancellation or a late exit. It reports unreadable exit status, unconfirmed starts and board job IDs. Each board write has a separate outcome.
- Recon retries failed saves and keeps unsaved scans in start order for export, removal or another save. At eight unsaved scans it refuses more work. Unsaved results can be lost at exit.
- Full surveys keep recent sightings and count displaced entries. Inferred links remain separate from confirmed device information.
- Capture imports handle Prism headers, older results and encoded passwords. Damaged records are skipped or marked unreadable. Non-text keys remain available locally as hexadecimal bytes.
- Concurrent saves preserve distinct recovered keys and their original network names. Capture removal also removes saved alternatives. Save failures appear in `/api/captures`.
- Deleted captures cannot start jobs. The page explains unavailable inputs and incompatible tools. Failed starts release the job and clean up temporary files.

#### Records and diagnostics

- Diagnostics keeps collecting after logging changes. Activity Log preserves complete entries after interrupted rotation or torn lines and marks breaks it cannot link.
- The log combines missed counts across restarts and app copies. It distinguishes unknown totals from unconfirmed writes and shows unread or unchecked records until a successful refresh.
- Clearing and removing the oldest file reject stale requests. Empty or damaged files no longer block removal. The card reports partial clears, leftover copies and missing clear records.
- A password typed straight after its flag with an equals sign, as in `join -a 0 -p=<password>`, is now left out of the activity log, the audit records, the log file and a survey's output, as `join -a 0 -p=[removed]`. Every word that was left out with a password is now also left out wherever the same word stands in that command or in another line of the same run, in any case and with or without quotes or spaces around it: a network name used as its own password, each word of a password that has a space in it, and a second password later in the same command. Such a word is shown as `[removed]` also where it was only an index, a name or a word of another command. The name of a command the app knows to take a password is kept. While a macro is recorded, a password typed in one step is also left out of the log record of a later step. A record that is written one line at a time, such as the record of a typed command, the echo and log line of a routed one, and a survey's output, is still cleaned by that line alone, so a network name typed in one command is shown even when it was the password of another. A password joined to its flag with a colon, and a password inside a longer word, are still shown. A diagnostics report already left out the first and still shows a word that is the same as the password. The board gets every command as typed.

### Security

#### Sign-in and recovery

- Settings → Access Gate manages passwords, physical keys, policies and recovery codes on a local-only server. Changes require fresh proof. An inserted key can unlock automatically when policy allows.
- The web login has a separate lockout that survives restarts. Local password changes and resets require the current password, revoke other sessions and disconnect sockets. Desktop children no longer inherit the web password.
- Remote Access reveals a generated password only on a qualifying local request. Trusted proxies disable requests reserved for this computer. The optional host shell remains local and off by default.
- Use this computer for backups, restores, firmware imports, SD and OS writes, UF2 drive selection, upload setup and new upload jobs. The older WiGLE CSV route and upload retries still accept signed-in network requests.
- Only a local request can read recovered keys, enter custom Recon commands or download original Nmap XML. XML can contain passwords. Protect exported files.
- Windows accepts external key drives reported as fixed outside the system and app-data volumes. A key left connected offers no proof of possession. Unusable key locations and foreign keys are rejected.
- Vault and container changes share a lock. Damaged gate files, malformed keys and invalid headers prevent startup. Clock changes cannot extend a lockout indefinitely. A failed command-line change returns an error.
- Interrupted password and key changes retain vault access. The app checks what reached disk after a save error and repairs older missing entries on unlock.
- With `both`, the vault needs the password and physical key together or a recovery code. Conversion requires a confirmed recovery code. Losing either factor without recovery can lose the vault permanently.
- Older vaults can still open with either factor until conversion. Status identifies outstanding access. Copies made before conversion can still open with one factor. The app checks remaining access before removing a factor.
- Replacing one factor under `both` needs the other. Recovery can establish a new password alone. The old recovery code remains valid until its replacement is confirmed or used.
- Removing a code from the gate alone can leave it usable on the vault file. The app reports unfinished removal and retries at the next password or key unlock.
- `--recover-gate` rebuilds damaged settings with proof that opens the vault. Unreadable data needs a matching header and data backup. Clearing the gate keeps the vault under account permissions alone.
- Optional duress wipe destroys the app's keys after a chosen threshold of at least three consecutive wrong secrets. A missing key alone does not count. Logs and other plaintext files remain. The app stays closed until recovery or a fresh start with `--reset-after-wipe` or the packaged dialog.

#### Board safety

- The server rechecks dangerous commands across entry points. Rules require current identification and check consent after substituting values. Automatic commands can still act on misleading observations.
- Target confirmations apply once to the same question. The app checks the board and target again, warns when other clients could be affected and records partial or uncertain writes. A nearby device can still supply a false row.
- Marauder checks numbered selections without blocking a stop. Contradictory or incomplete replies halt the action. BW16 separates reported names from warnings and distinguishes hidden names from unreadable ones.
- Macros reject missing values and incomplete recordings. They check the actual firmware after substitution and stop if another board replaces it. Recorded steps can contain passwords even when the log masks them.
- Safety indicators distinguish ARMED, SAFE and NOT SURE. LxveOS status follows board replies and expires stale codes and armed reports. Suspicious or relayed telemetry alone cannot establish authorization.
- Warnings about a possible transmission survive reconnection and flag possible changes of board. Removing a warning is recorded. Restarting forgets these warnings. Verify the equipment directly.
- A possible board password request holds writes, including stops. A locked board blocks a plain broadcast. STOP ALL still tries other eligible boards, skips relays and unidentified boards and cannot confirm that a Flipper stopped. Disconnect power if necessary.
- An erase question receives no password. An unanswered unlock remains visible across refresh or reconnect. A write may already have counted, particularly with older relays. Check the board before retrying.
- Mission previews send nothing. Dangerous mission steps and automatic rules require arming. A stop no longer asks for attack confirmation.

#### Files and privacy

- The plaintext activity log retains up to three older 4 MiB files and the current one. When full it counts missed records without deleting old files. Clearing or removing the oldest archive needs local access and fresh proof when a gate is set.
- The log records gate changes, failed proofs and wipes. Repeated refusals and terminal keystrokes are counted. Failed logins omit incorrect usernames. Earlier records can still contain passwords.
- Request logs omit addresses, queries and session tokens. Successful requests appear only at debug level. Activity Log, Cross-Comm and macro progress hide recognized secrets across related lines. Board echoes can still reveal them.
- Diagnostics masks more device readings, multiline secrets, signed queries and personal paths. Board errors keep private paths in the local log. Review any report before sharing it.
- Windows restricts gate files and the data folder to the account and SYSTEM. Wipes and macro removal avoid links and shared files and report incomplete destruction.
- Downloads reject unsafe names, protect files in use and check available release hashes before replacement. GitHub credentials stay with the API. RayHunter checks its release checksum file before downloading the archive.
- OS signature verification requires a successful GPG result with the pinned key. Invalid, revoked or expired keys or signatures block the image. A permitted checksum fallback does not verify a signature.
- Capture saves protect recovered keys without changing existing folder permissions. Board-reported paths remain labels. Temporary files stay inside the app's folder.
- The workspace treats external names as text and restricts form submissions. Native dialogs and notifications display untrusted text literally. The Qt window limits external links to HTTP and HTTPS.

## [2.0.1] (2026-09-04)

This patch fixes connection and validation issues in 2.0.0. It keeps all existing features and adds the ones listed below.

### Workspace and installation updates
- Keep the firmware catalog and flash output in separate scroll areas, with a readable status row on short screens. The Cross-Comm target list can be collapsed.
- Bundle the Linux QtWebEngine renderer and its Qt/XCB dependencies. Builds now check bundled library compatibility and run the frozen chooser and interface before upload. Linux x64 targets glibc 2.35; ARM64 targets glibc 2.39.
- Choose browser mode before opening Qt when Linux has no graphical display configured.
- Preserve the previous bundled-tool installation if replacement fails or is interrupted, and retain a successful outcome if the final progress callback fails.
- Include required runtime resources in Python distributions and check optional setup dependencies before configuration prompts.
- Invalidate existing web sessions when the password changes. Report transport refusals accurately and check expanded macro commands before sending them.
- Protect Windows installer layouts from standalone binary replacement. Dismissing an update-failure notice preserves staged files. Automatic installer upgrades remain in development.
- Clarify that the Map survey controls are not implemented in the shared desktop/browser view yet, and that CSV upload sends an existing survey to WiGLE.
- A flash reads esptool's own complete write and hash lines for verification. An ESP32-S2 or S3 write that ends with exit 1 at the USB reset step counts as complete only after esptool said it wrote and verified the image.
- A Realtek flash says the bundle was verified only after ImageTool prints its bundle checksum line and final `done.` line. If those lines are missing, the app cannot tell what is on the board.
- A restore writes the same private copy of the backup that it checked against the recorded SHA-256, even if the stored backup changes while the board is read.
- If a flash tool starts and then fails, the workspace reports the error and warns that the board's contents are unknown. Canceled jobs keep their previous result and message.
- If the app temporarily can't move an unreadable settings file, it keeps your changes in memory. Once it can move or read the file, the next save writes those changes and preserves any settings it can read.

### Added
- **Flipper Zero: qFlipper is now provisioned and driven by CC.** The Device dashboard has a Flipper card
  that installs the official qFlipper on demand on Windows (downloaded + SHA-256 verified into CC's tools folder — not
  bundled into the installer) and runs its headless `qFlipper-cli` for firmware and device management
  (update / backup / restore / erase / wipe). Live serial control (SubGHz / NFC / RFID / IR / GPIO) already
  works under Operate & Terminal.
- **Antenna length calculator has a UI.** Operate ▸ Antenna turns a frequency into the wavelength and cut
  lengths (full / 5⁄8 / half / quarter / eighth), metric and imperial, with a velocity-factor field for real
  wire or coax. The math backend and `/api/antenna` already existed; this surfaces them.
- **Set the web password from the app.** Settings ▸ Remote Access has a password field — pick your own, it's
  hashed (scrypt) and saved owner-only, and it's used every time. No more `CC_WEB_PASS` environment variable.
  A saved password wins over the env var and the one-time password; Reset forgets it and reverts.
- **Orbic RC400L / rayhunter, the modern way.** CC now installs rayhunter over the network (the official
  installer, provisioned + SHA-256 verified like qFlipper) instead of the old ADB push, shows whether the
  daemon is up (via its :8080 API), and warns when another network shares the Orbic's 192.168.1.x subnet and
  would send the installer to the wrong device. A Device card handles install + status; it's honest that a
  deactivated SIM is needed for actual capture and that rayhunter runs headless.
- **README dashboard screenshot.** The README now opens with a screenshot of the app so you can see what
  you're getting before downloading.

### Fixed
- **First device connect no longer loses the selection.** With no devices connected, clicking a board and then
  Connect could drop the chosen device before the connection opened; the selection is now preserved through the
  first connect so Connect reaches the right port.
- **Serial output keeps flowing across a fast disconnect/reconnect.** Live serial delivery now follows the
  device-manager connection lifecycle instead of the specific connection object captured when the client
  subscribed. A reconnect that replaces the connection object between polls — where the frontend never observes a
  "disconnected" sample — now re-binds delivery on the managed open, and the subscribe path resolves and binds the
  connection under a single lock so a reconnect racing a subscribe can no longer pin delivery to a replaced
  object. Repeated replacements do not duplicate output, and one port's output never appears under another.
- **Rayhunter report validation.** Malformed report payloads (missing version, missing events, scalar events, or
  a non-list analyzers field) are now reported as incomplete rather than parsed into a broken state; valid empty
  slots remain accepted.
- **Bring-your-own wordlist is revalidated.** A selected BYO wordlist file that is missing or removed is caught
  with an explicit warning instead of silently proceeding.
- **Flash baud "Auto" default.** The web flash flow exposes an Auto option and saves `flash_baud` as null by
  default, honoring an explicit override and the backup-baud argument when set.
- **Flipper flashing was broken.** The old path shelled `qFlipper --install <package>`, but the qFlipper GUI
  has no `--install` flag — it opened the window and flashed nothing. CC now uses `qFlipper-cli` on the
  extracted firmware, and says plainly when a custom-firmware install is core-only (SD resources need the app
  or the on-device updater).
- **adb is found in CC's own tools folder** (and via `CC_ADB`), so a provisioned/hand-dropped platform-tools
  is picked up the same way the crack tools and qFlipper are — not only the Android SDK path.

### Verified
- **Marauder covers every board.** Cross-checked all 26 release builds against Marauder's own authoritative
  installer manifest: every variant (including all four CYD panels — 2.8", 2.8" 2-USB, 2.4" Guition, 3.5") is
  offered, labeled, and mapped to the correct chip.

## [2.0.0] (2026-09-02)

2.0.0 is the first stable release of the single-window interface and the first update offered to everyone on 1.8.0. See `[2.0.0-beta]` below for the earlier changes.

### Fixes in the September 3 rebuild (2026-09-03)
Hardware tests and two rounds of security review found the issues below. The first review covered the project as a whole. The second checked individual firmware builds and features. The rebuilt 2.0.0 binaries include these fixes.
- **A board already flashed with firmware now shows it on connect.** The web/Normal GUI opened the serial port
  but never ran the detection probe, so a CYD running Marauder read as "no firmware." It now probes on connect.
- **The web password is discoverable.** Settings ▸ Remote Access shows the username, LAN URL, and the generated
  one-time password (only on a local/loopback session — never over the network), for opening the UI from a phone.
- **Flash feedback is real now.** The socket connection was dropping right after it opened (a WebSocket-upgrade
  issue in threading mode), so flash progress, the result line, and live serial silently never arrived — a flash
  looked like "nothing happened." Pinned to long-polling. The Firmware tab also gained a phase status line, a
  live percent, an explicit ✔/✖ result, a prominent hold-BOOT callout when a board won't connect, and a watchdog.
- **The safety consent gate no longer has a hole.** The web broadcast / macro / auto-rule gates classified the
  command string only, so ~65 offensive verbs whose danger is metadata-only (a couple of them illegal-tx) could
  fan out or auto-fire without the authorized-use confirm. All three gates are now firmware-aware.
- **Firmware profiles — wrong-chip and wrong-asset fixes** (each grounded against live upstream):
  ESP32-DIV was flashing its classic-ESP32 cyd/v1 boards as ESP32-S3 (a brick path) — now chip-correct;
  three Marauder C5 boards (t_dongle_c5 / pancake / v8) were mis-mapped to classic ESP32; Flipper (Momentum /
  Unleashed / RogueMaster) was installing the SDK/scripts package instead of the firmware; Meshtastic dropped
  four phantom boards that failed on select; MeshCore + CatSniffer version bumps.
- **Hunt** — the Wi-Fi Encryption column (and the "Open" count) are live again, and web tail/follower detection
  now actually observes devices across time windows.
- **UI polish** — the firmware picker is grouped into collapsible categories with search, and the Dashboard's
  serial terminal is collapsible so it stops forcing constant scrolling.

### Fixed
- **"Installs but won't launch" on machines without the WebView2 runtime.** The Normal GUI opens a native
  window through the system webview (WebView2 on Windows); when that runtime is missing the window couldn't
  open and the packaged (windowed) build exited with no window and no message. It now falls back to opening
  the same UI in your default browser — auto-authenticated, no password — so the app always lands somewhere
  usable. For the native window on Windows, install WebView2:
  https://developer.microsoft.com/microsoft-edge/webview2/

### Added
- **OUI vendor shown in the Wi-Fi and all-targets tables** (HUNT). Every discovered AP/client/BLE target is
  already enriched with its OUI→vendor on ingest; now the Wi-Fi and Targets tables surface that vendor column
  (the BLE table already did), so you can read "Espressif / Apple / …" next to a BSSID without a lookup. Uses the
  bundled OUI table; unknown/randomized MACs show "—" (never a fabricated vendor).
- **Antenna length calculator** — `--antenna <freq>` (e.g. `433`, `433MHz`, `2.4GHz`) prints the free-space
  wavelength and the full / 5-8 / half / quarter / eighth element lengths in cm, in, mm, and m, with a
  best-effort band label and an optional `--antenna-vf` velocity factor (1.0 free-space, ~0.95 real wire,
  a coax's VF for a stub). Also a GET `/api/antenna?freq=&vf=` route so a GUI card can reach it later. Pure
  math (`src/core/antenna_calc.py`), no device I/O, transmits nothing; 23 tests pinned to the 433 MHz worked
  example (69.2 cm / 17.3 cm quarter-wave). Rough-in — the GUI surface comes once the layout is decided.
- **Wardrive: upload a saved WiGLE CSV from the reform UI** — MAP▸Wardrive now has an "Upload saved CSV" action
  that hands an already-exported WigleWifi CSV to WiGLE through the existing `wardrive_upload` core
  (`POST /api/wardrive/upload`, auth + CSRF gated). Credential-gated: nothing is sent until a WiGLE token is
  set in Settings, and the target is the one fixed HTTPS endpoint (no user-supplied URL). The desktop shell's
  file picker gets a `wardrive` CSV filter. Starting a live survey still needs a connected GPS device, so those
  buttons stay honestly gated — only uploading an existing CSV is device-independent and now wired.
- **Wardrive export to KML, GPX & GeoJSON** — `--wardrive-kml <csv>` / `--wardrive-gpx <csv>` /
  `--wardrive-geojson <csv>` convert a WiGLE wardrive CSV to KML (Google Earth), GPX 1.1 waypoints, or a
  GeoJSON FeatureCollection on stdout (one feature per network at its strongest-RSSI position). Pure
  serializers (`wigle_csv_to_kml` / `wigle_csv_to_gpx` / `wigle_csv_to_geojson`) built on the existing
  header-aware WiGLE reader, so 1.4/1.6/Kismet CSVs all work. The attacker-controlled SSID/BSSID are
  XML-escaped + XML-1.0-illegal control chars stripped for KML/GPX (json escaping for GeoJSON), so the
  output always parses. Read-only; transmits nothing.
- **POSEIDON flash profile** (`GeneralDussDuss/poseidon`) — keyboard-first pentest firmware for the M5Stack
  Cardputer-Advance (ESP32-S3). Tracks the latest upstream release and flashes the `poseidon-factory.bin`
  merged image at `0x0` (the same offset the project's own web installer uses); the `poseidon-launcher.bin`
  app-slot variant is intentionally not selected. The v0.6.8 factory image is SHA-256-pinned. Labeled
  `illegal-tx` (it ships a 2.4GHz CW/broadband + sub-GHz jammer among its features) per the same convention
  as the other jammer-bearing profiles — flash-and-study for an authorized lab; CC authors no TX. Brings the
  bundled profile count to **51**.

- **M5Launcher flash profile** (`bmorcelli/Launcher`, formerly M5Stick-Launcher) — the multi-board firmware
  launcher / SD app-loader that boots Marauder, Bruce, and any `.bin` from an SD card. Tracks the latest
  upstream release (v2.8.0 ships ~70 per-board images) and flashes the matching `Launcher-<board>.bin` merged
  image at `0x0`; the chip family is derived from the board name and esptool auto-detects at flash. Covers the
  M5Stack Cardputer/CoreS3/StickC family, the Cheap Yellow Display fleet, and many LilyGo boards across
  ESP32 / S3 / C5 / C6. Labeled non-dangerous — the launcher authors no TX; whatever firmware you load onto it
  carries its own profile + danger label. Brings the bundled profile count to **52**. (Requested: "add the
  ability to flash 'launcher' by bmorcelli"; also on ESP Terminator's supported list.)

- **Flock map: Follow GPS.** The ALPR-camera map can now center on a connected device's live GPS instead of a
  typed bounding box. Toggle **Follow GPS** and it loads only a small window (~1 km) around you, drops a "you"
  marker, and recenters as you move. Heavily optimized: it re-fetches from OpenStreetMap only after you've moved
  ~800 m (hysteresis), keeps a small cache of recent windows, and **evicts (sleeps) any area you've moved away
  from** so memory stays bounded. New `/api/gps` serves the live fix from a `GpsTracker` fed by every
  connection's NMEA stream (read-only; drives no device, transmits nothing). The manual bbox still works when not
  following. (`GpsTracker` + endpoint + classifier are unit-tested; the live follow needs a GPS-equipped board.)
- **Flasher picker: search + category grouping.** The DEVICE ▸ Firmware list used to be one long
  ~50-row scroll. It now has a **live search box** and a **category dropdown** (Wi-Fi/BLE multitools,
  Wardriving, Mesh/LoRa, Sub-GHz/RF & SDR, Detectors, Pwnagotchi, Flipper Zero, Launchers & OS,
  Offensive/lab-only), and the rows are grouped by category. Presentation only — the classifier keys off
  the display name and never changes which binary flashes; the `/api/flash` + `/api/variants` contracts
  are untouched.
- **BFFB (Flipper Zero expansion) support** — the Marauder profile now lists the **BFFB** as its own ESP32-C5
  board ("BFFB (Flipper Zero expansion, Dev Board Pro)"), so it flashes with one pick and the correct C5
  `0x2000` offsets. New **[docs/BFFB.md](docs/BFFB.md)** guide (grounded in the koko wiki) covers the board's
  radios (dual CC1101 400/900 MHz, Ebyte NRF24, onboard GPS), flashing via CC, the Flipper WiFi Marauder app
  path, and an honest split of what CC drives over USB serial (Wi-Fi/BLE/GPS) vs. what the Flipper drives over
  GPIO (the CC1101/NRF sub-GHz side).
- **Marauder v1.15.x maintenance commands** — the Operate command palette now exposes the four device-local
  verbs added since v1.14.0: `protocolinfo` (query the firmware's machine-protocol + backup capabilities),
  `backupspiffs`, `backupstatus`, and `restorespiffs` (restore the device SPIFFS from an SD backup; the device
  reboots on success). All SAFE — device-local filesystem/info, no RF — grounded against the real
  `CommandLine.cpp` at tag v1.15.1. Closes the v1.14.0→v1.15.1 Marauder command gap (the rest was already covered).

### Changed
- **Ace Purple.** The new interface uses **purple as the primary
  action color** (buttons, active/selected states, titles), the neutrals carry a purple bias, and green is
  reserved for the live / SAFE / ok signal. The old neutral blue-grays are gone; every color now flows from
  the `:root` tokens in `reform.css`. Owner-picked from a five-way palette comparison. (No acid green — the
  `test_no_acid_green` guard still holds.)
- **ESP32 Dual-Band Wardriver profile updated v2.3.0 → v2.3.2** (`justcallmekoko/ESP32DualBandWardriver`,
  2026-08-19 release). The app image (`c5_wardriver_v2_3_2_20260819_c5_devkit.bin`) is re-pinned to its real,
  freshly-downloaded SHA-256 (`12a4ec28…`); the ESP32-C5 bootloader (`0x2000`) and partition table (`0x8000`)
  are byte-identical to v2.3.0 and keep their existing pinned digests. Offsets cross-checked against the
  release's own `firmware-manifest.json` (sourceCommit `35b3c1b3`). Still passive receive-only — CC flashes
  the upstream release and adds no capability. Profile count unchanged (**51** — this was already a bundled
  profile, not a new one).

### Security
- **`safety.py` `worst_of()` now fails closed.** An unrecognised danger label ranks above every known level
  (`_SEVERITY.get(lvl, len(_SEVERITY))`) instead of defaulting to `0`/SAFE, so a mislabeled or future danger
  class is treated as most-severe and still hits the consent gate. Matches `should_confirm`; regression test added.

## [2.0.0-beta] (2026-08-08)

### Fixed
- **The packaged app opens the new interface.** The old launcher offered qt, tk, tui
  and web, with PyQt labeled "Full GUI". Packaged releases lacked QtWebEngine and
  Flask, so `--ui qtweb` couldn't run. The package now includes QtWebEngine
  (Chromium), Flask and SocketIO. Full GUI opens `qtweb` by default.
- The launcher offers Full GUI (the new default), Classic (PyQt) and Web Remote.
  Lightweight (Tkinter) and Terminal (Textual) were removed from the picker.
- **Crack Lab engine install works offline.** The reform installer only did a network download (the vendor host
  is unreliable) and ignored the encrypted pack CC ships precisely because Defender deletes the raw binary at
  rest. It now enables the bundled pack offline and offers a one-click Defender folder exclusion, matching the
  Classic GUI's design path.
- SAFE indicator and top bar polished — the SAFE pill matches the neighboring control heights and rounding (with
  an armed/red state), and a divider separates the brand from the breadcrumb.

### Added
- **QWebChannel native file bridge (desktop shell).** The `--ui qtweb` window exposes real OS file dialogs to
  the web UI (`window.ccbridge.pick`), so wordlist/firmware/OS-image selection uses a true absolute path instead
  of the browser `<input type=file>` fakepath; the browser build falls back to manual entry unchanged.
- **System tray + desktop notifications (desktop shell).** A guarded tray icon (Show/Quit) and native notices
  for finished ops — flash complete, key recovered, macro finished (browser build uses the web Notifications
  API); the recovered password is never put in a notice, only the network name.
- **Wi-Fi Sense surface (HUNT ▸ Sense).** A live occupancy/motion readout backed by `GET /api/sensing`: a
  `csi-sensor` protocol parses a sensing node's verdict lines into a per-node presence/motion rollup
  (`SensingModel`), read-only and passive — presence + motion only (the PROVEN tier), never a camera, never a
  scan target. End-to-end host chain; live CSI needs the node hardware.
- **Captured-Handshakes CSV export** (`GET /api/captures/export`) — display fields only; the recovered
  password, pcap path, and hashline are never written into the portable file.
- **Reform web UI — the whole app rebuilt as a single-frame SPA rendered in a native PyQt/QtWebEngine desktop
  shell (`--ui qtweb`).** A 6-rail workspace (Device / Hunt / Operate / Crack / Map / Terminal / Settings) that
  lands on Device with no nav bounce-pad, live-hydrated from CC's own hardened Flask + Socket.IO core over
  loopback (a one-time `/desktop-auth` bootstrap token → clean URL, so the browser never carries credentials in
  the address). The bottom terminal echoes activity with a send-target selector.
- **CRACK Lab — end-to-end offline WPA/WPA2 key recovery.** Engine detection + one-click accelerator install
  (aircrack-ng on Windows), wordlist management (bundled offline core + on-demand catalog download + bring-your-
  own), a live Captured-Handshakes table fed from the shared CaptureStore, and a **consent-gated native
  dictionary run** streamed line-by-line to a live log that marks the capture cracked in place on a hit.
  Dictionary-only; the per-run authorized-use consent is re-checked server-side, never bypassed.
- **Host-shell TERMINAL tab — a console onto the machine CC runs on (opt-in, loopback-only).** A "Local (host
  shell)" terminal gated fail-closed: OFF unless `CC_WEB_HOST_SHELL=1`, **refused whenever the server is
  LAN-exposed**, behind the auth gate — the socket handlers don't exist at all unless enabled.
- **Mesh node management** — provision / rotate / deprovision / attach / detach for provisioned LxveNode
  entries; node keys are never rendered (server-redacted), and rotate + deprovision are two-click confirm.
- **Cross-Comm live surfaces** — a live target-pool event stream, pool Clear / Refresh + Targets CSV export,
  and **consent-gated auto-routing Rules** (offensive rules refused without consent and forced to land disabled).
- **Tail Detect** — live follower / persistence tracking off the shared bus, awareness-only (flags a device
  that keeps reappearing; never confirms a follower and never acts).
- **Software-OS tab** — a live OS-image catalog + removable-drive detection; the destructive flash is
  owner-gated by design (a host-CLI hand-off, `cyber-controller --flash-os …`, not a web action).
- **OPERATE — Broadcast fan-out + categorized commands.** Send one verb to every connected device at once
  (each device runs its OWN firmware's native verb; STOP-ALL always available), **doubly gated when the verb
  is offensive**. The quick-command grid is grouped into Scanning / Attack / Network buckets.
- **Live Settings + version/update surfaces.** `GET/POST /api/settings` reads and writes operator settings
  against the real settings store (the WiGLE token is exposed as a boolean over the wire — its value is never
  echoed), plus `GET /api/version` and `POST /api/updates/check` — all behind auth + CSRF.
- **Wi-Fi CSI sensing node firmware — experimental (compile-validated, not yet HW-validated).**
  `firmware/node/node.ino` now does real ESP32 Wi-Fi CSI presence/motion and emits a sealed
  `csi presence/motion/conf` verdict matching `src/core/sensing.py` (occupancy/motion, **not a camera** — no
  pixels). Compiled against esp32:esp32@2.0.11; not yet validated on the full node→relay→host chain, so it
  ships behind the capability gate and is labeled experimental.
- **Kismet `.kismet` (SQLite) wardrive import — HW-unverified.** A stdlib-only reader
  (`wardrive_import.kismet_db_to_points`) parses Kismet's native `.kismet` log — the `devices` table,
  one AP per row, opened read-only and streamed so a multi-GB log never loads whole — into the same map
  points the WiGLE/`.netxml` importers produce, handling the v4→v5 coordinate-encoding drift
  (degrees×100000 int → REAL doubles) and the device-JSON SSID nesting. Accepts every AP-type network
  (`Wi-Fi AP` / `Wi-Fi WDS AP` / `Wi-Fi Ad-Hoc`, grounded vs `kismet/phy_80211.cc` — an exact
  `== "Wi-Fi AP"` match had silently dropped WDS + Ad-Hoc APs that other formats emit). Grounded on the
  documented kismetdb schema + a synthetic fixture; flagged `KISMET_READER_HW_VERIFIED = False` until a real
  GPS-tagged capture confirms the decode + SSID key paths. The Flock-map file-import UI now routes a
  `.kismet` to it — `load_wardrive_log` sniffs the 16-byte SQLite header magic (pure `_is_sqlite_db`) and
  calls `kismet_db_to_points` by path, while a text WiGLE CSV / `.netxml` still rides the `wardrive_points`
  dispatcher; the file dialog accepts `*.kismet`. Both paths return the same points → same render.
  The dialog also lists `*.log` — koko's real ESP32 Marauder writes its WigleWifi-1.4 output to
  `wardrive_N.log` (grounded vs the firmware), and the content-sniff import handles it identically.
- **ESP32-DIV native SD-log import (`wardrive_import.div_native_to_points`).** Grounded vs the real
  cifertech/ESP32-DIV firmware: the file a user pulls off the SD card is DIV's OWN CSV
  (`epoch_ms,utc,date,lat,lon,…,ssid,bssid,…`, `gps.cpp:3447`), **not** WiGLE — DIV's WiGLE file is a
  transient `SD.remove`'d upload temp. The WiGLE reader dropped 100% of it (field 0 is a numeric epoch,
  not a MAC) → "No mappable points". `wardrive_points` now content-sniffs the `epoch_ms` header (the same
  key the firmware uses) and routes to a tolerant, header-name-based native reader (same in-range /
  non-Null-Island / valid-BSSID / dedupe guards as the WiGLE + Kismet readers). 7 tests.
- **Wi-Fi CSI sensing — core logic (`src/core/sensing.py`), no hardware.** The planned Sense feature
  uses `SENSING_TIERS` to describe what commodity Wi-Fi CSI
  can (PROVEN: presence/motion), might in-domain (EXPERIMENTAL: zone/breathing/people-count/gesture), and
  physically **cannot** (NOT_SUPPORTED: imaging/pose/through-wall/gait-ID/metric-tracking) do — so the UI can
  label every capability truthfully and hard-refuse the impossible ones (`is_supported` fails closed on an
  unknown key). Plus the compact node-verdict schema + tolerant parser (`csi presence=1 motion=0.42 conf=…`)
  and the `verdict_fits_nodelink` ≤219 B assertion (a node emits only the verdict, never raw CSI — it can't
  ride the sealed NodeLink frame). Pure + Qt-free, 12 tests; not wired into any UI yet. Occupancy/motion
  SENSING, **not a camera** — no pixels, no images of people.

### Changed
- **Version → 2.0.0-beta** — the 2.0 feature beta. (2.0 was reserved for the features + GUI overhaul; the
  reform SPA + CRACK Lab + the wired surfaces above are those features. `beta` = work continues toward 2.0 final.)
- **Settings** now reads the live access-gate status and writes operator settings back to the real store
  (was a read-only/placeholder surface).

### Removed
- **Firmware pop-outs (Device View skins + Cardputer Remote).** Removed the
  `Tools → Device View (skin)` and `Tools → Cardputer Remote` pop-out windows + their per-firmware skin
  palettes (`device_view.py`, `cardputer_remote.py`, `skins/*.json`, the two menu handlers, `_SKIN_PROTOCOL`
  + `_device_view_send`). They were a redundant, skin-only reconstruction of a firmware's on-board menu whose
  entire operator capability already lives — and better — in the **Operate console** (a firmware-adaptive
  command grid behind the two-factor arm gate + the guarded send) and the **Devices terminal** (free-text +
  command palette): every curated command was already in the protocol catalogs, so no command reach is lost,
  only the redundant skin chrome. The shared Qt-free menu model (`src/core/device_menus.py`) and the web/tk
  Device Views stay. `safety.py` untouched. Reversible in a single commit if the skin surface is ever wanted.

### Fixed
- **The map's "Wi-Fi APs" layer no longer plots BLE/BT/cellular rows.** A WiGLE wardrive also logs BLE,
  Bluetooth, and cellular sightings (the CSV `Type` column); those were plotting as green Wi-Fi-AP dots.
  `wigle_csv_to_points` now drops an explicit non-Wi-Fi `Type` (keeping `WIFI` and an empty/unknown Type,
  so a Type-less or older CSV still plots) — matching the kismet reader's Wi-Fi-AP filter, so both agree
  on the layer. The kismet reader also now accepts `Wi-Fi WDS AP` + `Wi-Fi Ad-Hoc` (real 802.11 APs a
  strict `Wi-Fi AP` match had dropped).
- **Marauder "capture handshakes" did the wrong operation** (grounded against JustCallMeKoko's real ESP32
  Marauder v1.14.1 source). The `CAPTURE_HANDSHAKES` broadcast verb routed to `sniffpwn` — his
  Pwnagotchi-*beacon* monitor, not a handshake capture — so a broadcast "capture handshakes" caught
  nothing. It now routes to `sniffpmkid` (his PMKID-from-EAPOL capture), matching the intent our own
  Targets "Sniff PMKID" action already used. Also added the missing `gpstracker -c <start|stop>` GPS verb,
  and the WiGLE writer now emits a real `AccuracyMeters` (2.5 × the parsed HDOP, the WiGLE convention
  Marauder itself uses) instead of a hardcoded `0`.
- **GhostESP catalog grounded against the real firmware** (GhostESP-Revival/GhostESP + docs.ghostesp.net).
  Restored real `capture` modes the catalog had wrongly denied — `capture -ble`, `capture -wiresharkble`,
  and `capture -skimmer` (a stale comment had claimed GhostESP does no skimmer detection; it does) — and
  added the confirmed `attack -c` (Channel Switch Announcement) and `attack -g <ssid> <password>` (GTK)
  offensive verbs (both independently gated lab-only by `safety.py`, unchanged). Fixed the WiGLE credential
  verb to `wigle API <name>:<token>` — the real subcommand is case-sensitive (`API`) and takes
  `APIName:APIToken`, so the old lowercase `wigle api <token>` would have failed on a real board.
- **GhostESP auto-detection on real silicon (HIL-surfaced).** `match_firmware` returned `None` for a live
  GhostESP board — it matched on a version banner the firmware doesn't print — so CC failed to identify a
  connected GhostESP. Added a command-fingerprint fallback grounded on the real "Ghost ESP Command
  Categories:" banner and confirmed end-to-end on hardware.
- **Reform honesty pass.** Wired the topbar "Pop out (detach)" control + `#view` deep-linking; corrected stale
  "design preview" labels that understated now-wired surfaces; added SETTINGS to the live rail hint.

### Security
- **CSV formula-injection neutralized in exports (red-team finding).** An attacker-controlled SSID like
  `=HYPERLINK(...)` written raw into the captures/targets CSV would execute when opened in a spreadsheet;
  every string cell now routes through the shared formula-safe `_csv_field` encoder (OWASP CSV Injection).
- **Auto-router rules gate hardened (red-team finding).** The rules gate trusted only `safety.classify()`,
  which returns empty for metadata-danger verbs (`subghz tx`, `evilportal`, `rfid emulate`, `startportal`, …),
  so an offensive auto-router rule could have landed **enabled** and auto-fired un-gated. The gate now unions
  with the same attack-prefix floor the macro gate uses, and a regression test covers it. `safety.py` untouched
  (the fix only strengthens gating).
- **App-wide CSRF regression guard** — a test that walks the live URL map and asserts every state-changing
  (POST) route rejects an authenticated-but-CSRF-less request.
- **Consent gating on offensive automation is enforced server-side.** Macro playback and auto-router rules
  require `consent: true` verified on the server (the UI checkbox only gates the button); an offensive macro is
  independently refused by the engine unless armed. The host shell and offensive verbs keep their gates.

## [1.9.0] (2026-08-01)

This stable release includes work first published under `2.0.0-beta`. I used the 2.0 label too early. I reserved it for the full feature set and the interface overhaul, in that order. Cyber Controller sends firmware CLI commands over the serial connection. It never constructs radio frames.

### Added
- **`OpPanel` (`src/ui/qt/op_panel.py`): the OperationDetail-backed op atom wired to the
  guarded send.** Given a firmware command + a `(cmd, ci)` send callable (operate_tab's guarded `_send`) +
  a readiness provider, it renders `biscuit.OperationDetail` (Start/Stop + Help + Modes from `op_spec`) and
  routes Start through the SAME guarded send — never reimplementing `safety.classify`/`tx_hard_block`, never
  one-tapping an offensive op (a not-ready `set_ready` disables Start with the arm-staircase reason). Tested in
  isolation with a fake send; not yet swapped into Operate-Home.
- **pure op-spec seam (`src/core/op_spec.py`).** Derives the Biscuit `OperationDetail`'s
  inputs from a firmware `CommandInfo`: `op_help_spec` (title/description/args + the authoritative
  `safety.classify` danger label), `op_modes` (Run vs Manual), and `op_command` (bare verb or `verb <arg>`,
  never doubled). The tests run without Qt. OperationDetail reads the command definition
  instead of deriving the arguments and help text again. Sends nothing — the guarded send stays in `operate_tab._send`.
- **pure navigation model (`src/core/nav_model.py`) + a nav-chrome axis on `LayoutProfile`.**
  The GUI overhaul's IA is now one Qt-free `NavNode` tree (5 verb job-surfaces RIG/HUNT/OPERATE/CRACK/MAP +
  a pinned Settings + a capability-gated Sense slot), with `nav_spec()` JSON round-trip and a `visible_nav()`
  that drops any node lacking a real provider (honest-functionality made structural — no "coming soon" render
  path). `LayoutProfile` gains `nav_mode`/`rail_px`/`terminal_docked` derived from form-factor AND density, so a
  7" touch deck (~800x480, "regular" width) now collapses to an icon rail instead of getting desktop chrome.
  Substrate only — not wired into the running UI yet (headless-tested).
- **Window resize test.** After changes to
  layouts, timers and the shared terminal, `test_app_launch_render_smoke`
  opens the assembled `CyberControllerWindow` and renders all 18 screens
  at compact, regular and expanded sizes. It exercises each screen's
  `resizeEvent` and `_relayout_*` together. A crash or empty render fails
  the suite even if the individual screen tests pass.
- **Force-firmware now leaves an honest terminal trace.** Forcing (or clearing) a device's
  firmware on the Operate console — a manual override that changes which commands the device accepts — emits a
  line to the app terminal (`operate` source; the force line at `warn` level, flagged "may not match the
  hardware"), so the action no longer happens silently. The force path itself was verified fully built + honest.
- **Flock Map honest WIP banner.** The heatmap now shows an amber "Work in progress" notice
  naming the missing piece — the offline known-camera catalog — so the screen no longer implies it maps a
  full camera database when it only plots live-scan / loaded / OSM-imported detections.
- **App terminal reflects all activity, not just serial RX.** Node, target, and network-tool
  actions now emit to the shared `activity_log` (source tags `nodes`/`targets`/`network`), so the main-window
  terminal traces every action alongside flash/crack/broadcast/macro/operate.
- **Web-flasher manifest generator (`scripts/gen_web_flasher_manifest.py`).** Emits, for the flagship firmwares
  (marauder / ghost_esp / bruce), a JSON manifest of profile → variant → chip → the exact fetchable release-asset
  `.bin` URL(s) and the flash offset each is written at — so the website's browser flasher (esptool-js) writes
  exactly what the desktop does. It REUSES `flash_core`'s own resolution (the single source of truth), so it can't
  drift: a merged firmware is one segment at its app offset (0x0); marauder ships the app image only, so its
  bootloader/partitions/boot_app0 segments are derived from the profile's own `support_files` config (a new shared
  `flash_core._tree_url` helper builds the raw URL for both the downloader and the manifest). Chips with no
  web-flashable support mapping (e.g. marauder esp32c5/c6) are reported under `skipped` rather than emitted with a
  broken segment set. Tracks the latest upstream release, so it is regenerated rather than committed stale.
- **Firmware command-completeness — every real command CC was missing, grounded to source.** Each
  firmware's CC commands were checked against upstream source, and missing commands were added: **marauder** (sniff variants, LAN recon
  join/pingscan/arpscan/portscan, mactrack + a consolidated GPS group, ls/brightness/add, MAC-spoof
  randapmac/clonestamac, attack-t badmsg/sae/csa/quiet/sleep, blespam vendors + spoofat), **ghost_esp** (on-LAN
  recon netbiosscan/httpbannerscan/snmpprobe/enumscan/congestion, the **Flock ALPR** group flockscan/flocklist/
  flockstop, nrf24 + subghz **passive spectrum analyzers** — verified RX-only, kept SAFE — BadUSB HID injection,
  DNS sinkhole, WiFi recon + WiGLE, config/apps/SoftAP, BLE GATT, aerial detect/spoof, beacon-list mgmt),
  **bruce** (wifi/arp/listen/sniffer, storage rmdir/stat/free/ymodem, crypto/power/sound/display, and the RF/IR
  transmit verbs subghz txp/keeloqtx/tx_from_buffer + RfSend + ir tx_raw/tx_from_buffer + IRSend — each verified
  to genuinely transmit before being gated). Every offensive/TX verb carries an explicit `danger=` and lands in
  the Offensive category; every added verb was classify-verified and the Offensive-category guard stayed green.
- **Offensive command category across every command firmware.** All attack/TX verbs consolidated under one
  operable "Offensive" heading (per the owner directive), each gate preserved through the move (verify-first
  classify-preservation caught category-only-gated verbs and gave them explicit `danger=`).

### Fixed
- **Operate Home's "Tools" and "Settings" tiles showed a dead "coming soon" for features that already
  ship.** Tapping either domain tile landed on a placeholder even though Crack Lab and Settings are live
  tabs. Operate Home now marks those two domains "external" and, when tapped, emits `navigate_requested`
  so the shell opens the real tab (Tools → Crack Lab, Settings → the Settings tab). Radios with genuinely
  no screen yet (2.4 GHz, NFC) keep their honest "coming soon". Found by an unbiased codebase audit.
- **Activity-log `warn` level was silently downgraded to `info`.** Three call sites emitted `level="warning"`,
  but `activity_log.LEVELS` only recognizes `"warn"`, so `emit_line` coerced them to `info` — the failed
  network-tool / target-attack lines (and the new force-firmware line) rendered in the muted default instead of
  the warning colour. Corrected all three to `"warn"`. Caught by running the code, not just reading it.
- **Operate console sent a malformed line for any parameterized firmware verb.** `op_spec.op_command`
  APPENDED the operator's argument (`f"{name} {arg}"`), but most catalog verbs carry the argument
  placeholder IN the name (`ir tx_from_file <path>`, `add -c -b <mac> -ap <idx>`), so the Operate grid sent
  the literal `<path>` on the wire, or shoved the value past a mid-string placeholder
  (`add -c -b -ap AA:BB 3`). `op_command` now RESOLVES `<...>` tokens in place — byte-identical to the
  Devices terminal, which already did (both now share `src/core/placeholders.py`); an under-filled arg returns
  `""` so the guarded send no-ops, mirroring the terminal's blank-field cancel. `safety.py` + the guarded send
  are byte-untouched — only the string built changed. Checked with a cross-surface equality test.

### Changed
- **Operate Home now opens each tool directly.** OperateHome no longer builds any in-place `DomainDetailView` screen: every domain tile
  navigates to its real surface (`navigate_requested` — Wi-Fi/BLE → the analyzer, Tools → Crack Lab, Settings →
  the Settings tab) or is a disabled placeholder (gps/subghz). Removed the per-domain `QStackedWidget`, the
  placeholder/back-button machinery, and the `home_shown` signal; `current_domain()`/`domain_view()` remain as
  honest accessors (a launcher has no in-place view, so they return None). DELETED the retired scaffold wholesale —
  `domain_view.py` (`DomainDetailView`) + `wifi_domain.py`/`ble_domain.py`/`gps_domain.py`/`subghz_domain.py` (the
  four `*DomainView` classes + their DetailPanels) + their four test files — after verifying no production consumer
  remained (identicon coverage lives in `test_identicon.py`, not the deleted `test_wifi_domain.py`).
  Neither safety.py nor operate_tab.py changed.
- **GPS and Sub-GHz tiles.** These disabled tiles point to planned features in MAP.
  Operate Home no longer builds an in-place browser for either one. Qt blocks input to
  a disabled `OperationCard`, so it can't emit `domain_selected`. `DomainGrid.roadmap_keys()`
  identifies the tiles to skip. This left `DomainDetailView` and its four domain views
  unused in production. Only a standalone OperateHome still built the Wi-Fi and BLE views.
- **the Operate console's per-command atom is now `OpPanel` on the REAL guarded send.** Clicking a
  command in the console grid no longer pops a raw `QInputDialog`; it selects the command into a "Selected
  operation" detail pane that renders `biscuit.OperationDetail` (Start/Stop + Help + Modes from `op_spec`) wired to
  OperateTab's OWN guarded `self._send`. So an op runs through the exact
  `safety.classify → tx_hard_block (two-factor arm) → confirm → conn.write` path — never a one-tap offensive send,
  never a re-implemented floor, and (per the design) never a device handle handed anywhere else. A new
  `_op_ready_fn` disables Start with an honest "arm to transmit" reason until an offensive verb's device is armed
  (the UX layer that pairs with the floor; the poll repaint keeps it in sync). safety.py + the `_send` guard
  sequence are BYTE-UNTOUCHED. Regression tests assert the injected send IS `operate_tab._send` (`==` +
  `.__self__ is tab` + `.__func__ is OperateTab._send`), that a real job completes, and that an offensive op
  cannot one-tap even with Start force-fired.
- **made the shell posture toggle display-only + deleted the dead escalation path.**
  The `PageLayout` header "Recon/Defense ↔ Offense" control was a *checkable* button whose click emitted a
  `posture_escalation_requested` that `PageLayoutBinder` gated behind a host `authorize_offense` — but production
  never wired an authorizer, so the request was **ALWAYS DENIED**: Offense was unreachable, the click armed
  nothing, and the toggle implied a safety boundary that does not exist. It is now a plain `QLabel` indicator
 , and the escalation machinery is gone: removed `PageLayout.posture_escalation_requested` +
  `_on_posture_clicked`, and the binder's `authorize_offense` param + `_on_escalation_requested`. Posture stays a
  pure **display mirror** (`set_posture`/`posture_changed` → `src.core.posture`, which itself gates nothing). The
  REAL consent floor (`safety.classify` + the OPERATE two-factor arm in `operate_tab._send`) is untouched.
- **dropped the placeholder radio tiles + the dead `domain_shown` signal.** The
  Operate-Home domain grid no longer carries the `nrf` ("2.4 GHz") and `nfc` tiles — both only ever rendered a
  "coming soon" placeholder for a screen that does not exist, so the grid now shows only domains that genuinely
  land somewhere (Wi-Fi / BLE / RF-Sub-GHz / GPS-Wardrive / Tools / Settings). Also removed `OperateHome.domain_shown`,
  a signal emitted on every in-place domain open but consumed by nothing in production (only a test listened) — a
  dead wire, gone with no behavior change. `_placeholder` stays (a bare `OperateHome` still uses it for
  Tools/Settings). safety.py untouched; no send path involved.
- **deleted the Operate-Home 'Passive/Active' posture theater.** `DomainDetailView`'s
  left posture panel + `active_authorization_requested` / `request_active` / `confirm_active` / `set_passive` are
  gone: the 'Active · Attack' button never actually flipped posture, its signal was wired nowhere in production,
  and it implied a safety boundary that does not exist (the audit's high-severity honesty finding). The domain
  view is now an honest center+detail master/detail; the REAL consent floor (`safety.classify` + the OPERATE
  two-factor arm in `operate_tab._send`) is untouched.
- **Operate Home drops the duplicate Wi-Fi/BLE analyzers.** The wifi/ble tiles are now
  EXTERNAL domains that navigate to the ONE real analyzer (in the Analyze surface), instead of embedding a
  fresh `WifiAnalyzerTab`/`BleAnalyzerTab` clone double-fed from the event taps. Removes the transmit-nothing
  duplicates AND their orphan event-tap connections (a real crash risk: signals into destroyed widgets on
  teardown). `build_operate_home` returns just the OperateHome; `_on_home_navigate` routes wifi→Wi-Fi Analyzer,
  ble→BLE Analyzer. safety.py untouched; the guarded send is unaffected.
- **Touch controls.** On decks with a rail or bottom bar,
  `PageLayout.set_primary_action(widget)` puts Start/Stop at the bottom right
  within thumb reach. With the full sidebar, it stays inline.
  `_apply_shell_layout` reads `profile.min_target_pt`. The reversible
  `set_touch_density(pt)` rule uses `layout_profile.min_target_qss` to set a
  minimum height of 44px for touch controls. The layout code was complete and tested with these settings applied. It still needs a walkthrough on the 800x480 deck.
- **Navigation layouts.** `PageLayout.set_nav_mode` supports
  three layouts from the layout profile. The full `sidebar` shows labels. The
  7" deck uses a 64px `rail` with labels below the icons, replacing the 44px
  icon-only strip. The phone's `bottombar` temporarily uses the rail layout.
  `main_window._apply_shell_layout` reads `profile.nav_mode` and retains
  `set_collapsed` for compatibility. Tests applied all three modes.
- **Deck sizing.** The 7" deck at about 800x480 counts as
  "regular", so the old `is_compact` check gave it a desktop sidebar.
  `main_window._apply_shell_layout` now shows the icon rail for layouts
  without a full sidebar. It docks the terminal according to `terminal_docked`
  and debounces layout changes by `nav_mode`.
- **Whole-app timer perf verified complete + the regression lock broadened.** Audited all 19
  `QTimer`s in `ui/qt`: every always-on repeating refresh/poll timer already starts in `showEvent` and stops in
  `hideEvent` (lazy-armed, no hidden-tab firing), and the remaining timers are single-shot event-driven debouncers
  (cross_comm/network/targets) or scan-lifecycle-gated (wardrive-multi) — correct by design, not leaks. Extended
  `test_timer_visibility_gating` from 3 to 6 tabs (adds Operate/Nodes/Health) to lock the invariant against a
  future re-arm-in-`__init__` regression.
- **Software-OS tab reflows on a compact canvas.** The OS-picker, target-USB, and action columns stacked three cards across a narrow deck; they now
  stack vertically on a compact window (horizontal otherwise). The destructive whole-disk OS write is
  unchanged — it stays gated by its existing pre-execution "Erase and flash?" confirm (default No), matching
  the owner's usable-by-default safety model (a pre-execution confirm, not a posture gate); a regression test
  now locks that the write cannot start unless the confirm is accepted. **With this, every one of the app's
  screens reflows to its window.**
- **Flock heatmap control rows stack on a compact canvas.** The three
  control strips — file (Load/Folder/Export/Import-OSM), live-scan (GPS/device/scan), and the eight map
  checkboxes/buttons (Reset view, street/world/online basemap, My location, Follow, Center, Unload) — packed
  into fixed horizontal rows that overflow a narrow deck; they now flip to a vertical stack on a compact window
  (horizontal otherwise). Size-driven and debounced; the map view, tile cache, and scan workers are untouched.
- **Wardrive tab's config cards go 2-up on a roomy window.** The Serial-
  ports and Output (WiGLE CSV) cards were stacked vertically; they now sit side-by-side (2-up) when there's
  width and stack on a compact deck, with the Start/Stop controls and the log staying full-width below.
  Size-driven and debounced; the capture worker, GPS routing, and CSV output are untouched.
- **Wi-Fi + BLE analyzer stat grids wrap on a compact canvas.** The shared
  Biscuit `StatGrid` built a fixed N-wide tile row that overflows a narrow deck; it now exposes `set_columns()`,
  and both analyzer tabs drive it from their layout profile (one shared fix, reused twice): the 6-wide Wi-Fi
  stat row and the 5-wide BLE row wrap to 3 columns on a regular window and 2 on a compact deck, full width when
  expanded. Size-driven and debounced; the analyzer models, graphs, and tables are untouched.
- **Cross-Comm tab's Event-Stream / Auto-Rules row stacks on a compact canvas.** The Live Event Stream and Auto-Routing Rules cards sat side-by-side in a fixed horizontal row that
  cramps on a narrow deck; they now flip to a vertical stack on a compact window (horizontal otherwise).
  Size-driven and debounced; the target pool, auto-router, and event/action wiring are untouched.
- **Health tab's gauge + detail rows stack on a compact canvas.** The four
  arc gauges (CPU/RAM/Disk/Battery) and their detail labels sat in fixed horizontal rows that cram four-across on
  a narrow deck; they now flip to a vertical stack on a compact window (horizontal otherwise). Size-driven and
  debounced; the health monitor, gauge painting, and device table are untouched.
- **Broadcast bar's button grid reflows with the window.** The Universal-
  broadcast grid used a magic `cols = 4` and fixed 64/48px button heights; it now flows into a `profile.columns`-
  wide grid (1 on a compact deck, 2/3 as it widens) and sizes every action button — and STOP ALL — from the
  hit-target floor, shrinking the base on a compact canvas but never below the touch target. Size-driven and
  debounced; the broadcast engine and per-device fan-out are untouched.
- **Touch mode drives the responsive layout — the touch paths are no longer dead code.**
  Every tab's relayout hard-coded `touch=False`, so the touch layout changes (bigger hit
  targets, the Nodes action row's 1-wide stack, the Crack panel stacking) never activated — even on a real
  touchscreen. A new shared `touch_mode.touch_active()` now drives it: a user override (a **Touch mode** setting,
  Auto / On / Off, in Settings ▸ Interface) layered over runtime detection (`QTouchDevice`). "Auto" detects a
  touch device; "On"/"Off" force it for a touchscreen deck where detection is unreliable. The override is applied
  at startup and persisted, and all ten `_relayout_*` sites plus the app shell read it. (Auto-detection is not
  yet validated on real touch hardware — "On" is the reliable manual path meanwhile.)
- **Status consolidated into the one shell — transient toasts + folded-in chrome, no second bottom bar.** `PageLayout.toast(message, level, timeout)` is now the single home for the fleeting
  "action ran / failed" notices that used to scatter onto a duplicate `QMainWindow.statusBar()` — a transient
  slot distinct from the persistent device-truth slots (`set_status`) and count badges (`set_badge`), auto-
  clearing after a timeout and tinted by level (info/success/warning/error). The four `statusBar().showMessage`
  call sites (Targets + Network tabs) route through a new `MainWindow.toast()`, and the system-health line +
  Simple/Pro mode badge fold into the shell's top bar via `add_status_widget`, retiring the duplicate bottom
  status bar entirely.
- **Network graph rescales its node geometry with the window.** The network graph's node boxes and their text now scale by size class via the pure
  `network_layout` resolver (the one decider with screen-specific fields): node width 132/150/176, height floored
  to the touch target, and title/subtitle truncation tightening to 18/22/26 as the canvas shrinks — replacing the
  hard-coded `_NODE_W/_NODE_H` and `label[:22]`/`sub[:26]`. Auto-arrange now caps the target fan by the column
  count and drops targets below the device column on a compact canvas, and dense chrome demotes the toolbar hint.
  Size-driven and debounced; a size-class change repaints the graph (dragged positions preserved). Every tab now
  adapts to its window size.
- **Nodes action row reflows by density.** The six-button node
  action row (Provision / Rotate / Deprovision / Attach / Detach / Refresh) now flows through a grid whose
  column count is density-driven via the pure `nodes_layout` resolver: 6-wide when roomy, but on a compact
  canvas it splits by input type — a 1-wide stack for touch, a 3×2 grid for pointer — and each button gains a
  real touch-target min-height. Size-driven and debounced; the node provisioning/attach/detach logic and the
  access-gate handling are untouched.
- **Crack Lab reflows into a controls / captures-and-log split on a desktop.** The Crack Lab, previously one long vertical stack, now splits into a controls column (engine,
  capture/wordlist/BSSID pickers, run/stop) beside a captures-and-log column via a `QSplitter` — but ONLY on a
  true desktop: per the pure `crack_layout` resolver it keys off `is_expanded` (the 1024 breakpoint), so it stays
  a single vertical stack on both compact AND regular windows (a 1023px window stacks, 1024px splits) because the
  side-by-side panels need the width. Dense chrome caps the captures table so the controls stay reachable on a
  small deck, and the run/stop buttons get a real touch-target min-height. Size-driven and debounced; the crack
  pipeline, tool detection, and capture wiring are untouched.
- **Operate console reflows with the window size.** The command
  grid's column count now tracks the window's size class via the pure `operate_layout` resolver (1/2/3 columns),
  replacing the hard-coded `grid.addWidget(btn, i // 3, i % 3)`; the device/firmware header stacks vertically on
  a compact canvas, dense chrome shrinks the activity log, and the grid + arm buttons finally get a real
  touch-target min-height (they had none). Size-driven and debounced on the size class; a built grid re-flows its
  columns in place when the class changes. Command classification, the offensive-TX arm gate, and send-path
  safety are untouched.
- **Settings cards.** The nine cards used to form one vertical stack.
  `settings_layout` fits them into one, two or three columns for compact, regular
  and expanded windows. Compact mode reduces spacing and gives long descriptions
  less room without hiding controls. The grid closes gaps when Simple mode hides
  advanced cards. It waits for the window size to settle before rearranging them.
  Later screens use the same grid.
- **Macro editor.** On narrow screens the saved list sits above the editor.
  Buttons and variable fields wrap to keep them visible. The `macro_layout`
  function depends only on window size and waits for resizing to settle.
  Recording and playback are unchanged.
- **Multi-Wardrive tab reflows on a compact canvas.** The Boards
  row and the GPS/output row (which carries the two 80px baud fields) now stack vertically on a cramped window and
  sit side-by-side when there's room, via the pure `wardrive_multi_layout`. Size-driven only, debounced on the size
  class; the capture logic in `MultiWardriveController` is untouched.
- **Seven more adaptive-layout deciders landed, pure + headless-tested.**
  Added `operate_layout`, `crack_layout`, `settings_layout`, `macro_layout`, `network_layout`, `nodes_layout`, and
  `wardrive_multi_layout` to the pure resolver — each a frozen dataclass drawing from one vocabulary (columns / stack /
  collapse_chrome / hit-target edge), so every operator screen becomes unit-testable against a window profile the same
  way Flash and Devices already are. Two deliberate quirks are pinned by tests: Crack Lab splits at the desktop width
  (1024), not the compact one (600), and the Nodes action row is density-driven (6 across when roomy, 1 on a compact
  touch panel, 2 on compact pointer). No widget is wired yet — these lock the contract before the per-screen changes.
- **Devices tab trims supplementary detail on a compact canvas.** The tab already
  reflowed its list/detail split; now it also honors the dense-chrome flag it was computing but ignoring — on a
  cramped window it hides the informational detail labels (capabilities, telemetry, airspace snapshot) to reclaim
  vertical room, while ALWAYS keeping the safety-critical arm/SAFE lamp, the detector-alert line, and the
  connection-health line. Size-driven only; independent of the Simple/Pro depth toggle, so the two never fight.
- **Flash tab stacks its whole body on a compact canvas, not just the top row.**
  The port/profile/actions row already reflowed to vertical on a cramped window; now the Log+Queue row and the
  Firmware-Vault row (status + its buttons) stack the same way, so nothing gets squeezed off a narrow deck panel.
  All three key off the same `layout_profile` size class; size-driven only, never the Simple/Pro depth choice.
- **Main window is now responsive.** The app-shell was wired but never
  reacted to the window size. It now folds the sidebar to an icon rail and hides the bottom terminal on a
  cramped canvas (a 35%-tall terminal wastes a tiny deck-panel window), restoring both when there's room.
  The breakpoint decision is the pure `layout_profile` size class (headless-unit-tested); the window only
  maps it to the shell collapse + terminal visibility. Size-driven only — it never touches the user's
  Simple/Pro depth choice, and it's debounced on the size class so it can't fight a manual sidebar toggle.
- **Safety over-gating precision — two more proven-passive ceases un-gated.** A self-audit found the earlier
  review missed two verbs of the exact class it targeted: `stopsaeflood` (its name embeds "flood" →
  was classified illegal-tx, gating the *stop* harder than the `saeflood` attack itself) and `stopattack` (name
  embeds "attack" → lab-only). Both are pure ceases that transmit nothing, so they join the exact-name
  `_PASSIVE_RX_VERBS` allowlist (SAFE), locked by the allowlist regression test. No keyword removed; every real
  attack still gates.
- **Network tab won't send a `[ ... ]` argument template raw.** The per-device quick-menu only excluded `< >`
  templates, so a `[ ]` template (e.g. ghost_esp's `aerialspoof [id lat lon alt]`, `options [index]`) was offered
  as a no-arg send and would have transmitted the literal bracket text. It's now excluded like `< >` and routes to
  the Devices tab, which collects the argument first.
- **Persistent terminal now reflects wardrive / OS-flash / Flock live-scan activity too.** Several
  long-running background surfaces logged only to their own tab panes, so the app-wide bottom terminal
  (which is meant to reflect *all* activity) never saw them. Wired the wardrive scan log, the OS-image
  flash progress, and the Flock live-scan diagnostics onto the shared activity bus (source-tagged
  `wardrive` / `os-flash` / `flock`); multi-board wardrive tees its start/stop lifecycle (the live
  per-board status stays in its status table — the right surface for a fast-updating grid). Output is
  still HTML-escaped in the terminal, so a crafted device line can't forge terminal markup.
- **Network tab per-device quick-menu now reaches EVERY command (was capped at 40).** The experimental
  Network graph's per-device menu built only the first `cmds[:40]` of a firmware's commands, silently hiding
  most of a large firmware's surface — with the additional commands a device like ghost_esp exposes ~135 no-arg
  commands but the menu showed ~30, so most of the completeness work was unreachable there. A long command
  list is now grouped into per-category submenus (Offensive / WiFi / BLE / System / …) so every no-arg command
  is reachable; a short list (e.g. flipper's ~19) stays a single flat menu. The safety gate on each send is
  unchanged (still `safety.classify` + confirm before a dangerous verb fires), and arg-template commands still
  route to the Devices tab, which collects the argument first. (The full Operate tab already exposed every
  verb; this fixes the per-device quick-menu specifically.)
- **Safety over-gating precision fix — un-gate proven-passive verbs without weakening the gate.** `safety.py`
  gained a narrow, exact-name `_PASSIVE_RX_VERBS` allowlist that suppresses keyword/description escalation for 8
  verbs each traced to its REAL firmware handler and proven to transmit nothing (an adversarial prove-then-refute
  workflow): the ceases `stopspam`/`stopdeauth`, the RX pcaps `capture -deauth`/`capture -beacon`, the monitors
  `sniffbeacon`/`sniffdeauth`, and the detectors `bleflood`/`defend`. No keyword was removed and an explicit
  `danger=` still wins, so every real attack still gates (locked by new regression tests; verified that
  attack -t deauth / blespam / karma / spoofat / saeflood / badusb / nrf jam / the bruce RF-IR TX verbs / and the
  active-scan `blescan -ds` all STAY gated). Also corrected marauder `sniffpwn`'s mislabeled "sniff-then-deauth"
  description (it is RX-only), which correctly un-gates it.
- **Phantom purges — CC no longer advertises commands the firmware no-ops.** Removed/fixed verbs that silently do
  nothing on real hardware, each grounded to source: marauder `foxhunt`→`sigmon` (a prior fix had this inverted),
  `karma -s`→`karma -p`, dropped `ssid -l/-c` + `wardrive -s`; flipper `bt info`→`bt hci_info`, `power info`→
  `info power`, removed `nfc detect`/`nfc read`; and repointed the flipper device-info default macro off `power info`.
- **DeFlock/OSM ALPR import — the "Import from OSM" heatmap button (track complete).** The Flock heatmap tab now has
  a user-initiated "Import from OSM" button that pulls crowdsourced ALPR camera locations for the current view from
  OpenStreetMap. It runs the gated `fetch_alpr_geojson` on a worker thread (`_OsmImportWorker`, mirroring the existing
  tile-fetch worker) so the network never blocks the UI, feeds the result through the same `set_geojson` path the map
  already uses, and surfaces the ODbL attribution + camera count in the legend. It refuses a too-large view (a whole-
  planet Overpass query) so the shared free API isn't abused — zoom to a real area first. New pure `world_px_inv`
  (inverse web-mercator) reads the current view's bbox. Never auto-runs (only on the button click); the network is
  injectable so tests never hit the live API. 4 added tests (world_px_inv round-trips; the button is present + wired;
  the completion handler loads cameras + credits ODbL; the worker parses an injected Overpass response). This
  completes the DeFlock/OSM ALPR awareness-map track (pure parser → gated fetch → UI).
- **DeFlock/OSM ALPR import — the gated Overpass fetch (query-builder + cached runner).** Builds on the pure parser:
  `build_overpass_query(bbox)` produces the `[out:json]` OverpassQL node query for `man_made=surveillance` +
  `surveillance:type=ALPR` (grounded on the query verified working against overpass-api.de; bbox validated), and
  `fetch_alpr_geojson(bbox, cache_path)` is the USER-INITIATED runner that returns the cameras-GeoJSON. It honors the
  guardrails: never auto-run (call only on an explicit user action); ONE query; an offline cache (default 24h) that IS
  the rate-limit — a fresh cache is reused with no network call, so the shared free Overpass API is never hammered;
  fixed https host (no SSRF surface); awareness-only (drives no device); and `ODBL_ATTRIBUTION` for the required OSM
  ODbL credit. The network is injectable (`fetcher=`) so tests never hit the live API. 4 added tests (query has the
  grounded tags + bbox order + limit; a bad bbox raises; the injected fetcher parses to GeoJSON with one query; a warm
  cache serves without re-fetching). Remaining for this track: the heatmap "Import from OSM" button (UI wiring).
- **DeFlock/OSM ALPR camera import — pure Overpass parser (awareness map).** The Flock heatmap could only show
  RF-detected cameras (Flock-You) or a locally-saved `cameras.geojson`; the long-noted "bundled camera dataset is
  still coming" gap now has its grounded core. New `src/core/flock_osm.py`: `cameras_from_overpass()` maps an OSM
  Overpass API JSON response (`man_made=surveillance` + `surveillance:type=ALPR` nodes) into the existing
  `CameraDetection` records, and `geojson_from_overpass()` renders them as the same cameras-GeoJSON FeatureCollection
  the heatmap's `load_geojson_file` already loads. It is **pure + offline** (takes a dict, no network — a gated fetch
  is a separate later step) and **awareness-only**, exactly like the Flock-You detection path: DB entries carry no RF
  data (rssi/channel/frequency = 0) and are tagged `detection_method="osm-overpass"` so an imported camera never poses
  as a live RF hit; the OSM node id is the identity (`osm:<id>`, not a fake MAC). Grounded on a **real** Overpass
  response (verified against overpass-api.de) — not a fabricated `arf.json` (that schema is a phantom). OSM data is
  ODbL-licensed (attribution required wherever shown/exported). 5 offline parser tests.

### Changed
- **Batch flash now delegates to the one flash path (FlashEngine) — the hand-maintained copy is gone.**
  `BatchFlasher._flash_one` used to hand-maintain a parallel copy of `FlashEngine._flash_esptool` that had drifted.
  It now loads the engine profile by id (`FirmwareProfile.from_file`), applies the job's erase/mode/variant onto it,
  and flashes via `FlashEngine.flash` — so erase + variant + **extra_args** + `strip_reserved_extra_args` + the write
  offset + the tails (offline-vault fallback, size-mismatch warning, support_members, source-only messages) all come
  from the single proven path. A batch flash is now byte-identical to a single flash of the same profile. This closes
  a brick-adjacent divergence: `extra_args` strips a `--flash_size` injection that would otherwise re-open a wrong-size
  bootloop, and the batch copy never applied it. Parity tests assert the delegation + that `extra_args`/`core_id` ride
  through untouched; the batch erase/pinning tests were re-scoped to the delegation (their per-firmware flash semantics
  are covered once, at the `FlashEngine`/`flash_core` level). `BatchFlasher` remains as a thin multi-port orchestrator
  over the one engine (its `flash_parallel` multi-board capability is preserved).

### Fixed
- **Background tabs no longer burn CPU on off-screen refreshes.** The Broadcast, Wi-Fi analyzer, and BLE
  analyzer tabs started a 1–4 second refresh timer at construction and never stopped it, so each kept
  recomputing and repainting even while hidden behind another tab. They now start the timer on show and stop
  it on hide (like the Operate/Health/Nodes/Device tabs already did), so a backgrounded tab costs ~0.
- **Vampire Deauther is now detected.** The AmebaD/BW16 (RTL8720DN) Vampire
  Deauther firmware — which CC flashes via the rtl8720 backend's "Vampire Deauther AmebaD bundle" — was
  unidentified on connect: its runtime banner `[Vampire Deauther Ready]` carries no Realtek/RTL marker, so
  neither the generic `bw16` signature nor any other matched it. Added a dedicated `vampire-deauther` firmware
  signature, HIL-grounded on the real banner (2026-07-28), checked before the generic
  `bw16` chip-family signature so a running board is named by its firmware rather than the bare chip. It shares
  the BW16's CH340 VID/PID, so the app banner is the only reliable tell.
- **Batch flash de-drift: BatchFlasher and FlashEngine now share the download step + honor a variant's offset.**
  `BatchFlasher._flash_one` was a hand-maintained parallel copy of `FlashEngine._flash_esptool` (self-labeled "parity
  with FlashEngine") and had drifted. Both flash paths now call one shared `flash_core.download_variant_image` helper
  for the zip-bundle-vs-raw download choice, so that decision can't diverge. And batch now passes
  `app_offset=variant.get("offset") or profile.app_offset(chip)` — a real fix: a variant that declares a custom write
  offset (e.g. a merged image at a non-default address) was previously flashed to the core default in batch mode while
  FlashEngine honored it. New parity tests lock the shared download helper (zip vs raw) and that batch resolves the
  write offset the same way FlashEngine does. (`extra_args` remains FlashEngine-only — it lives on the engine profile
  the batch path doesn't carry — flagged as the residual for a future full unification of the orphaned batch path.)
- **The app-shell status bar's device count + ARMED no longer go stale.** The shell's
  device-truth status (link count + ARMED) was pushed only once, at binder construction — its target/capture badges
  are live via bus events, but nothing re-ran the device push when a board connected or disconnected, so the
  always-visible chrome kept showing the startup state. Added `PageLayoutBinder.refresh_devices()` (re-runs the device
  push) and call it from `_refresh_sidebar_devices()` — the app's existing device-change refresh point (poll +
  connect/disconnect), right next to the landing summary refresh. 2 parity tests (refresh_devices re-pushes
  status; the device refresh point invokes it).

### Added
- **The Operate Home landing strip now shows the most recent capture.**
  Added a "Last capture: SSID (type)" readout sourced from the real
  capture store (`hub.captures.all()[-1]` — insertion order, so the most recent; SSID falls back to the BSSID when a
  beacon hasn't resolved the ESSID yet). It stays empty until a capture is logged (invents nothing), refreshes on the
  same bus/poll path as the rest of the strip, and is optional (`set_summary(..., last_capture="")`). Verified other
  grounded ideas were NOT added because they lack a real source: there is no active-task/operation state and no stored
  session start-time in the hub, so "active task" and "session duration" would be fabricated. 2 added parity tests
  (a real `CaptureRecord` added to the store surfaces on the strip; the label is empty by default). nrf/nfc domains
  remain honest "coming soon" placeholders — verified they have no grounded 2.4GHz/NFC object model yet (an nRF event
  stream exists but does not ingest to targets; NFC is action-mapped only), so no screen was manufactured.
- **The Operate Home landing gained a session state-line + metric strip.**
  The dual-axis home now opens with a header ABOVE the domain grid: a one-line state-line ("N devices connected" /
  a connect prompt) plus a compact metric strip — devices / targets / captures / ARMED — sourced from the SAME hub the
  app-shell binder reads, so it invents nothing. Chosen as enrich-the-landing (not a new surface): Operate Home stays
  the landing, the header shows only on the grid and hides inside a domain screen (giving the domain view full height),
  and the two-level IA is unchanged. Counts stay live — targets/captures refresh on their bus events (like the shell
  badges), the device count + ARMED state refresh with the existing device-list poll (no new timer). ARMED reuses the
  binder's safety colour (red), ARMING amber. New `OperateHome.set_summary()` + `main_window._refresh_home_summary()`
  (mirrors the binder's grounded `pool`/`captures`/`dm` reads). 4 parity tests (header shows on the grid / hides in a
  domain, the metric text incl. singular/plural + ARMED, a real target added to the pool is reflected after a refresh,
  and a `target.added` bus event refreshes it live).
- **Command search.** The omnibar had a search field, but nothing handled
  `omnibar_submitted`. Now it opens the command palette with the text you typed
  and selects the closest match. Submitting the omnibar never runs the top match.
  You confirm it in the palette with Enter, even for Quit or Dead Man's Switch.
  `CommandPalette.prime_query(query)` fills the field, filters the list, selects
  the top match and returns the count. `open_palette_with(query)` also shows it.
  Tests check the exact text without waiting on the modal dialog. "connect" finds
  "Connect to Device", clearing the field shows everything and a failed search
  leaves nothing runnable.
- **Sidebar navigation.** Choose a page in the collapsible sidebar and a radio
  in OperateHome's grid. The app hides the old strip with `_tabs.tabBar().hide()`.
  The sidebar and command palette still select tabs through `setCurrentWidget`.
  With `tabBarAutoHide` off, Qt keeps the strip hidden across loadout and mode
  changes. Tests cover an `apply_loadout` round trip.
  The hidden strip no longer accepts double-clicks or context clicks. To detach
  a tab, press `Ctrl+Shift+D`, call `detach_current()` or choose "Detach Current Tab"
  in the palette.
- **The Operate Home tab holds OperateHome directly — nested frame reconciled.** The first version wrapped OperateHome in a per-tab `PageLayout` (`_home_frame`) to prove the frame + chrome
  worked in the app; a later version made the single app-shell wrap the whole top area, so that per-tab frame's global
  chrome (status bar / posture / omnibar) + its duplicate domain-nav rail became redundant. This removes the
  wrapper: the tab now holds the real `OperateHome`, and OperateHome's OWN domain grid (⇄ its domain-screen stack +
  the "← Domains" back button) stays as the Operate content nav — the radio axis of the two-level IA (shell sidebar =
  surfaces; grid = radios). Dropped `_home_frame` + `_home_binder` + the now-orphan `_on_home_nav`; repointed the
  loadout tuple, the default-landing view, and the tab-structure references to `_operate_home`. Parity-tested (the
  Operate Home tab IS OperateHome, no stray frame/binder, global chrome lives once on the app-shell, the domain grid
  still navigates). The tab bar is hidden after consolidating the sidebar and shared window controls.
- **The device-sidebar folded into the one app-shell sidebar.** The top
  area previously had two left columns — the app-shell's nav sidebar AND the old device-sidebar (device list + scan)
  beside the tabs. The device-sidebar is now a child of the single app-shell sidebar (below the nav destinations), so
  there's one sidebar. The tab bar can then be hidden. Additive: the
  device list, its refresh, and its selection→Devices-tab wiring are unchanged (only the frame's parent moved); new
  `PageLayout.add_sidebar_widget`. Parity-tested (the device-sidebar is inside the app-shell, the device list still
  works). The sidebar holds the main views; radio controls stay inside Operate.
- **The app-shell sidebar now tracks the mode system + the current tab.**
  The shell's top-level nav sidebar previously listed all seven surfaces regardless of the interface mode; now it
  mirrors the tab strip — a destination is shown only when its surface is actually present (the pro/simple loadout
  hides some), and the destination for the current tab is highlighted (wired to `_tabs.currentChanged` + refreshed
  after every `apply_loadout`). So the sidebar never offers a mode-hidden tool, and switching via the tab-bar keeps
  the sidebar in sync — a prerequisite for hiding the tab-bar (making the sidebar the sole nav) later.
  New `PageLayout.highlight_destination` (check without emitting) / `set_destination_visible`. Parity-tested.
- **The app now opens inside the shared shell.** A top-level `PageLayout` app-shell now wraps the whole top area (device-sidebar + tab widget) in the main
  window's splitter, so the global chrome — the persistent status bar (live device count + `ARMED`/`ARMING`), the
  gated posture toggle, and the omnibar — and a top-level nav **sidebar** frame the entire app, not just one tab. The
  sidebar carries a destination per surface (Flash / Connect / Operate / Operate Home / Survey / Analyze / Settings)
  wired to select that surface in the tabs; a `PageLayoutBinder` feeds the status bar + badges. Deliberately additive
  and dual-nav: the `_tabs` widget and every tool are untouched **inside** the shell, and the tab-bar stays visible
  for now, until the sidebar takes over navigation. Parity-tested (the shell is the splitter
  top, all 7 tabs present + reachable via both the tab-bar AND the shell sidebar). Full suite green; the mode system,
  tab detach, and splitter save/restore are unaffected.
- **The framed home gained a persistent domain-nav sidebar.** The shared
  shell's sidebar around the Operate Home surface now carries a Home destination plus one per radio/domain (Wi-Fi,
  BLE, Sub-GHz, 2.4 GHz, NFC, GPS, …), wired to the inner `OperateHome` — so the domains are reachable from a
  persistent rail that stays visible inside a domain screen, not only from the grid you have to return to. Additive:
  only the framed home's construction changes; the grid, every tab, and the mode system are untouched. Parity-tested
  (the nav rail drives `show_domain`/`show_home`).
- **The primary dual-axis home now lives inside the shared shell.** The
  Operate Home tab — the dual-axis domain instrument — is now wrapped in the `PageLayout` frame with a live
  `PageLayoutBinder`, so it carries the global chrome the whole rebuild rides on: the persistent status bar (live
  device count + `ARMED`/`ARMING` truth), the gated posture toggle, and the omnibar. Deliberately additive and
  minimal: only the Operate Home tab's backing widget changes (from the bare `OperateHome` to `PageLayout(OperateHome)`)
  — every other tab, the pro/simple mode system, tab detach, and the command palette are untouched. A parity test
  asserts all seven top-level tabs still construct, the tab is now a `PageLayout`, the inner `OperateHome` is
  preserved inside it, and main_window's tab-index references still resolve. The remaining tabs
  still need to move into the frame's sidebar.
- **PageLayout frame is now wired to live data.** New `ui/qt/page_layout_binder.py`
  (`PageLayoutBinder`) is a thin additive adapter over the existing CrossCommHub: it subscribes to the bus's
  `target.*` / `capture.*` events and pushes live counts into the frame's sidebar count-badges, reflects connected-
  device truth into the status bar (device count + an `ARMED`/`ARMING` indicator from a device's offensive-TX
  arm_state), and completes the posture checks — a `posture_escalation_requested` from the frame is routed to a
  host-supplied authorizer that **defaults to DENY**, so the shell can never arm global Offense unless the host
  explicitly grants it. Reads the hub only, never mutates it; the frame stays app-agnostic and main_window is still
  untouched. Offscreen-tested with a fake hub (badges update on bus events, ARMED status,
  deny-by-default + authorized-grant escalation, no-bus degradation).
- **Shared PageLayout frame — the one shell every screen inherits.** The design
  brief's biggest anti-template move: every view structurally identical, only the content differs. New reusable
  `ui/qt/page_layout.py` provides that frame — a collapsible left icon sidebar (destinations with live count-badge
  slots), a persistent top status bar (device-truth slots: link/battery/SD/GPS/task/ARMED), a header posture
  toggle (Recon-Defense ↔ gated Offense — escalating to Offense is a real boundary: the click emits a
  `posture_escalation_requested` signal and does NOT flip; only the host's post-auth `set_posture` applies it, so one
  click can never silently arm Offense; de-escalating to Recon applies directly), an omnibar slot
  (command + fuzzy search), and a central content area. Signals (`destination_selected` / `posture_changed` /
  `omnibar_submitted`) let a host observe navigation without the frame knowing the app. Additive + standalone —
  main_window is unchanged. The badges, status and posture still need a live connection to the hub.
  Moving the app into the frame and checking parity come later. Nine Qt tests run offscreen.
- **Card identity: a deterministic per-device identicon.** The rebuild's design
  brief calls for a Meshtastic-style avatar per MAC/node reused across an object's table row, detail panel, and
  archive so the same discovered thing has ONE recognisable face everywhere. New pure core `core/identicon.py`
  maps a key (MAC / BSSID / node id) to a symmetric cell grid + a legible accent colour — deterministic and
  notation-insensitive (`AA:BB:..` and `aabb..` are the same device → the same face), fully headless-tested. A
  thin `ui/qt/identicon_pixmap.py` renders it to a QPixmap, wired into the Wi-Fi domain detail panel as the first
  visible integration (a BSSID-less AP shows no fabricated face). Reusable across every domain; the remaining
  panels + table-row placement follow the card-identity design audit.
- **Drone Remote-ID detections now reach a live model — the shipped decoder is no longer a dead end.** The pure
  `remote_id.py` decoder (ASTM F3411, shipped earlier) had ZERO production consumers: a flashed drone-detector
  board fell through to `GenericProtocol`, so its Remote-ID serial output was never decoded end-to-end. Now a
  `DroneMeshProtocol` (`src/protocols/drone_mesh.py`) parses the `drone_mesh_mapper` firmware output — both the
  complete USB-Serial JSON detection and the degraded Meshtastic `Drone:`/`Pilot:` relay (a Pilot fix correlated
  onto its Drone's MAC) — into `drone_found` events, and a pure `DroneWatchModel` (`src/core/drone_watch.py`) folds
  them into bounded, TTL-aware, deduplicated sightings (keyed by ASTM Basic ID or MAC). Additive-only: the protocol
  registers via the standard extension points and the profile's `protocol` field flips `null`→`drone-mesh`; the
  shared Target/TargetType/target_ingest routing spine, AutoRouter, and safety.py are UNTOUCHED — a guard test
  asserts a `drone_found` event returns None from `target_ingest._event_to_target` (a drone is never routed into
  the pool, like the nrf24/iot terminal events). RX-only — decodes a drone's own broadcast, never authors a frame.
  The public display name + a Tracker & Drone Watch tab are planned for a later update (advertised parser count unchanged).
  Grounded in firmware source, unverified against live silicon. 15 new tests incl. the routing-spine guard.
- **An already-cracked capture surfaces its stored key instead of pointlessly re-cracking.** Now that the capture
  library persists, a solved capture (with its recovered PSK) survives to the next session — so hitting Run on it
  again would re-execute the whole dictionary attack. Worse, a *different* wordlist could report "not in wordlist
  (dictionary exhausted)" for a key we already hold — a false negative directly contradicting the record's own
  "cracked" status. The Crack Lab now checks the loaded capture first: if it's already cracked it shows the
  recovered key and asks whether to re-run (default No), rather than silently re-cracking. Offscreen-GUI tested (a
  solved capture surfaces its key with no worker started; an uncracked one still proceeds to the normal flow).
- **The saved-captures library is now actually saved — captures and recovered PSKs survive across sessions.**
  The `CaptureStore` was purely in-memory: a captured handshake/PMKID and any cracked passphrase vanished when
  the app closed (only a user-initiated CSV/JSON *export* persisted anything). It now takes an opt-in
  `persist_path`: on construction it loads the library from disk, and after every mutation it rewrites the file
  atomically (temp + `os.replace`). The hub wires this to `captures_dir()/captures.json` in the real app; headless
  tests construct the store/hub without a path and stay purely in-memory (no disk, no cross-test pollution). A
  missing or corrupt cache starts empty rather than crashing, and self-heals on the next save. Verified with a
  real disk round-trip: a capture plus a `mark_cracked` PSK written by one store are read back by a fresh store
  over the same file; remove/clear are persisted too.
- **The built-in native cracker can now crack an inline PMKID — no capture file, no external tool.** The prior
  change captured the LxveOS `hs` PMKID hashline into the CaptureRecord and materialized it to a `.hc22000`, but
  that `.hc22000` only fed *hashcat* (a GPL tool that may not be installed), while CC's always-available native
  cracker read a raw `.pcap` only — so the most-accessible capture (an inline PMKID, no file) couldn't use the
  most-accessible engine. Now `run_native` also accepts a `.hc22000`: a new pure `handshake_from_hashline` parses
  each `WPA*01*<pmkid>*<ap>*<sta>*<essid_hex>***` line into a `native_crack.Handshake`, `validate_crack_input`
  accepts `.hc22000` for the native engine, and the Crack Lab's inline-capture double-click no longer forces
  hashcat. Honest scoping: a type-02 EAPOL line is **not** reconstructable for the native MIC path from a raw
  22000 line (it lacks the separated nonce / EAPOL-frame material), so `handshake_from_hashline` returns None for
  it and `run_native` reports a plain "use the hashcat engine for these" — never a fake exhaustion. Verified with
  a **real native crack** (a genuine PMKID computed for a known passphrase is recovered from a wordlist with no
  external tool), plus parser + honest-negative + validation tests. Dictionary-only (`-a 0`) invariant untouched.
- **Capture→crack, end-to-end for LxveOS PMKID/handshake captures — the inline hashline no longer dies at
  the ingest bridge.** LxveOS's `hs` op emits a *complete* hashcat-22000 line (`WPA*01*<pmkid>*<ap>*<sta>*
  <essid_hex>***`, station MAC baked in — directly crackable, no file) and the parser kept it verbatim
  "for Crack Lab", but `target_ingest._event_to_capture` read only the BSSID and **dropped `data["line"]`**,
  so the ready-to-crack material never reached the CaptureRecord. Now the ingest captures the line into a
  new `CaptureRecord.hc22000_line`, lifts the AP MAC out of it (field 3) to seed the BSSID for dedup, and
  types it `pmkid`/`eapol` from the event's `kind`. Crack Lab's Captures list gains the last link: a
  double-click on such a capture **materializes the line to a real `.hc22000`** (via the new pure
  `crack_pipeline.write_hc22000`) in the captures dir and loads it for the hashcat engine — no file pull
  needed. A bare ESP32-DIV PMKID (BSSID + PMKID only, **no station MAC**) is still, honestly, *not*
  assembled — a PMKID is `HMAC(PMK, "PMK Name"|AP|STA)` and fabricating a line without the STA MAC would be
  an uncrackable, verify-never-fake artifact; that path keeps its existing "stage it yourself" message. New
  pure helpers `is_wpa_hashline` / `bssid_from_hashline` / `hashline_from_capture` / `write_hc22000`,
  golden-vector + ingest + offscreen-GUI tested (a materialized file is asserted to be a genuine, crackable
  hashcat-22000 input). Dictionary-only (`-a 0`) invariant untouched; the GPL tools stay unbundled.
- **Drone Remote-ID (ASTM F3411) detections now decoded — `core/remote_id.py`.** Cyber Controller flashes
  the `drone_mesh_mapper` profile (colonelpanichacks/drone-mesh-mapper), a receive-only WiFi Remote-ID
  detector, but had no parser for what it emits — so a nearby drone's broadcast (its id, its position, and
  the **operator's** position) never became structured data. A new pure decoder reads both firmware output
  paths: the authoritative USB-Serial JSON detection (drone MAC / RSSI / drone lat-long-alt / pilot lat-long
  / ASTM Basic ID, with the firmware's `{"heartbeat":…}` keepalive rejected) and the degraded
  Meshtastic-relay text (`Drone: <mac> RSSI:<n> <maps-url>` / `Pilot: <maps-url>`). Coordinates are
  preserved verbatim (`0.0` = not broadcast, per the firmware's own convention) with `has_drone_location`
  / `has_pilot_location` mirroring its non-zero guard. RX/decode-only — a drone's own broadcast is decoded,
  a Remote-ID frame is never authored. **Grounded byte-for-byte in the firmware's `snprintf` format strings
  (`remoteid-mesh/src/main.cpp`), unverified against live silicon.** Golden-vector tested (12 cases: full
  detection, heartbeat/non-JSON/malformed/no-mac rejection, unset-coordinate semantics, default fallbacks,
  both mesh lines). A tested primitive awaiting the Tracker & Drone Watch UI/target wiring.
- **GhostESP AP scans now capture the AP's encryption (+ band/PMF/vendor).** GhostESP-Revival prints a
  per-AP `Security:` / `PMF:` / `Band:` / `Vendor:` line *after* the `Channel:` line, but the multi-line
  AP parser emitted its `ap_found` on the Channel line and cleared the record — so the AP's encryption
  (open / WPA2 / WPA3 — the core of a Wi-Fi audit) was dropped. The accumulator now emits on a **deferred**
  basis (flushed on the next `[n] SSID`, the next non-AP line, or a new `flush()` at end-of-stream) so it
  captures the trailing fields; `encryption` flows into the ap_found and feeds the WiFi analyzer's
  security grade. The existing ap_found content (ssid/bssid/rssi/channel/index) is byte-for-byte unchanged
  — only *when* it emits deferred. RX/parse-only. **Grounded in the firmware's own `ap_scan.c`, unverified
  against hardware** (Security/PMF/Band are ESP32-C5/C6-only in the firmware's main path; a real GhostESP
  scan is the final confirmation, HIL owner/hardware-gated). Golden-vector tested (content unchanged for
  the plain path, encryption/band/pmf/vendor capture, the flush of the last AP, end-to-end security grade).
- **BLE analyzer now flags a detected AirTag as a tracker (and carries the device kind).** The BLE
  analyzer's tracker rollup ("Trackers" count + the ⚑ row flag) previously only reacted to an explicit
  `tracker` field from the firmware — so a GhostESP `aerialscan` AirTag hit (which reports `kind=airtag`,
  not a tracker flag) wasn't counted, even though the tab's own copy promises it "flags AirTags / Find My".
  The model now recognizes `kind=airtag` as a tracker and carries the `kind` (airtag/flipper) onto each
  BLE device, so a GhostESP-detected AirTag shows in the tracker count/flag end-to-end. A Flipper's kind
  is carried too but does not count as a tracker (it isn't tracking you). A nameless device now falls back
  to its kind for the row name (an AirTag/Flipper reads as "AirTag"/"Flipper" instead of "(unknown)").
  Host-tested, incl. the full GhostESP-parser → analyzer chain.
- **GhostESP BLE tracker scans now parsed — Flipper Zero + Apple AirTag detection.** GhostESP has the
  `blescan -f` / `aerialscan` / `listairtags` commands but the parser had no handler for their output,
  so every detected Flipper or AirTag fell through to a generic `info` event and never reached the
  target pool. Both multi-line records (a Flipper's `[n] <colour> Flipper Found:` / `MAC` / `Name` /
  `RSSI`, an AirTag's `[n] AirTag Found (Total: n)` / `MAC` / `RSSI`) are now accumulated and surfaced
  as `ble_found` with a `kind` discriminator (`"flipper"` / `"airtag"`) — a Flipper carries its
  advertised name, an AirTag its total-seen count — flowing end-to-end into a BLE target. An AirTag's
  absent name is left unset (never faked). RX/awareness-only; grounded in the firmware's own
  `flipper_scan.c` / `airtag_scan.c` glog + `webui/parsers.js`; golden-vector tested.
- **GhostESP handshake capture now parsed — `handshake_captured` parity with Marauder.** On a
  successful EAPOL capture GhostESP prints a three-line record (`Handshake found!` / `AP=<bssid>` /
  `Pair=<pairwise>/<group>`), which the parser had no handler for — all three lines fell through to
  the generic `info` event, so the crackable-material capture never reached the shared CaptureStore.
  A small stage machine now emits `handshake_captured` (with the AP BSSID) on the `AP=` line and
  swallows the trailing `Pair=` line, flowing end-to-end into an EAPOL `CaptureRecord`. RX/parse-only;
  the format is grounded in the firmware's own `callbacks.c` glog + `webui/parsers.js` handshake
  patterns; golden-vector tested (single emit, no `info` pollution, no stray-`AP=` false positive,
  clean abandon on a truncated record, end-to-end to a capture record).
- **GhostESP station (client) scan now parsed — `client_found` parity with Marauder.** The GhostESP
  parser recognized APs, probes, BLE, GPS, etc. but had no handler for the `scansta` / `list -s`
  station output, so every associated client GhostESP found fell through to a generic `info` event and
  never reached the target pool. It now accumulates GhostESP-Revival's five-line station record
  (`Station MAC` / `Station Vendor` / `Associated AP` / `AP BSSID` / `AP Vendor`, indexed and
  non-indexed forms) and emits a `client_found` with the client MAC, vendor, associated-AP SSID/BSSID,
  and the device's own index — flowing end-to-end into a CLIENT target. RX/parse-only. The format is
  grounded in the firmware's own `station_scan.c` + `webui/parsers.js`; golden-vector tested (field
  recovery, both forms, no cross-collision with the AP multi-line accumulator, end-to-end to a target).
- **Meshtastic NodeInfo now decodes each node's role + GPS position.** The `FromRadio` NodeInfo decoder
  previously dropped `User.role` (field 7) and the `Position` sub-message; it now recovers the node's role
  (CLIENT / ROUTER / REPEATER / TRACKER / … via a new `role_name` enum helper) and its GPS fix — latitude
  and longitude (from the signed `sfixed32` `latitude_i`/`longitude_i`, degrees) plus altitude (metres). A
  node with no fix leaves lat/lon `None` and reports `has_position == False` (never a fabricated `0, 0`), and
  an unreported role labels as `""` (never a wrong guess). It also recovers `hops_away` (field 9 — mesh
  topology distance, 0 = heard directly, N = relayed over N hops) and `via_mqtt` (field 8 — whether the
  node was heard over an MQTT gateway / the internet rather than RF). The live Meshtastic panel's node
  table gains **Role**, **Location**, and **Hops** columns (Hops shows the hop count, or "☁" for an
  MQTT-heard node, or "—"). The `DeviceMetrics` decode is completed too — beyond battery level it now
  recovers voltage, channel utilization, air-util-tx, and uptime; the node table's **Batt** cell shows a
  real 1-100 %, "ext" for Meshtastic's `101` externally-powered sentinel (instead of a bogus "101%"), or a
  voltage fallback for a node that reports volts but no usable %. RX/awareness-only — decode and display of
  a locally-connected node's own StreamAPI state; CC authors no mesh frame. Golden-vector tested (signed
  coords, negative altitude, role names, hops/via-mqtt, device metrics, power display, honest defaults).
- **RF/Sub-GHz domain view — a fourth real domain on the shared frame.** New `SubGhzSignal` object
  model (a frozen dataclass for a decoded OOK capture: protocol/code/address/data/bits + optional
  rssi/frequency/first-seen, with hex accessors) + a `signal_from_ev1527(decoded, **meta)` helper that
  builds one from the EV1527 decoder's output (`None` for an undecodable capture). New `SubGhzDomainView`
  (a thin `DomainDetailView` subclass) + `SubGhzDetailPanel` showing a selected signal's protocol, code,
  address, data, bits, and optional RSSI/frequency. `OperateHome` routes the RF/Sub-GHz tile to it.
  RX/awareness-only — decode and display only; it never authors or transmits an OOK frame. Host-tested
  (model fields + from-decoder helper) + offscreen widget tests (frame reuse, detail fields, routing).
- **GPS-Wardrive domain view — a third real domain on the shared frame.** New `GpsDomainView`
  (a thin `DomainDetailView` subclass, like WiFi/BLE) + `GpsDetailPanel` showing a selected
  `WardriveObservation`: its network (SSID, BSSID, OUI vendor, honest security grade, channel, RSSI)
  AND its location (lat/lon, altitude, GPS-fix state). `OperateHome` now routes the GPS-Wardrive tile
  to it (replacing the placeholder). Passive, awareness-only — lawful/owner-authorized wardrive data,
  transmits nothing. Tests assert the frame reuse (same posture boundary + reflow), the network +
  location fields (incl. honest "—"/"No fix" for unknown values), and the routing.
- **OPERATE HOME embedded in the app shell.** The dual-axis rebuild (`OperateHome` — the domain-grid →
  per-domain three-panel view) is now a real top-level tab in the main window, alongside the existing
  tabs (additive — nothing reparented or disrupted). A new `build_operate_home()` factory gives the
  shell its OWN fresh WiFi/BLE analyzer centers, fed from the same read-only ingestor tap as the
  existing analyzers, so the new UI shows live data without double-opening a board. Verified by a
  smoke test that constructs the window and asserts the OPERATE HOME tab is present, the existing tabs
  are intact, the fresh centers are used (not the parented instances), routing works, and the tap
  feeds the fresh center.
- **`WardriveObservation` — a real GPS-wardrive object model.** A single frozen dataclass combining an
  `ApObservation` with the `GpsFix` it was heard at (plus a first-seen timestamp) — the persistent
  object a wardrive session / future GPS-domain detail shows, and the exact triple `to_wigle_row`
  serializes. Flat accessors (ssid/bssid/channel/rssi/auth/kind/lat/lon/alt/has_fix) read the object
  directly; its `to_wigle_row()` delegates to the module exporter so the model and the WiGLE CSV stay
  one source of truth. Plus `observations_at(aps, fix)` to pair a batch of APs with one fix. Passive,
  awareness-only. Host-tested (accessors, display name, WiGLE-row parity, pairing).
- **EV1527 Sub-GHz OOK decoder (RX-only).** New pure `subghz_ook.decode_ev1527(pulses_us)` decodes the
  EV1527 / PT2262-style 433 MHz remote protocol from a captured pulse-width stream into its 24-bit code
  (a 20-bit chip-unique address + a 4-bit data nibble). It locates the sync gap, estimates the base
  period Te from the short-pulse band, and classifies each pulse short/long within tolerance —
  returning `None` for no sync, too few pulses, or an out-of-tolerance pulse (never a fabricated code).
  Decode only: it never builds or transmits an OOK frame. Golden-vector tests synthesize a stream from
  a known code across several Te values + jitter, and cover the rejections.
- **Eddystone decoder (RX-only).** New pure `ble_beacon.parse_eddystone(service_data)` decodes Google
  Eddystone 0xFEAA service data — the UID frame (namespace + instance + measured power), the URL frame
  (scheme prefix + expansion-code decoding into the full URL), and the TLM frame (battery mV,
  8.8 fixed-point temperature, advertising count, uptime). Returns `None` for an unknown frame, a
  reserved URL byte, or a short buffer — never a fabricated beacon. Decode only. Golden-vector tests
  per frame type (a real `https://www.example.com/` URL exercising a scheme + expansion) + rejections.
- **iBeacon decoder (RX-only).** New pure `ble_beacon.parse_ibeacon(mfg_data)` decodes the Apple
  iBeacon manufacturer-specific data (`4C 00 | 02 15 | uuid[16] | major[2 BE] | minor[2 BE] |
  power[1]`) into its proximity UUID, major, minor, and measured power — returning `None` for any
  non-iBeacon (wrong company id / type / length / short buffer), never a fabricated beacon. Decode
  only: it never authors or advertises a frame. Golden-vector tests (the Apple AirLocate sample UUID,
  big-endian major/minor, signed power) + rejection cases. Ready for a firmware that surfaces raw
  advertisement data; the current BLE pipeline consumes structured fields.
- **Shared domain frame proven general — BLE reuses the WiFi three-panel view.** Extracted the
  three-panel master/detail frame (posture boundary · object table · detail · responsive reflow) into
  a generic `DomainDetailView`; `WifiDomainView` is now a thin specialization of it, and the new
  `BleDomainView` reuses the exact same frame with a `BleDetailPanel` (BLE device name, address,
  resolved vendor + GAP appearance, and an honest tracker flag). `OperateHome` routes both the Wi-Fi
  and BLE tiles to real domain views on the shared frame. Tests assert the reuse (BLE gets the same
  posture boundary + reflow) and the BLE detail fields — the dual-axis frame is general, not one-off.
- **OPERATE HOME screen + Wi-Fi domain panels stack on a compact canvas.** New `OperateHome` composes
  the `DomainGrid` tiles with a `QStackedWidget`: tapping the Wi-Fi tile routes to the real three-panel
  `WifiDomainView`, other domains show an honest "coming soon" placeholder, and a Home action returns
  to the grid — a self-contained screen the app shell embeds without tab-structure coupling.
  `WifiDomainView` now stacks its three panels vertically on a compact canvas (side-by-side when
  roomy). Tests assert the routing, the home/return, and the stacked-vs-side-by-side arrangement.
- **Wi-Fi domain three-panel master/detail view.** New `WifiDomainView` composes the object table
  (center) with a left posture panel and a right `APDetailPanel`. The posture split is a real
  boundary: PASSIVE (Scan) is the default and ACTIVE (Attack) is never one tap — requesting it emits
  `active_authorization_requested` for the host's safety confirm (posture only flips on `confirm_active`),
  strengthening the consent model, not weakening it. Responsive: three panels on a roomy canvas, the
  right detail collapses when cramped and reveals on selection. The `APDetailPanel` shows a selected
  AP's OUI-resolved vendor and its honest security grade. Tests assert the boundary, the collapse/reveal,
  and the resolved detail.
- **Vendor column in the Wi-Fi analyzer table.** Each access point now shows its manufacturer,
  resolved from the scanned BSSID through the bundled IEEE OUI table (`oui.lookup_vendor`) — real
  registry data, blank for a randomized/locally-administered MAC (never a fabricated vendor). Part of
  finishing the WiFi domain-detail table (design brief); the column sits after BSSID, tested against a
  known OUI prefix.
- **Responsive tile grid + OPERATE HOME domain grid.** New `ResponsiveTileGrid`
  widget lays tiles into a `QGridLayout` whose column count tracks the window — a real 1/2/3-column
  reflow driven by the pure `layout_profile().columns` resolver (not a row/stack direction flip). The
  new `DomainGrid` uses it for the brief's OPERATE HOME domain axis (Wi-Fi / BLE / RF-Sub-GHz / 2.4 GHz
  / NFC / GPS-Wardrive / Tools / Settings), emitting `domain_selected(key)`. Tests assert the CLAIM —
  the actual grid column count and each tile's (row, col) cell at compact / regular / expanded widths.
- **Honest 3-tier Wi-Fi security lock in the analyzer table.** The Encryption column now colors each
  network by a factual security grade instead of only flagging open ones — `security_grade()` (pure,
  in `wifi_analyzer.py`): open → red, WEP / WPS / WPA1 → yellow (broken or deprecated; a broken
  co-factor downgrades the whole network), WPA2 / WPA3 → green, and an unreported label stays
  uncolored (we never imply a verdict we don't have). Part of the WiFi domain-detail rebuild (design
  brief); host-tested (each cipher → grade) + an offscreen widget test asserting the per-row cell color.
- **The Devices tab now reflows with the window.** The device
  list / detail split (a horizontal `QSplitter`) turns vertical on a cramped canvas (phone-sized or
  a tiny floating window) and stays side-by-side on a roomy one, so the cyberdeck UI adapts from a
  ~480p touch panel to a 4K desktop. The decision is the pure, Qt-free `device_layout(profile)`
  resolver (unit-tested headless); the widget only maps it to `QSplitter.setOrientation`. Size-driven
  only — it never touches the user's Simple/Pro depth choice. The Flash tab uses the same layout rules.

### Changed
- **Operate Home is now the primary Operate surface (flat→dual-axis migration, step 1).** The dual-axis
  domain-grid instrument moves ahead of the legacy flat Operate (Targets/Control/Macros) in the tab strip,
  and the window now lands on it by default instead of Connect/Devices. The flat Operate action tools stay
  present (they become the ACTIVE posture in the dual-axis end-state); nothing was removed. Last-used tab
  persistence is unchanged. The tab-structure gate was updated deliberately to record the new order + default.

### Consolidated from the 2.0.0-beta prerelease

_These shipped under the `2.0.0-beta` prerelease and are re-cut into 1.9.0 (the 2.0 label was premature)._

- **Offline wardrive channel-coverage planner (`--wardrive-plan`).** Point it at a WiGLE CSV and it reports the
  distinct-network yield per Wi-Fi channel, the coverage curve (how few channels cover most networks), and — for
  running several radios at once — which busiest channels to assign them to. The channel set is derived entirely
  from the capture's own data (no hardcoded {1, 6, 11} prior), so 5 GHz-heavy or region-specific drives plan
  correctly. Read-only, transmits nothing; pure + unit-tested (`src/core/wardrive_planner.py`).
- **CYD panel detection no longer gives up after one missed read.** A single read of the detection probe's report
  can miss it (connected a beat late, the reset pulse raced the sketch's `setup()`, the board hadn't reprinted yet) —
  which looked identical to a blank/unsupported board. Detection now **re-reads the report a couple more times
  (never re-flashing) before concluding**, so a real CYD isn't misreported as unresponsive on a timing fluke. The
  re-read path is non-destructive.
- **Multi-board wardrive now flags a silent radio instead of hiding it.** During a multi-device wardrive, a
  board that opened fine but has produced no data for 20 s is now marked "silent" in the status view (with the
  seconds since its last line) — so a dead, mis-flashed, or idle radio reads as an honest warning, not as a
  healthy board sitting at 0 APs. It's a label only: nothing is stopped, closed, or reconfigured.
- **Correct bootloader flash offsets for ESP32-P4 / H4 / C61.** The per-chip bootloader-offset table only
  special-cased the C5, so the P4 and H4 fell through to the classic 0x1000 default (they need 0x2000, the same
  gotcha as the C5) and the C61 fell to 0x1000 (it needs 0x0). Corrected to match esptool, with a golden-offset
  regression test covering all 11 chip families. Latent-only today (no shipping profile targets those chips), but
  the table is now right for custom-flash / auto-detect. (Real-silicon flash validation stays separately gated.)
- **Better device vendor names.** BLE advertisers now resolve their manufacturer company id to a name
  (e.g. Apple, Google, Samsung) — useful because most BLE devices randomize their MAC, so the usual MAC-OUI
  lookup is blank. And MAC-vendor lookup now understands IEEE's 28-bit (MA-M) and 36-bit (MA-S) sub-blocks
  via a longest-prefix match, so a device in a sub-assigned block resolves to its real vendor instead of the
  block administrator. (Both vendor tables now also ship correctly in the packaged build — they previously
  only worked when running from source.)
- **BLE scans now say what a device IS, not just who made it.** A nameless advertiser that carries a GAP
  "appearance" now shows its class in the Vendor column (e.g. "Heart Rate Sensor", "Mouse", "Keyboard") when
  it has no MAC-OUI or company name — so a randomized-MAC fitness strap or peripheral is still identifiable.
  Added a service/member-UUID name resolver too (180D → "Heart Rate", FEED → "Tile"), ready for callers that
  carry a raw UUID. Unknown values are never given a fabricated name.
- **New: Meshtastic is a real integration, not just a flasher.** Connect a Meshtastic node over USB and CC now
  speaks its protobuf StreamAPI directly: it reads the mesh — your node list (names, hardware model, SNR,
  battery), your channels, and incoming text messages — and lets you send a text on any channel from a
  dedicated Meshtastic panel (the stream device has no text CLI, so this panel replaces the inert command grid).
  The decode/encode is a small dependency-free codec (no new runtime dependency, no protobuf/PyInstaller
  breakage), validated against a real Heltec V3 on 915 MHz. Licensed ISM-band comms — CC relays your typed text
  and the node's own control (want_config / heartbeat / disconnect), and authors no RF frames.
  CC now also reads and labels the node's **LoRa region + modem preset** (e.g. "US/LONG_FAST") in the panel
  status line, decoded from the config the node sends on connect — read-only labeling, never a config write.
- **New: Heltec WiFi LoRa 32 V4 flash support.** The Meshtastic flash profile now offers the `heltec-v4` target
  (ESP32-S3, 16 MB, merged factory bin) alongside the V3, plus `heltec-wireless-tracker-v2`. The V4 uses native
  USB DFU — hold BOOT while connecting for the first full flash.
- **LxveOS bridge: randomized-MAC flag.** The `sta` (client) event now carries a typed `random` flag when the
  firmware sees a client using a randomized or spoofed MAC (the 802.11 locally-administered bit), so the client
  view can distinguish a privacy-randomized device from one exposing its real vendor address.
- **LxveOS bridge: attachable-ops split + sniff telemetry.** The status parser now reads the firmware's new
  `ops_attach` field (how many of the `ops=` third number are attachable, i.e. runnable once an add-on module
  is wired, versus truly unavailable), and the `LXVEOS/1 sniff` frame-type tally event (total / mgmt / data /
  ctrl / misc + channel dwells). The `ops=` third field is relabelled attachable+unavailable to match what the
  firmware reports, so the device panel no longer calls it just "unavailable".

## [1.9.0-beta] (2026-07-21)
A broad feature beta. Backend/serial control only — CC issues firmware CLI commands
and never authors radio frames.
- **New: the bottom terminal echoes everything, and you choose where a line goes.** Every command and every
  device return now surfaces in the always-visible terminal — the typed commands, the Operate console, the
  routed/AutoRouter sends, and a Devices-tab board's replies — not just serial RX. A send-target selector
  (Auto / Device(s) / Computer) lets you pick whether a typed line runs on the computer's tool shell or goes
  to the connected board.
- **New: the Flock map is a real street map.** A real OpenStreetMap street basemap now sits under the camera
  markers instead of a country outline that showed nothing at city zoom. It's built natively (no heavy web
  engine) and works offline — cached tiles render with no network; turn on "Online tiles" once with internet
  to cache your area. The old "work in progress" banner is gone. Online tiles are OFF by default (airgapped).
- **New: wardrive upload to WiGLE and WDG Wars.** From the Wardrive tab, upload your WigleWifi CSV straight to
  your WiGLE or WDG Wars (wdgwars.pl) account — pick the service, set its token in Settings, hit Upload. It
  runs off-thread and leaves the file on disk to retry; the token is validated so it can't leak into a log.
- **New: Terms of Service & Use in Help.** A proper terms dialog (Help ▸ Terms) framing the tool for
  authorized research/lab use, authorized targets only, with the interference/§333 posture and no-warranty /
  liability clauses. It does not assert a specific certification the app can't back up.
- **Changed: the Operate surface is regrouped.** The crowded 8-tab Operate is now the live action loop
  (Targets · Broadcast · Console · Macros); a new **Survey** surface groups the GPS field tools (Wardrive ·
  Multi-Wardrive · Flock Map); and the old Network surface is now **Analyze** (Graph · Cross-Comm · Crack Lab ·
  BLE Analyzer).
- **Changed: much fuller, honest per-firmware command control.** Added the real, documented CLI verbs each
  firmware actually supports and removed the ones that were fake. GhostESP grew from 32 to ~92 verbs
  (connect/recon suite, capture variants, evil-portal management, AirTag/Flipper tooling); Bruce gained its
  real serial-shell verbs; ESP-AT grew to the real Espressif AT set; Marauder gained the Evil Portal group;
  Flipper gained loader control; BlueStress's four dead placeholder commands were replaced with its 15 real
  ones. Firmwares with no scriptable CLI (HaleHound, Meshtastic) no longer present fake command buttons —
  they're flash-and-monitor only. Every offensive verb is danger-flagged so the safety gate is authoritative.
- **New: one canonical captures folder.** Retrieved `.pcap` files, auto-EAPOL `.hc22000`, and Crack Lab's
  Browse now all point at `~/.cyber-controller/captures`, so a just-captured file is one click from the cracker.
- **New: the Settings ▸ Updates card shows the update status.** It reads the running version, when it last
  checked, and whether a newer release is out — so you can see the auto-update check ran instead of guessing.
  The stale "no self-update" copy is corrected to describe the real in-place update.
- **Zooming and panning the network graph.** The graph now stays in view as you zoom (its wheel
  zoom is clamped), and you can drag empty background to pan the canvas while still dragging individual nodes.
- **Fixed: several background-thread and reliability issues from an internal review** — the map-tile fetcher
  and the WiGLE/WDG upload are joined cleanly on close (no crash-on-exit), the street basemap no longer blanks
  on a large 4K/ultrawide monitor, and an upload token with a stray line break is rejected instead of leaking.
- **New: the Auto-detect firmware selector now shows what it detected.** After a board is identified on
  connect, the Devices-tab firmware picker reads "Auto-detect (detected: ESP32 Marauder)" instead of a bare
  "Auto-detect" that scrolled the result off in the terminal. It only claims a detection when there's a real
  identifying banner (never the connect-time default guess), clears when the device disconnects, and the
  auto-vs-forced logic is now index-based so the dynamic label can't desync it.
- **Changed: the Operate console now works on every firmware, not just LxveOS.** Offensive commands
  (deauth, beacon, spam, jam, and the like) used to be permanently blocked on Marauder, ESP32-DIV, GhostESP,
  and Bruce, because the "armed" state they required is only implemented by LxveOS. Those firmwares have no
  arm handshake, so the console now confirm-gates each offensive command (type-to-confirm) instead of
  dead-ending it. It also hides the unusable two-factor arm box on those firmwares, names the command grid
  after the connected firmware, and colors dangerous buttons (amber for lab-only, red for jamming) so they
  read differently from a scan at a glance. LxveOS keeps its two-factor arm lockout. For authorized lab use.
- **New: read-only "Detect chip" — no more "unknown chip" for a classic ESP32.** A "Detect chip" button reads
  the real chip over serial (esptool `chip_id`, no firmware overwrite) and shows it ("Detected: esp32"). CC caches
  the confirmed chip and prefers it over the USB-VID guess for the firmware-compatibility hints, so a classic
  ESP32 on a shared CP210x/CH340 bridge is no longer treated as an unknown chip. First step of the auto-detect
  hardening; validated on real ESP32 hardware.
- **Fixed: LxveOS is auto-detected on connect.** The connect-time probe also sends `status` (LxveOS answers with
  its `LXVEOS/1` identity line, which classic Marauder's `help` reply doesn't reveal), and the firmware-signature
  matcher now recognizes LxveOS, so an LxveOS board is identified and routed to its own parser instead of staying
  on the provisional Marauder default.
- **New: a BLE Analyzer view.** A firmware-agnostic Bluetooth analyzer that reproduces the on-device
  view — a live RSSI-over-time graph plus a de-duplicated device table — so one view serves every BLE
  firmware (Marauder / GhostESP / Flipper / HaleHound / ESP32-DIV / LxveOS). Built on a Qt-free,
  unit-tested `BleAnalyzerModel` and fed by a guarded event tap on the ingestor's parsed-event stream,
  so it also sees LxveOS `addr`-keyed adverts (with tracker/company) that the mac-keyed target pool drops.
  Awareness-only; it transmits nothing.
- **New: +8 LxveOS passive detectors in the CC command catalog.** Synced the CC bridge with the new
  LxveOS CLI verbs — `blewardrive`, `pwnwatch`, `flipper`, `meta`, `skimmer`, `flock`, `surveil`,
  and `watch` — so the palette, `features` surface, and Operate command grid mirror the real device. All
  eight are passive detectors (no emitter), marked danger-free.
- **Fixed: LxveOS BLE adverts now reach the target pool / AutoRouter.** The `ble_found` routing branch
  read only `mac`; LxveOS keys its BLE address as `addr`, so those detections never became pool targets.
  It now accepts `mac` or `addr`, matching the analyzer's firmware-agnostic key handling.
- **Fixed: 'Detect board' no longer switches you off a firmware that already supports the panel.** Running
  CYD detection while a display-capable profile is selected (e.g. LxveOS, which supports the 3.5" and 2.8"
  CYDs) now keeps that profile and points you at the matching board, instead of silently jumping to Marauder
  and dropping your panel choice. Detection still steers to Marauder from a profile that can't flash a display.
- **The download cache now uses the URL as its key.** Two releases that
  ship an identically-named asset (a new version of the same firmware, or a different firmware's `firmware.bin`)
  no longer collide in the cache — a mismatch re-downloads instead of flashing the first one's stale bytes.
- **Fixed: the offline vault caches the right image.** It now honors a profile's asset-match excludes when
  choosing which build to store, so it can't cache an app-only/OTA image that the offline flash would then
  write at 0x0 without a boot chain.
- **Fixed: refreshing the port list keeps your selected port.** Clicking Refresh (e.g. after plugging in another
  board) no longer silently reselects the first device, which could point the next Flash at the wrong board.
- **Fixed: Multi-Wardrive no longer silently erases a previous drive's CSV.** The output defaults to a
  timestamped file under your home directory (not a reused `multi-wardrive.csv` in the working dir), and a
  second drive rolls over to a fresh sibling name instead of truncating the first. A board or GPS that fails
  to open is now shown in the tab instead of just never appearing as started.
- **Fixed: a recorded macro is tagged with the port's firmware.** Record now stamps the macro with the
  selected board's firmware (so replay uses the right parser and line terminator) instead of the generic
  "any".
- **Changed: honest labels on controls that promised more than they did.** The Broadcast firmware picker's
  "Auto-detect" — which only cleared a forced firmware and never re-probed — is now "Clear forced firmware";
  the Flash tab's "Enable Dead Man's Switch" is "Provision Dead Man's Switch (host-side)" (the GUI provisions
  the host bundle; flashing the gate to the device is the `--deadman-setup` CLI); and the Nodes banner no
  longer claims attach/detach "isn't wired up" — it works over a connected gateway, only over-the-air node
  discovery is still pending. The dead File ▸ New/Open/Save Session menu (whose Ctrl+S was a data-loss trap)
  is removed.
- **Fixed: the Firmware Vault says WHY an app-only firmware can't be cached.** 'Download to Vault' on the
  flagship Marauder (and the other app-only 'multi-file-offsets' profiles) used to fail every time with a bare
  'download failed' you'd retry forever; it now states the real reason up front — that firmware needs a full
  boot chain the offline vault can't store, so flash it online instead.
- **Fixed: 'Check for Updates' no longer claims an empty vault is up to date.** On a fresh vault with nothing
  cached it now says "no firmware cached yet" instead of "all cached firmware is up to date."
- **Fixed: an NFC clone reaches the safety confirm gate.** `nfc … clone <UID>` (copying an access credential)
  now classifies lab-only and prompts to confirm, matching what the command catalog already documented.
- **Fixed: phantom command buttons removed from Marauder and GhostESP.** Both catalogs were audited against the
  firmwares' own source (Marauder `CommandLine.h`, GhostESP-Revival `commandline.c`) and the verbs the device
  silently ignored were corrected: Marauder's `sigmon` is really `foxhunt` and there is no `deselect` (clear a
  selection with `clearlist`); GhostESP's `airtag scan` / `bletrack` / `led set` / `flipper bt` are really
  `aerialscan` / `trackgatt` / `rgbmode` / `blebridge`, and `probe` / `bleskimmer` / `setch` / `getch` /
  `flipper gps` have no firmware equivalent and were dropped. Every remaining verb in both catalogs is now a
  real command the firmware accepts.
- **Fixed: two more honest-capability corrections.** A "BLE Scan" fan-out no longer runs a no-op on a Flipper
  (its `bt info` shows adapter info, not a nearby-BLE scan, so a Flipper is now honestly skipped); and a
  passive Flock-You detector is no longer sent an unsolicited `help` probe on connect — it's marked no-CLI
  like the other receive-only detectors.
- **Changed: Broadcast and Console no longer overlap.** They each showed a per-device command grid — the
  "which one do I use?" confusion. Broadcast is now the pure fan-out, renamed **All Devices** (one intent runs
  on every connected radio at once), and Console is the single-device deep control, renamed **Control** (force
  a firmware, run that firmware's own commands, two-factor arm gate). One clear job each, and no capability is
  lost — the force-firmware picker moved to Control.
- **Fixed: status labels scale on high-DPI displays.** The Devices/Control status labels and the access-gate
  header used hardcoded pixel font sizes that don't scale with the system font/DPI; they now use point sizes on
  the same scale as the rest of the theme.
- **Fixed: stock ESP32-DIV is honestly touch-only.** The stock cifertech ESP32-DIV is operated from its own
  touchscreen and takes no serial commands, but CC offered ~60 phantom serial buttons for it and wrote an
  unanswerable probe on connect. Stock is now modeled as a no-CLI device — no probe, no phantom buttons — and the
  Console shows a clear "touch-operated; flash the ESP32-DIV serial fork to control it from here" note. The full
  serial command set lives on the ESP32-DIV serial fork (which keeps the ESP32-DIV name), reachable once flashed.
- **New: per-operation Help + a live stat grid on the BLE Analyzer (Biscuit-inspired).** The BLE Analyzer now has
  a "?" Help sheet that plainly explains what it does (advertisement capture, live RSSI graph, de-duplicated
  table, tracker detection) and a color-graded stat grid (Present / Seen / Trackers / Named / Strongest). This is
  the first surface built on a new reusable card→detail widget set (`biscuit.py`) — operation card, detail view
  with Start/Stop + mode segment + stat grid, and the Help sheet — that more surfaces will adopt.
- **New: the BLE Analyzer can start/stop a scan itself.** A Start/Stop pill runs a BLE scan on every connected
  BLE-capable device by sending each one its OWN native BLE-scan verb through the same shared broadcast engine the
  Console and All-Devices tabs use — so a scan started here shows up in the persistent terminal and is the same
  action as starting it elsewhere. Start is disabled (with guidance) when no BLE-capable device is connected. CC
  transmits nothing itself; it only issues the firmware's own scan/stop command.
- **The Devices tab uses the shared theme colors.** The ~19 hardcoded hex colors
  scattered through the Devices tab now reference the single theme palette (three previously ad-hoc colors — a
  dim grey, an amber alert, and an error-hover — were promoted to named tokens), so the theme has one source of
  truth and can be re-skinned in one place. Same rendered look, cleaner internals.
- **Fixed: the firmware auto-detect label no longer claims a false detection.** The Devices firmware picker used
  to append "(detected: ESP32 Marauder)" whenever *any* probe reply arrived — even when the reply didn't identify
  Marauder — so an unrecognized board falsely read as detected-Marauder. It now only names a firmware when the
  probe banner actually identifies it; otherwise it stays a plain "Auto-detect."
- **Fixed: a flash locks the other serial buttons.** During a flash, Backup / Erase / Detect board / Detect chip
  stayed clickable — starting a competing serial op on the same port mid-flash could corrupt it. They're now
  disabled for the duration and re-enabled when the flash finishes.
- **Changed: tab-name references + BLE Analyzer help follow the rename.** After the Broadcast→"All Devices" /
  Console→"Control" rename, a few in-app pointers still said the old names; they now match. The BLE Analyzer's
  Help sheet documents every stat tile (added Trackers and Named).
- **Changed: empty screens now tell you what to do instead of sitting blank or dead.** A pass over the
  connect-first surfaces: the Control tab shows "connect a device on the Devices tab" instead of an empty command
  grid; the All-Devices broadcast tab says why every button is greyed when nothing is connected; the BLE Analyzer's
  idle header distinguishes "no BLE device connected" from "connected, just not scanning"; a disabled offensive-TX
  button's tooltip now points at the arm gate that unlocks it; the Nodes tab shows a "provision one to start" hint
  on an empty table and a clear "select a node first" note instead of silently ignoring a click with no selection;
  the Targets right-click menu distinguishes "no device connected" from "no actions for this target"; the
  Multi-Wardrive board list shows a "no boards connected — open one on the Devices tab" placeholder instead of a
  blank box; and the graph hint mentions double-click-for-commands. Same features — they just explain themselves now.
- **New: the command palette reaches every sub-view.** Control, BLE Analyzer, Crack Lab, and Manage Nodes are now
  jump-to entries in the Ctrl+K palette, so a grouped sub-tab is one keystroke away instead of a surface-then-tab hunt.

## [1.8.0] (2026-07-15)
Feature release: first-class support for **LxveOS** (the LxveAce security-panel firmware), a new
**Operate console** for single-device control, a passive **network-intel** pass on the Targets surface,
and a broad security + reliability hardening sweep. Backend/serial control only — CC issues firmware CLI
commands and never authors radio frames.
- **New: LxveOS is a first-class firmware.** Recognize, flash (from the rolling `ci-latest` channel, a
  merged single image at `0x0`), and control LxveOS boards end-to-end. CC speaks the `LXVEOS/1` serial
  protocol — status / info / caps parsing, the full command catalog behind an `agree` ACK-gate and a
  two-factor `arm` state, live device identity + runtime-capability chips decoded from the caps bitmask,
  and an `airspace` occupancy snapshot surfaced as a Devices-tab tile. Flash + boot + status framing
  validated on real ESP32 silicon.
- **New: an Operate console.** A single-device, button-driven control surface with a telemetry header, a
  prominent SAFE/ARMED lamp, a two-factor arm toggle, and a per-firmware, category-grouped command grid.
  Offensive transmit verbs stay disabled until the device is actually ARMED (the TX-lockout invariant);
  it's a read-only, poll-driven view that opens no serial connection of its own.
- **New: passive network intel on Targets.** Scanned devices are labelled by manufacturer (OUI → vendor),
  a passive channel-occupancy survey shows how busy each channel is, and a target-freshness summary flags
  how recently each was seen — all passive (no probes), exposed on the web remote too (`/api/channels`,
  `/api/freshness`).
- **New: firmware-variant (board) picker on the web flash page.** Pick the exact board build; the chosen
  variant is forwarded to the flash, so a board whose default asset targets a larger flash is no longer
  forced onto the non-booting default.
- **Improved: CYD board-detection actually applies its result.** A "Detect board" result now pre-selects
  the detected panel variant even when Marauder is already the chosen profile — previously the pick was
  silently dropped and Flash wrote the generic ILI9341 default over the panel just identified.
- **Improved: the Crack Lab's JSON export is reachable.** The capture-log export offers CSV *or* JSON
  (the JSON writer existed and was tested, but only CSV was wired up).
- **Security:** `/api/flash` is now per-IP rate-limited like the other command actions; the session cookie
  is forced Secure behind an upstream TLS proxy (`CC_WEB_COOKIE_SECURE`); a non-dict JSON body can no
  longer 500 an endpoint; serial-parser regexes are bounded against ReDoS; the firmware-catalog signature
  check gates on a *good* (non-revoked / non-expired) GPG signature; two AES-GCM nonce-reuse paths in
  per-node provisioning are closed; a truncated download is rejected instead of trusted; a non-ASCII
  CSRF token fails closed to a clean 403 instead of 500-ing the endpoint; and the offline firmware
  vault honors a tag pinned in a profile's URL, so a rolling-prerelease firmware (LxveOS `ci-latest`)
  is cached from the release it points at rather than silently resolving to `/releases/latest`.
- **Fixed — capture / crack accuracy:** an AVS (link-type 163) capture is parsed instead of read as empty;
  a 4-way handshake Message 4 is no longer misclassified as Message 2; wordlists split on any CR/LF and
  reuse the PMK per ESSID salt; a fabricated aircrack ESSID result and MAC-less "phantom" OUI resolutions
  are eliminated; offensive macros are arm-gated via the safety classifier, not a fixed prefix list.
- **Fixed — parsers & UI:** Marauder / GhostESP parser corrections (a crafted BLE name can't be misrouted
  to an AP, BSSIDs are case-canonicalised, multi-line scan output parses); BlueJammer control is serialised
  through one FIFO worker and can't outlive shutdown; port scans and heavy table rebuilds are moved off /
  coalesced on the GUI thread; Connect/Disconnect and Targets-Clear give honest feedback; an honest
  "source-only" message when a firmware ships no flashable binary.

## [1.7.2] (2026-07-12)
Feature release: the Crack Lab now keeps a live, exportable log of every WPA handshake / PMKID your
devices capture, and ties a targeted deauth to the handshake it produces. Backend correlation only —
CC issues firmware CLI commands and never authors radio frames.
- **New: an auto-populating "Captured handshakes" list in the Crack Lab.** Every handshake / PMKID a
  connected device reports appears the instant it's captured, carrying all its metadata (SSID, BSSID,
  channel, client MAC, EAPOL vs PMKID, RSSI, source device + firmware, and the on-device `.pcap`/`.hc22000`
  path). Double-click a row to load it straight into the cracker; when a crack succeeds, the recovered key
  is written back onto that record and the row turns green.
- **New: export the capture log to CSV or JSON.** One button writes the whole log to a spreadsheet-safe CSV
  (every attacker-influenced field is neutralised against CSV-injection) or JSON. Recovered passwords are
  included (the crack flow is consent-gated) — the dialog says so.
- **New: smarter deauth capture-confirm.** Firing a targeted Deauth AP now arms a short window; if a
  handshake for that AP is captured inside it, CC logs a first-class "handshake captured — deauth confirmed"
  line (and an honest "no handshake within the window" if none arrives). Non-deauth capture actions are
  labelled accurately, never as a deauth.
- **Reliability:** a later unrelated capture file can no longer overwrite an earlier handshake's saved-file
  reference; a single handshake that also writes a `.pcap` is counted once, not twice; a recovered key can
  no longer be mis-attributed to a capture you're no longer cracking; timeout notices fire with correct
  timing. (Found and fixed via an adversarial red-team of the new pipeline.)

## [1.7.1] (2026-07-12)
Live tests of 1.7.0 caught two regressions. This patch fixes both and leaves the feature set unchanged.
- **Fixed: the Devices-tab Connect/Disconnect buttons did nothing.** The buttons act on the selected device,
  but the list never auto-selected a row after a scan — so the active port stayed empty and clicking
  Connect/Disconnect silently no-opped. The list now auto-selects the first device when nothing is active,
  so the buttons work immediately after a scan (a device you've explicitly picked is still respected).
- **Fixed: the Network graph went stale after reflashing a board.** The graph only refreshed on target
  (scan-result) events and never on device changes, so a reflash (disconnect → reconnect, often re-detected
  with new firmware) left it frozen. It now also refreshes when the connected-device set changes, so it
  self-heals across a reflash — while still preserving any layout you dragged.

## [1.7.0] (2026-07-11)
- **Renamed the "Wi-Fi Audit" tab to "Crack Lab."** The tab is the full offline handshake→convert→crack
  pipeline (capture → `hcxpcapngtool` → `hashcat`/`aircrack-ng` + wordlists), so the name now reflects what it
  does. Same consent-gated, dictionary-only behaviour; only the label + code symbols (`crack_lab_tab.py` /
  `CrackLabTab`) changed, and the tab gained an icon (an open padlock).
- **Crack Lab now has a BUILT-IN native WPA/WPA2 cracker — works out of the box, no external tools.** WPA-PSK
  dictionary cracking is standard crypto, and Python's `hashlib.pbkdf2_hmac` is C/OpenSSL, so CC cracks
  natively (`src/core/native_crack.py` + `wpa_capture.py` — CC's own PMKID/handshake extractor). Validated
  against the canonical IEEE 802.11i PMK vectors + hashcat's own mode-22000 example. It is the default engine,
  needs no install, and there is nothing for antivirus to flag; hashcat/aircrack-ng are optional accelerators
  (detected if installed, or an opt-in bundled aircrack pack behind a transparent, consented Windows Defender
  exclusion). Dictionary-only, consent-gated, verify-never-fake.
- **The bottom terminal is now a unified activity console + a tool shell.** It reflects everything going on —
  flashing (incl. every esptool line), command execution, broadcasts, crack runs, macro playback — via a new
  `ActivityLog` bus, not just serial RX. It also runs the crack tools with their FULL command line: type
  `aircrack-ng …` / `hashcat …` and it runs the bundled/installed tool, streaming output (scoped to known
  tools; `stop` kills it). The serial path + anti-forgery html-escaping are unchanged.
- **A small offline WPA wordlist core is bundled** (SecLists MIT subset, hash-verified) so a first crack works
  with zero download; larger lists still install on demand.
- **Operate ▸ Broadcast — per-device sections + force-any-firmware.** Keeps the universal fan-out row and adds
  a section per connected device: a force-to-any-firmware picker (exposing that firmware's command set even if
  it may not run on the hardware — full manual control), capability chips, and per-device buttons. Everything
  populates reactively (new `DeviceManager.set_firmware` + `on_device_changed` event; the Devices tab and
  Broadcast now stay in sync, and a force survives re-autodetect). Dropped the dead `MESH_RELAY` phantom button.
- **Flock Map: a "Work in progress" banner + a launch-render fix.** The map (and the Network graph) framed
  against a not-yet-sized viewport at construction and opened at the wrong scale until a manual resize; they
  now re-fit correctly on first paint.
- **Resizeable-tab walkthrough + a whole-app performance pass.** Non-scrolling tabs are wrapped in scroll areas
  so controls never clip on a small/deck window; the 8 per-tab refresh timers now run only while their tab is
  visible (a backgrounded tab costs ~0), and the Network graph defers its rebuild while hidden.
- **Reskin: `colors.py` is now the single palette source of truth** (the QSS uses `${TOKEN}` placeholders it
  substitutes), and the off-brand acid-green (`#39FF14`) splash is fixed to the LxveAce violet accent.
- **"Check for Updates" in the Firmware Vault.** The vault could cache firmware and flash offline, but
  `FirmwareVault.check_updates()` (one GitHub API call per *cached* profile, SSRF-allowlisted) was
  CLI-only — no way to ask "is any of my cached firmware outdated?" from the app. Added a **Check for
  Updates** button to the Flash tab's Firmware Vault card: runs the check off the UI thread and reports
  each outdated profile ("cached X → latest Y") or "all cached firmware is up to date" in the flash log.
  Read-only — reports what's stale, downloads nothing.
- **Flash tab now routes a picked Meshtastic UF2 board to the uf2 backend.** The 1.7.0 Meshtastic
  UF2 family (nRF52840 / RP2040 / RP2350) added the resolver + engine dispatch, but the Flash tab only
  set `profile.variant` — not `profile.chip` — so a picked RAK4631/Pico2 kept `chip=auto` and fell
  through to esptool (which can't write a `.uf2`). The tab now recovers the picked variant's chip and
  sets it when the variant is a UF2-family board, so the engine's `_uf2_family_backend` routes it
  correctly; esptool variants keep chip auto-detect untouched. (Physical drag-drop still HW-gated.)

### Known limits in 1.7
1.7.0 shipped with 2107 tests passing. I chose to release the core while work continued on these items.
- **The Flock offline map** rides along behind a "work in progress" banner. The scanning → Targets → network-graph flow
  is done; the map's polish is what's next.
- **Native cracking covers WPA/WPA2-PSK.** WPA3/SAE (and the AES-CMAC handshakes) route to hashcat for now — native
  support arrives once the test vectors are locked down. Nothing is silently mis-verified: an unsupported handshake says so.
- **Stopping a bundled external tool** (aircrack-ng / hashcat) ends the run but can let the tool finish its current chunk;
  the native engine — the default — stops instantly. Tightening the external-tool stop is on the list.
- **The one-click bundled-aircrack install** is checksum-verified but hasn't had a fresh-machine end-to-end pass yet. You
  never need it — native cracking is built in — and that path gets its real-machine pass next.

More lands as it's ready.

## [1.7.0-beta] (2026-07-09)

_Beta. Multi-firmware release: the offline Wi-Fi crack pipeline + wordlist manager, the BlueStress and ESP-AT
firmware integrations (44 profiles), the nRF BlueNullifier 2 study target, auto-detect per-firmware parser
routing, and a full firmware-integration audit + honesty pass._

### Changed
- **Auto-detect now routes every firmware to its own parser, not always Marauder (1.7.0 multi-firmware).**
  With the firmware selector on "Auto-detect", the Devices tab used to parse every non-Flipper board with the
  Marauder grammar — so a GhostESP / Bruce / HaleHound / ESP32-DIV / BW16 / Meshtastic device ran through the
  wrong parser and wouldn't populate the target pool or expose its own command set. Two parts: (1) auto-detect
  now prefers a real detected firmware (from the device's detected id or its probe banner) over the Marauder
  default; (2) on a never-probed board — where the parser is chosen at connect, before the reply comes back —
  the connect-time handshake now **re-detects and hot-swaps the cross-comm ingest parser** to the firmware it
  actually found, so scans start populating on the right firmware without the user pre-probing or picking
  manually. An explicit (non-Auto) firmware choice is always honoured and never overridden.

### Added
- **Sniffle BLE 4.x/5.x sniffer + the new `cc2538_bsl` flash backend (45 profiles).** New `cc2538_bsl`
  backend wraps `cc2538-bsl` to flash TI CC13xx/CC26xx parts over their ROM serial bootloader (prefer the
  sultanqasim fork for the CC2652P reset fix) — the first backend that can drive a TI dongle, and it unlocks
  the whole CC2652P / Z-Stack / CatSniffer ecosystem. First consumer: `sniffle` (nccgroup/Sniffle, GPL-3.0),
  a BLE link-layer sniffer (follow connections, decode extended advertising, relay to Wireshark) on the SONOFF
  CC2652P USB Dongle Plus (+ CatSniffer V3). Intel-HEX (self-addressed), so app-offset/baud stay `verify:`;
  `danger="lab-only"` (active scan + connection-follow + link-layer relay/MITM — labelled, never blocked). The
  backend is argv/flow unit-tested (golden argv locked); real-hardware validation of the BSL flow is pending.
- **Z-Stack Coordinator + CatSniffer V3 profiles (47 profiles) — the cc2538_bsl backend's 2nd/3rd consumers.**
  `zstack_coordinator` (Koenkk/Z-Stack-firmware — Zigbee 3.x coordinator/router for CC2652/CC1352 dongles like
  the Sonoff ZBDongle-E; `danger=""`, a legit-protocol radio; per-board `.zip` wraps one `.hex`) and `catsniffer`
  (ElectronicCats CatSniffer V3 — passive 802.15.4/Zigbee/Thread/BLE/sub-GHz sniffer; CC1352P7 radio via
  `cc2538_bsl` + RP2040 bridge via `uf2`; `danger=""`). CatSniffer's `asset_match` is scoped to the sniffer build
  and `exclude_regex` drops the bundled airtag_spoofer (active TX). Offsets/SHAs `verify:` until real-hardware.
- **Meshtastic coverage expansion — ESP32 board-list refresh + nRF52840/RP2040/RP2350 UF2 support.**
  Item A (esptool, existing backend): pruned four dead ESP32 slugs (`tbeam0_7`, `heltec-v1`, `heltec-v2_0`,
  `heltec-v2_1` — verified absent from the 2.7.26 manifest, so they were advertised-but-unflashable),
  refreshed the stale `esp32c3` slugs to `heltec-hru-3601` / `heltec-ht62-esp32c3-sx1262`, and added
  `esp32s3` boards (t-deck-pro, station-g3, tlora-pager). Item B (drag-drop): the profile now declares a
  `chip_uf2_boards` family for the nRF52840 / RP2040 / RP2350 boards (RAK4631, T-Echo, Nano G2 Ultra,
  Pico2, …). A new resolver expander emits their `.uf2` members (never the `.hex`/`-ota.zip` the same zip
  carries), each tagged `flash_method="uf2"`, and the flash engine routes a selected UF2-family chip to the
  (existing) `uf2` backend instead of esptool — so CC never tries to esptool-write a `.uf2`. The legacy
  `MeshtasticProfile` equivalence oracle was kept in lockstep. No new profile file (count unchanged); the
  physical BOOT-drive drag-drop stays HW-gated pending a real RAK4631 / Pico2.
- **nRF Sniffer for 802.15.4 profile — `nrf_dfu` extended to wrap a raw `.hex` (49 profiles).** `nrf802154_sniffer`
  (nordicsemi/nRF-Sniffer-for-802.15.4, NOASSERTION) — passive IEEE 802.15.4 / Zigbee / Thread capture into
  Wireshark (extcap plugin) on the nRF52840 Dongle (PCA10059). Receive-only, `danger=""`. Unlike Chameleon/RNode
  (which ship a ready DFU `.zip`), this ships a **raw `.hex`**, so the `nrf_dfu` backend now runs a pkg-generate
  pre-step first — `nrfutil pkg generate --hw-version 52 --sd-req 0x00 --application <hex>` (classic pc-nrfutil) or
  `adafruit-nrfutil dfu genpkg --dev-type 0x0052 --application <hex>` (the fork) — then flashes the generated
  package. Firmware is in-tree (empty release assets), so the resolver uses `pinned_release` + a pinned-commit
  `raw.githubusercontent.com` URL; the vendor `.hex` is fetched from origin, never re-hosted. Only the dongle is
  CC-flashable (the DK boards need J-Link/SWD). Offsets/SHA/pinned-commit `verify:` until a real dongle flash.
- **PortaPack Mayhem SDR firmware + the new `hackrf_spiflash` flash backend (48 profiles).** New `hackrf_spiflash`
  backend drives HackRF's libusb SPI-flash vendor command (`hackrf_spiflash -R -w <bin>`) — HackRF is
  libusb-addressed, so no serial port; `-R` resets into the freshly written firmware. First (and only) consumer:
  `mayhem` (portapack-mayhem/mayhem-firmware, GPL-3.0) — the flagship HackRF One / Pro / PortaRF PortaPack
  firmware. Whole-flash raw image from `0x0` (no app-offset math); the flashable `.bin` is a **ZIP member** inside
  `FIRMWARE_mayhem_vX.Y.Z.zip`, so the resolver zip-extracts and picks the per-board member (hackrf 1 MB /
  portarf 2 MB / hpro 4 MB). `danger="illegal-tx"` — genuinely dual-use (large legit RX side: ADS-B, POCSAG/ACARS/
  APRS, TPMS, spectrum recon) but bundles TX apps on protected/emergency bands; **label-and-warn, never block —
  CC flashes firmware only and authors no TX payload**. Optional DFU-unbrick sub-flow reuses CC's existing `dfu`
  backend (`1fc9:000c` `hackrf_usb.dfu`). Offsets/SHAs `verify:` until a real HackRF One flash.
- **Wi-Fi Audit tab — the reachable UI for the offline WPA key-recovery pipeline (1.7.0).** The
  `crack_pipeline` + `wordlist_manager` engines were finished + unit-tested but had **no user-facing entry
  point**; a new **Wi-Fi Audit** sub-tab (Operate surface) wires them end-to-end: capture picker →
  live tool-presence check (`detect_tools`) → wordlist picker (installed / BYO / catalog) → **a per-run
  consent affirmation that is never bypassed** (`consent_prompt_text`) → convert (`hcxpcapngtool`) + crack
  (`hashcat` mode 22000 `-a 0` **or** `aircrack-ng`) in a background `QThread` with streamed output + parsed
  result. Dictionary-only (no brute force), and it bundles/installs **no** cracking tools. New
  `tests/test_wifi_audit_tab.py` smoke/integration test drives the surface headless + asserts the consent
  gate blocks a declined run.
- **Round-2 firmware expansion — first two nRF52840 profiles (44 profiles).** `rnode_nrf` (markqvist RNode
  Firmware for RAK4631 / T-Echo / Heltec-T114 — Reticulum LoRa transport, `danger=""`) and `whad_butterfly`
  (whad-team ButteRFly multi-PHY BLE/Zigbee/ESB/Unifying/Mosart/ANT research fw, `danger="lab-only"`). These
  are the **first shipped consumers of the built-but-unused `nrf_dfu` and `uf2` backends** (RNode-nRF flashes
  a whole Nordic legacy-DFU `.zip` via adafruit-nrfutil; ButteRFly offers both a Nordic-dongle `nrf_dfu` path
  and a Makerdiary-MDK `uf2` drag-drop path). Offsets/SHAs stay `verify:` until a real-hardware DFU/UF2 flash
  confirms them (the `nrf_dfu` backend has zero prior HW-validated consumers — that gate is load-bearing).
- **ESP-AT (Espressif) — AT-command Wi-Fi/BT modem firmware profile + parser (1.7.0, bonus).** New `esp_at`
  flash profile + `EspAtProtocol` (`text-cli`, CRLF line-ending) integrate Espressif's official ESP-AT firmware,
  which turns an ESP32 into an AT-controlled Wi-Fi/BT modem. **SAFE** (`danger=""`) — a modem firmware with no
  offensive/RF-attack transmit surface; the parser exposes only read-only AT helpers (`AT` ping, `AT+GMR`
  version, `AT+CWLAP` Wi-Fi scan, `AT+CWMODE?` mode query, `AT+CIFSR` IP/MAC) and parses `OK`/`ERROR`/`busy`
  status, the boot `ready` banner, and structured `+<CMD>:<payload>` responses. The factory image is a merged
  single bin flashed at 0x0 (bench target: ESP32-WROOM-32 on ESP-AT v2.4.0; also S2/S3/C3). **Resolver deviation
  (reality-forced):** Espressif ships the prebuilt bins as per-module ZIPs on `download.espressif.com` (its
  GitHub Releases carry no `.bin` assets), which is outside CC's GitHub-only SSRF fetch allowlist — so the
  profile uses the **`local` resolver** (same model as `custom`): CC flashes the factory bin you extract from the
  official ZIP via the shared local-`.bin` path rather than auto-downloading it. The AT command channel is UART1
  by default; the ROM boot log stays on UART0. Suite green.
- **BlueStress — in-house gated RF-disruption firmware + CC control (1.7.0). STAGED / preview.** New `bluestress`
  flash profile + `BlueStressProtocol` (`text-cli`) integrate LxveLabs' own ESP32+nRF24 firmware (GPL-3.0, derived
  by subtraction from wirebits/nrfBlueNullifier + smoochiee's Noisy-boy), which — unlike the fire-on-boot
  upstream jammers — **boots idle** and exposes a real serial CLI, so CC can honestly present a *gated* operate
  surface instead of a no-op. `get_commands()` returns exactly `Status`/`Bands` (safe) + **`Flood`** (carries
  `danger="illegal-tx"` → consent gate) + **`Off`** (cease is always reachable, ungated). Lab-only / illegal to
  operate on air (FCC 47 U.S.C. 333). **STAGED: the LxveLabs/BlueStress repo + build are not yet published, the
  profile's SHA-256 digests are placeholders, and `verify_sha256` refuses to flash — so it is listed but NOT
  flashable in this build.** When published, CC will flash a pinned SHA-256-verified image and only key/steer/stop
  the upstream engine — it authors no TX and adds no RF power. **Safety hardening:** `"flood"` added to the
  command-string illegal-tx set so a hand-typed `flood <band>` is gated even if it misses a CommandInfo lookup,
  while a *description* containing "flood" (e.g. "probe request flood") deliberately stays lab-only via a new
  `_DESC_ILLEGAL_TX_KEYWORDS` split (no over-flagging of deauth/beacon/probe-flood descriptions). Firmware +
  how-to guide live in `command-center/projects/bluestress` (SAFE-by-default build; the RF primitive is upstream
  wirebits/nRF24, wrapped verbatim behind an owner seam). Suite green (2001 passed). New `nrf-bluenullifier2` profile flashes
  wirebits/nrfBlueNullifier's nRF24L01 variant (a 2.4 GHz jammer — **LAB-ONLY, illegal to operate under FCC
  47 U.S.C. 333**) as a study target, exactly like BlueJammer-V2: CC flashes and exposes **no operate/transmit
  control**. The prebuilt bins are committed in the repo tree (no Release), so they're fetched **pinned to a
  commit SHA** from raw.githubusercontent.com and **SHA-256-verified** before flashing, never vendored. It has
  **no serial interface at all** (fire-on-boot), so the paired `nrf-bluenullifier2` parser is an honest no-op
  (`controlmap` driver, empty command list) rather than a fabricated control surface. Gated `illegal-tx`
  (label-never-block). Build/wiring guide lives in the private ops repo. Real-hardware flash pending the HW gate.
- **WPA/WPA2 + PMKID offline-crack pipeline — core engine (1.7.0).** New `src.core.crack_pipeline`: the host-side
  offline half of the Wi-Fi audit flow that turns a capture you made (PMKID or a full 4-way handshake) into a
  recovered passphrase via your own installed hashcat (mode 22000) or aircrack-ng. **Dictionary-only** by design —
  it never constructs a mask/brute run (`-a 3`), and a test locks that invariant. **Nothing is bundled**: the GPL
  tools (hcxtools/hashcat/aircrack-ng) are detected on PATH and shelled out to; a missing tool gives an honest
  "install it" message, never a fake result. **Consent-gated** with a per-run authorization affirmation on top of
  the first-run legal disclaimer, and **verify-never-fake** — "no handshake in this capture" and "key not in your
  wordlist" are surfaced plainly, and a hashcat hit is read back from the potfile, never asserted. Pure argv/parse
  core is fully unit-tested (17 tests, no hardware, no tools required to run the tests). The Devices-tab UI panel
  and the capture-file retrieval step land next; see `command-center` design doc 08.
- **Wordlist manager for the crack pipeline — install prepackaged or bring your own (1.7.0).** New
  `src.core.wordlist_manager`: because the cracker is dictionary-only, the wordlist *is* the tool. The operator
  can **install a prepackaged list** from a small curated catalog (WPA-specific probable lists, a 10k general
  list, and the classic rockyou) or **use their own** file. Nothing is bundled — prepackaged lists are downloaded
  **on explicit opt-in** from pinned upstream sources (SecLists at a fixed commit SHA; rockyou from the canonical
  naive-hashcat release asset) and **integrity-checked before install**: entries we could pre-hash carry a real
  SHA-256 that must match; the one we could not (140 MB rockyou) is size-verified with a loud "integrity not
  pre-pinned" warning — a made-up hash is never shipped, and a mismatched/rotated download is deleted, never
  installed. Pure catalog/verify/scan core is fully unit-tested (24 tests, no network); the urllib download is the
  thin best-effort layer. Feeds the crack UI's wordlist picker (`scan_installed`) plus a BYO path.
- **Scan-to-export: "Export CSV…" on the Targets tab (1.7.0).** A button in the Targets toolbar writes *every*
  target seen this session — APs, clients and BLE devices from the shared pool — to a CSV file
  (type, SSID, MAC, RSSI, channel, device source, encryption, vendor, first/last seen). It exports the whole
  pool regardless of the search box or the Live-view filter ("scan to export all"). Untrusted SSIDs/vendors are
  run through the same OWASP CSV-injection guard the wardrive logger uses, so a malicious network name can't
  smuggle a spreadsheet formula; numeric RSSI/channel stay raw. Empty pool shows a friendly "run a scan first".
- **"Live view" toggle on the Targets tab (1.7.0).** A checkbox in the Targets toolbar. Off (default) the table shows
  everything discovered this session, exactly as before. On, it filters down to targets seen in the last 45 seconds —
  "what's currently in range" — and rows age out on their own as they go stale (the 3s refresh re-evaluates freshness).
  It combines with the search box and never touches the shared pool: Cross-Comm, macros and the graph still see the
  whole session; this only changes what *this* table displays.
- **Six more firmware profiles — the 07-10 multi-firmware integration pass (36 → 42 profiles).** Each flashes an
  upstream image and adds no capability of its own; all are **SAFE** (`danger=""`, passive/lawful-comms) and were
  added under the owner's "support them all" directive. Flash-only integrations (no fabricated control surface):
  - **`ble_collector` — ESP32 BLE Collector (tobozo).** Passive BLE-advertisement logger to SD (name/MAC/vendor/RSSI)
    with an on-device UI; receive-only, no transmit/pair/attack. App-only upstream image → CC flashes it at **0x10000
    as an app UPDATE** over the device's existing M5Stack/Odroid bootloader (needs a large-app partition scheme; a
    blank board must be seeded with M5Burner first). `pinned_release`.
  - **`drone_mesh_mapper` — Drone Mesh Mapper (colonelpanichacks).** Passive Wi-Fi **Remote-ID (ASTM F3411)** drone
    detector/decoder; node-mode relays detections over Meshtastic. Receive-only (README-confirmed), blue-team
    counter-surveillance. MIT. `pinned_release` (SHA-256 pinned).
  - **`esp32_wardriver` — ESP32 Dual-Band Wardriver (justcallmekoko).** Passive dual-band (2.4 + 5 GHz) Wi-Fi/BLE
    wardriver for the ESP32-C5; logs to SD in **WiGLE CSV**. Passive receive only — no transmit/deauth/injection.
    `pinned_release`, SHA-256-verified.
  - **`meshcore` — MeshCore (mainline).** Hybrid flood+routed **LoRa mesh** (companion role) for ESP32/S3/C3/C6.
    Lawful off-grid comms; no attack/jammer/deauth. `github_release` (merged image).
  - **`nautilus` — Nautilus (n0xa, GPL-3.0).** Lightweight **sub-GHz CC1101 (300–928 MHz) RX/TX** firmware for the
    LilyGo T-Embed CC1101 (ESP32-S3). General-purpose **dual-use RF for authorized use only** (sub-GHz TX can reach
    licensed/region-restricted bands — operate only where lawful); no jammer/deauth feature. `github_release`.
  - **`rnode` — RNode (markqvist, GPL-3.0).** Turns an ESP32/S3 LoRa board (T-Beam, T3S3, Heltec V3, LoRa32, T-Deck,
    XIAO-S3) into a **Reticulum (RNS) radio interface**. LoRa comms transport; no attack/jammer/deauth. User-tunable
    TX radio — operate only on bands you are licensed/authorized for. `github_release`.

## [1.6.9] (2026-07-08)

A bug-fix release that gets core scanning + provisioning working again: discovered APs now actually reach the Targets
list, macros, Cross-Comm and the live network graph, and Dead Man's Switch provisioning works in the shipped app.

### Fixed
- **Scans now populate Targets, Macros, Cross-Comm and the graph.** The Marauder serial parser recognised only the
  legacy `SSID:… BSSID:…` line and the multi-line ESSID/BSSID/RSSI form — not the real v1.12.3 `scanall` single-line
  shape (a bare leading RSSI, a mid-line BSSID and trailing metadata columns, e.g. `-52 Ch: 6 aa:bb:cc:dd:ee:ff ESSID:
  MyNet 11 15`). So every live scan produced only "info" lines, the shared target pool never filled, and the Targets
  tab, macro target-fill, Cross-Comm shared view and the network graph all stayed empty. Because auto-detect routes
  almost every board through the Marauder parser, this looked like "nothing populates, on any firmware." The parser now
  handles that single-line form (including hidden-SSID APs and SSIDs with spaces), sharing the same field extractor the
  wardrive logger already used so the two can't drift apart again.
- **The network graph fills in live as you scan.** It used to read the target pool only when you clicked "Rebuild"; it
  now refreshes automatically (debounced) as APs/clients are discovered, while preserving any layout you dragged.
- **Dead Man's Switch provisioning works in the installed app.** "Provisioning failed: Could not find the NVS partition
  generator (esp-idf-nvs-partition-gen)" — the ESP-IDF tool that bakes the guardcfg NVS image was neither a declared
  dependency nor bundled, so the shipped executable couldn't find it. It's now a dependency and bundled into the build.

### Known / next
- BLE (`sniffbt`) scan lines still need a real-hardware capture to parse correctly — deferred to a bench-validated fix.
- A "live view vs whole-session" toggle, scan-to-export for APs/devices, and deeper multi-firmware feature coverage are
  planned for **1.7.0**.

## [1.6.8] (2026-07-08)

The one-click updater could verify a build and still relaunch the old version. The app now exits fully so the helper can replace it and restart the updated version when you choose "Download & install".

### Fixed
- **In-app updater now actually installs and relaunches.** "Download & install" downloaded and verified the new
  build but often came back on the OLD version. On Windows the app quit *gracefully*, which can stall on a live
  background thread (the health monitor, a serial reader, the embedded web server) — so the detached swap helper,
  which waits for the app to exit before it can replace the locked binary, waited forever and never swapped or
  relaunched. The app now exits immediately once the verified update is staged on disk, so the swap + relaunch always
  proceed. The swap also **retries for ~10s** (the just-released exe is frequently locked for a moment by antivirus)
  instead of giving up on the first attempt. And if it genuinely can't replace the binary — an app installed under
  `Program Files` without admin rights — the next launch now surfaces a clear "update didn't finish, move me somewhere
  writable" notice (previously dead code) instead of silently reverting to the old version.

## [1.6.7] (2026-07-08)

A device-focused "rough edges" patch from hands-on v1.6.6 bench testing. The Flock map zooms back out, the
Targets tab fills from any scan (not just a Devices-tab connect), the bundled starter macros use commands the
firmware actually accepts, Device Health stops reading a silent board as a green "connected", "Detect board"
stops presenting a wrong-panel guess as certain, and flashing Marauder no longer silently blanks a
Cheap-Yellow-Display's screen.

### Fixed
- **Flock map: you can now zoom back out.** v1.6.6 fixed zoom-*in* but left the zoom-*out* floor at a fixed value the
  map often sits below (a real camera spread, or the world basemap, frames below it), so the wheel refused to zoom out.
  The zoom-out floor is now "fit the whole scene," so you can always pull back to see everything.
- **Macros: starter macros now use real firmware commands.** Several bundled macros sent commands the firmware no
  longer accepts, so they silently did nothing (and downstream steps then acted on an empty list): Marauder's
  `scanap`/`scansta` (removed in firmware v1.12.3 — now `scanall`), a `select -a -f <ssid>` form that never existed
  (now `select -a <index>`), and `sniffpmkid -c <ch>` (now set the channel first, then `sniffpmkid`). The Flipper
  device-info macro's `device_info` is now recognized in the command catalog, and the mislabeled GhostESP "BLE spam"
  template was removed (GhostESP has no BLE-spam command; that capability lives on Marauder/ESP32-DIV). A new test
  validates every bundled macro against its firmware's real command set so this can't drift again.
- **Device Health panel now tells the truth.** Firmware showed a permanent "unknown", and a board whose USB port
  stayed open but whose firmware had gone silent (hung or mid-flash / mis-flashed) still read as a green "connected"
  with a ticking Last Seen. Health now reads the real firmware from the connect-time handshake, and a silent board
  reads "no-reply" with its Last Seen frozen instead of a false green.
- **"Detect board" no longer presents a wrong-panel guess as certain.** The CYD display probe stamps high confidence
  from a liveness check even when it couldn't read the panel's controller ID, so a 2.8" ILI9341 whose read-ID fails to
  latch was mis-identified as a 2-USB ST7789 (wrong build → blank screen) and silently pre-selected. Detect now spots
  that unsupported fallback guess, reports it as low-confidence, and warns you to verify the variant (naming the ILI9341
  and Guition alternatives) instead of presenting a guess as a sure thing.
- **Targets tab now populates from any scan, not just a Devices-tab Connect.** Discovered APs/clients only reached
  the shared Targets pool when you connected a board on the Devices tab — wardriving or broadcasting scanned fine but
  left Targets empty. The ingestor now attaches automatically to every connection the app opens, so any device's scan
  feeds Targets (and the cross-device AutoRouter) no matter which tab opened the link.
- **Flashing Marauder no longer silently blanks a display board's screen.** Marauder's "Auto" default is
  per-chip, and on a classic ESP32 — which is every Cheap-Yellow-Display, and which a USB-serial bridge can't
  tell apart from a plain ESP32 — that default is the generic ILI9341 build, the wrong display driver for most
  CYD panels, so the screen stays dark after a flash that otherwise reports success. Now, when a Marauder "Auto"
  flash lands on a board we can't positively identify, Cyber Controller asks you to confirm the generic build or
  pick your exact panel (or run "Detect board") first, and reminds you to re-pick and re-flash if the screen
  comes up blank. A board we *can* identify as an ESP32-S3/S2/C3 flashes its correct build with no prompt. The
  Batch Queue now carries the board/variant you picked with each job (it used to drop it and fall back to the
  generic default) and runs the same one-time check before a queued Marauder "Auto" flash.

## [1.6.6] (2026-07-08)

Testing the 1.6.5 Flock map led to fixes for scroll-to-zoom and performance with large camera sets. It frees memory when you leave the tab. You can also check for firmware updates from the command line. This is the first release the existing one-click updater can download and install in place while keeping your data.

### Added
- **Check your cached firmware for updates from the command line.** `cyber-controller --check-firmware-updates` looks up
  the latest GitHub release for each firmware you've already downloaded into the vault and prints any that have a newer
  version than what you have cached (name, cached version, latest version). Read-only — it never downloads or flashes
  anything — so you can see what's stale before deciding to refresh a profile.
- **Flock map: free its memory while you're on another tab.** A new **Unload when off-tab** toggle (on by default) drops
  the map's cameras and basemap when you leave the Flock tab and rebuilds them from the retained scan when you come back —
  so a big camera set stops eating CPU/RAM in the background. A live scan keeps recording either way; turn the toggle off
  to keep the map warm across tab switches.

### Fixed
- **Flock map: big scans stay responsive.** The map now draws every camera through a single layer that renders only the
  dots currently in view, instead of creating one scene item per camera. A large scan — a wide DeFlock export can be tens
  of thousands of points — no longer bogs the map down: off-screen cameras cost nothing to pan or zoom past, and the map
  holds a lightweight point list in memory rather than thousands of graphics items.
- **Flock map: scroll-to-zoom works again.** On a map with a lot of cameras — or with the world basemap on —
  "Reset view" frames the whole set at a zoom level well below the map's minimum, and the old zoom limiter then
  refused *every* wheel notch in both directions, so the wheel did nothing ("I can't scroll to zoom"). The limiter
  now only blocks a notch that would push *further* past a limit, so you can always scroll back toward a normal zoom.
  The wheel notch is also consumed so it can't leak through to the scrollbars as a stray pan.
- **"Check for firmware updates" now only checks firmware you actually have.** The update check walked the *entire* 30-plus
  profile catalog and hit GitHub once per profile — so it made ~30 network calls even when the vault was empty, and it
  reported every never-downloaded firmware as an "available update." It now checks only the profiles you've cached (one
  call each, none if nothing is cached), which is both correct and far faster. (This was dead code with no caller before;
  it's now wired to the new `--check-firmware-updates` command.)

## [1.6.5] (2026-07-08)

The 1.6.4 hands-on + real-hardware testing batch: Flock map/GeoJSON work, a wardrive/backup CLI toolkit, and fixes for
issues found by connecting real devices — including a Marauder AP scan that was silently logging nothing.

### Added
- **Summarize a wardrive capture from the command line.** `cyber-controller --wardrive-summary <wigle.csv>` reads a WiGLE
  CSV and prints the headline stats — how many networks, the open/WPA/WEP split, the 2.4 vs 5 GHz mix, how many were
  logged with a GPS fix, the strongest/weakest signal, and the busiest channels — so you can see what a drive collected
  without loading it into another tool. Tolerant of a partial or hand-edited CSV.
- **List your firmware backups from the command line.** `cyber-controller --list-backups [DIR]` prints the backups in a
  folder (the default backups folder, or any `DIR` you point it at) with the chip, size, date, and recorded SHA-256 read
  from each `.meta` sidecar — flagging any whose flash size was only assumed. Pairs with `--verify-backup` so you can
  inventory, then integrity-check, a backup you're about to restore from.
- **Check a backup's integrity from the command line.** `cyber-controller --verify-backup <backup.bin>` re-hashes a
  firmware backup and compares it to the SHA-256 recorded in its `.meta` sidecar, so on-disk corruption or truncation is
  caught *before* you rely on that backup to restore a board. It prints the verdict (intact / corrupt / uncheckable),
  carries through the "flash size was assumed" caveat, and exits non-zero unless the file is intact — so a restore
  script can gate on it.
- **Export the Flock map to CSV.** An **Export CSV…** button on the Flock map saves the cameras currently shown — whether
  from a live scan or a loaded `cameras.geojson` — as a spreadsheet-friendly CSV (MAC, lat, lon, SSID, RSSI, channel,
  frequency, first/last seen, count). GeoJSON is great for mapping but awkward in a spreadsheet; this lets you sort,
  filter, and cross-reference located cameras in Excel/Calc or feed them to another tool. SSIDs are untrusted broadcast
  text, so the export neutralizes spreadsheet formula injection (a name like `=…` can't run on open).
- **Backups now save a self-documenting sidecar.** Each flash backup writes a small `<backup>.meta` next to the `.bin`
  recording the chip, port, flash size (and whether that size was actually *detected* or a 4 MB guess), a SHA-256, and a
  timestamp. So a backup is no longer an opaque blob you can't identify weeks later, and a restore/listing flow can read
  the chip and warn you when an image may be truncated — instead of re-detecting or restoring blind. The sidecar is
  best-effort: if it can't be written, the backup itself still succeeds.
- **Tab icons across the whole app.** Every tab now carries its LxveLabs monochrome icon (Connect, Operate, Network,
  Flash, Firmware, Devices, Flock Map, Wardrive, and the rest), tinted to the violet accent. The icons are the SVG set
  already in the repo, loaded through a small `currentColor`-aware helper so a single set themes correctly and a popped-
  out-then-restored tab keeps its icon. A missing icon file degrades to a text-only tab rather than crashing.
- **The Flock camera heatmap is now a traversable map with a world basemap.** The map used to fit every camera into a
  fixed frame with no way to move around it. You can now **drag to pan and scroll to zoom** (zoom anchors under the
  cursor, like a slippy map), and a **Reset view** button re-frames all cameras after you've explored. A new **World
  basemap** toggle draws a muted world-countries outline (Natural Earth 1:110m, public domain — bundled with the app, no
  download) beneath the detections, so a scan sits in real geographic context; zoom and pan out to see the whole globe,
  or switch it off for a plain map. Loading a scan frames the fresh set; a live scan keeps your current pan instead of
  yanking the view on every new detection. (A bundled DeFlock dataset and an optional "update" button are coming next.)
- **"My location (GPS)" on the Flock map.** A new toggle (off by default) drops a "you are here" pin at your real-world
  position while a GPS is streaming during a live scan. It reuses the scan's existing GPS feed — no second reader — and
  projects the live fix through the same map projection as the cameras, so your pin sits correctly among the detections
  and the world basemap. The pin stays a fixed on-screen size as you zoom, like a real map marker. A **Follow** toggle
  keeps the map centred on you as the fix updates (like a car sat-nav), a **Center on me** button recentres on demand,
  and the pin greys out once the scan stops so a stale position doesn't read as your live one. The toggle now also
  works **without a scan running**: turn it on with a GPS port selected and the map opens a light standalone GPS reader
  just to track your position — so you can use the Flock map as a plain live GPS map, then start a scan any time (the
  scan takes over the GPS port cleanly, and tracking resumes on its own when the scan ends).
- **The Flock scan now shows GPS quality, not just position.** While a scan is running, the fix readout reports the
  satellite count and HDOP (horizontal dilution of precision) next to your coordinates — so a weak or degraded fix is
  obvious at a glance instead of looking identical to a strong one. The figures are parsed from the receiver's GGA
  sentences (and read as unknown on an RMC-only or older receiver that doesn't send them).
- **New firmware profile: WiFiDuck (`SpacehuhnTech/WiFiDuck`).** Fills a category the profile set didn't cover — a
  Wi-Fi-controlled BadUSB / keystroke-injection tool (from the same author as the ESP8266 Deauther we already ship).
  Cyber Controller flashes the **ESP8266 "Wi-Fi backpack" half** (the web UI + serial CLI that stores and runs Ducky
  Script) as a single merged image at `0x0` via `esptool`, the same path as the ESP8266 Deauther. It offers the two
  ESP8266 board images from the upstream release (DSTIKE WiFi Duck, Malduino W) and skips the ATmega/SAMD21 HID-companion
  assets, which are flashed separately with their own `.hex`/`.uf2`. Keystroke injection is labelled/gated by the safety
  layer and never performed by the app; authorized testing only. **33 firmware profiles** now ship.
- **New firmware profile: ESP32 WiFi Penetration Tool (`risinek/esp32-wifi-penetration-tool`).** A classic-ESP32 WiFi
  attack/recon toolkit (deauth, PMKID + WPA handshake capture, PCAP, all over a self-hosted web UI). Multi-file
  ESP-IDF release flashed at the offsets the upstream README documents — bootloader @0x1000, partition-table @0x8000,
  app @0x10000 — with all three assets SHA-256-pinned from the v1.0 release. Deauth capability is labelled/gated by the
  safety layer and never operated by the app; authorized testing only. **32 firmware profiles** now ship.
  **Hardware-validated** on a real 4 MB ESP32 (COM19): backed up → flashed the 3 files → booted cleanly (the firmware's
  `ManagementAP` + web server came up, no bootloop) → restored the original image (esptool write-verified; a byte diff of
  the read-back showed only the single NVS/RF-calibration sector the restored firmware rewrites on boot, app untouched).

### Fixed
- **A live Marauder AP scan now actually logs its access points (was silently dropping every one).** Found during a
  real-hardware SniffAP test: modern Marauder (v1.12.3+) `scanall` prints each AP as `-71 Ch: 2 <bssid> ESSID: <name>`,
  with the signal strength as a bare leading number and no `RSSI:` label. The scan-line reader only recognized a labelled
  `RSSI:` field, so it never saw a signal value and — because an AP is only recorded once both a BSSID and an RSSI are
  known — discarded every AP a real scan reported, leaving an empty wardrive/WiGLE capture. The reader now also reads that
  leading `-NN Ch:` form, and strips the two trailing metadata columns `scanall` appends so the network name is clean
  (`SpectrumSetup-7272`, not `SpectrumSetup-7272 11 15`) while names containing spaces or digits are preserved. Verified
  end-to-end against a physical Marauder (25-30 real APs parsed per scan). Labelled and pipe-delimited formats are unchanged.
- **A GPS position is no longer thrown away when the receiver reports a garbled altitude.** The GGA parser read the
  altitude field without its own guard, so a non-numeric altitude raised an error that discarded the entire fix — even
  though latitude, longitude and fix-quality were perfectly good. Altitude (like the satellite count and HDOP) is now
  parsed defensively on its own: a bad value just leaves that one figure unknown instead of dropping your position.
- **Starting a Flock scan while "My location (GPS)" was tracking no longer briefly greys your position pin.** The
  standalone GPS reader's "stopped" notification is delivered across threads, so it could land just after a scan had
  taken over the GPS feed and grey the pin the scan was actively updating (and, in a rarer race, drop the handle to a
  freshly-started reader). The handler now only greys the pin when nothing else is feeding it and only clears the reader
  it actually owns.
- **HaleHound's OTA update image is no longer offered as a full flash.** The profile matched every `.bin` release
  asset and treated it as a merged image written at 0x0 — including the app-only OTA update image, which belongs to the
  running firmware's over-the-air update path, not a cold esptool flash at the bootloader offset. The OTA image is now
  excluded from the asset list, so only the full merged image is offered (mirroring the M5PORKCHOP profile's narrower
  match). No current HaleHound release ships firmware `.bin` assets, so this is a latent fix.
- **"Detect board (CYD)" can no longer collide with a flash/backup/erase on the same port.** The detection probe-flash
  ran esptool directly without reserving the port, so starting a Backup, Erase, or Flash while detection was running
  could put two esptool processes on one UART — a brick path. Detection now goes through the same per-port busy-guard as
  flashing: it's refused if the port is already in use, it blocks the other operations while it runs, and the
  Backup/Erase buttons are disabled for the duration.
- **SD-card write verification now reflects the physical card and works from a non-root shell (Linux).** The read-back
  opened the block device buffered, so a verify could pass by reading the just-written data straight from the Linux
  page cache (RAM) rather than the card — a corrupted write could be reported as verified. It also read with an
  unprivileged `open()` even though the write ran via `sudo dd`, so a good write from a non-root shell was reported as a
  permission failure. The read-back now drops the device's cached pages first (`posix_fadvise DONTNEED`) and, when the
  write needed `sudo`, reads back with `sudo dd iflag=direct` at the same privilege. macOS already read the unbuffered
  `/dev/rdisk`; Windows is unaffected. (Helper logic is unit-tested; on-card behaviour needs a Linux bench to validate.)
- **A firmware profile can no longer accidentally disable the flash-size safety check.** The engine forces
  `--flash_size detect` (which patches a merged image's header to the board's real size). If a profile had put its own
  `--flash_size` in `extra_args`, esptool's last-flag-wins would have silently overridden that safeguard and re-opened
  the wrong-size bootloop. A profile `--flash_size` is now stripped from extra_args with a warning, so the engine's
  `detect` always wins. No shipped profile did this — it's a latent-footgun fix.
- **RayHunter now downloads on Intel Macs.** The ADB firmware picker mapped an Intel Mac's `x86_64` architecture to
  asset names containing `x86_64`/`x64`, but RayHunter's macOS builds are named `macos-intel` — so Intel-Mac users
  matched no asset and the install silently found nothing. `intel` is now a recognized token for x86_64/amd64 (Apple
  Silicon already worked via `arm`).
- **A merged firmware built for a bigger flash chip now warns instead of silently leaving a dead board.** Flashing a
  merged-single-bin build (say a 16 MB Bruce build) onto a smaller board (a 4 MB ESP32) wrote and verified fine, then
  reported "Flash complete" — but the board just bootlooped, because the image's own bootloader still claimed 16 MB of
  flash (`--flash_size detect` only patches the header at the write offset, not one buried inside a merged image). The
  flasher now reads the size the image demands, compares it to the size esptool detects on your board, and if the image
  is too big it says so plainly ("built for 16 MB, your board has 4 MB — it likely won't boot") instead of claiming a
  clean success. Multi-file firmwares (Marauder, most others) were never affected. The same check now covers all three
  ways a merged image reaches the chip — downloaded firmware, a local `.bin` you point the app at, and firmware flashed
  from the offline vault (the offline path exclusively handles merged blobs, so it was the most exposed).
- **You can leave Connect ▸ Devices with a device selected.** With a device selected, the 3-second sidebar
  refresh re-selected it in the device list, and that programmatic re-selection fired the same signal a real
  click does — so the main view snapped back to Connect ▸ Devices a couple seconds after you switched to any
  other tab. The refresh now re-selects silently; navigating away sticks.
- **Flashing no longer crashes with `OSError: [Errno 22]` in the installed (windowed) build.** The packaged app
  runs esptool as a child of itself, and a windowed build has no console — so esptool's progress `print()` wrote
  to an invalid stdout and crashed, masking the real connect result (e.g. a board that needs BOOT held). The
  esptool dispatcher now binds valid output streams before running esptool, so its progress and errors reach the
  flash log instead of taking the whole flash down.
- **The flash progress bar now climbs 0→100% instead of jittering 0–9.** esptool reports progress as `X.Y%`
  (e.g. `27.6%`) and the parser was grabbing the digit right before the `%` — the tenths (`.6` → 6) — because the
  decimal point broke the digit run. It now reads the whole-percent integer, so a flash shows real progress.
- **"Clear Terminal" now clears the terminal you're actually looking at.** The command-palette "Clear Terminal"
  only cleared the Devices tab's terminal, leaving the always-visible bottom terminal panel — the one on screen
  most of the time — untouched, so it looked like it did nothing. It now clears both.
- **The Flash tab can no longer start two flashes at once.** During a single flash, the "Flash Queue" button
  stayed clickable and the batch guard never checked the single-flash worker — so starting a batch mid-flash
  launched a second, concurrent esptool run. Both flash buttons are now disabled for the duration of any flash,
  and each flash path refuses to start while the other is running.
- **Quitting mid-wardrive now stops the scan instead of leaving the board scanning.** On exit, the Wardrive and
  Multi-Board Wardrive tabs weren't shut down, so the ESP32 kept scanning, its serial ports weren't released
  cleanly, and the WiGLE CSV wasn't closed. They now stop the capture — sending the firmware's stop command —
  when the app closes.
- **The Secure Container no longer claims to encrypt data it doesn't.** Its Settings copy advertised at-rest
  encryption for "logs, sessions, captures", but only recorded macros are actually written through the container
  (logs stay in memory for the session; wardrive CSVs are plaintext by design). The description and checkbox now
  state what's genuinely protected — your saved macros — so you aren't misled into thinking logs or captures are
  encrypted. The encryption itself (AES-256-GCM, gate-keyed) is unchanged.
- **GhostESP's GPS command now works.** The command palette and the Device menu sent "gps info" (two tokens), but
  GhostESP's command is the single token "gpsinfo" — the board treated "gps" as an unknown command and never
  returned GPS status. Both now send "gpsinfo", matching the token the app's own wardrive macro already uses.
- **The in-app User Guide now matches the app.** Its "Available Settings" list advertised five controls that don't
  exist (Auto-reconnect, Theme, Macro directory, Health polling interval, Cross-comm auto-routing) and left out the
  real ones; the Performance section named a per-device "temperature" readout the Health table has no column for.
  The guide now lists what Settings actually offers (serial/flash baud, updates, safety, Access Gate, Secure
  Container, firmware vault) and describes the real Health columns.

## [1.6.4] (2026-07-07)

After the 1.6.1 to 1.6.3 security reviews, I checked the whole app in ten rounds.
In order, they covered correctness, silent failures, concurrency and resource handling,
security, integration, flash and serial behavior, edge cases and malformed input,
saved state, whether the advertised controls worked, and test quality.
This release also fixes a CYD connection problem verified on hardware and gives
Flock data one home. Each fix has a test. Firmware stayed the same, and existing
profiles and CLI commands still work.

### Security
- **Changing the admin password no longer locks you out of the vault.** A password change committed the new
  gate verifier without re-keying the encrypted vault's `password` keyslot, so the new password passed the gate
  but could no longer unwrap the vault — a permanent, silent lockout. The vault is now re-keyed first (with the
  physical key or the current password) and the gate password is committed only if that succeeds; if the vault
  can't be unlocked, nothing changes. Fixed in both the CLI (`--set-admin-password`) and the Qt gate dialog.
- **No AES-256-GCM nonce reuse on a shared node link.** `NodeLink` sealed and wrote outbound frames without a
  lock, so two threads writing the same link could seal under the identical (epoch, counter) and reuse a GCM
  nonce. Seal-and-write is now serialized per link.
- **A duress wipe only reports success when the secrets are actually gone.** `trigger_duress_wipe()` returned
  True if it merely *attempted* a wipe; a file held open or read-only was silently skipped while the owner was
  told their secrets were destroyed. It now verifies each target is gone and reports failure otherwise.
- **Serial writes no longer echo secrets to the log.** `SerialConnection.write` — the single funnel for every
  outbound command, including the Dead Man's Switch unlock password — logged the raw text at DEBUG and could
  persist that password to any `--log-file`. It now logs only a byte count.
- **Spreadsheet formula injection blocked in the wardrive export.** A Wi-Fi SSID beginning with `=` / `+` /
  `-` / `@` (attacker-chosen) was written verbatim to the WiGLE CSV and would execute on open in Excel or Calc.
  Leading formula triggers are now neutralized.
- **The admin password is redacted from the adb command echo.** `--admin-password <value>` was printed to the
  on-screen log the UI can export. The value is now masked.
- **The audit trail is owner-only on POSIX too.** The persisted trail (web auth usernames, flash/connect/serial
  records) was created world-readable off Windows, where the NTFS ACL is a no-op. It is now `0600` from the
  first byte.
- **A rogue board can't forge terminal markup.** Device serial output was appended to the Qt terminals as rich
  text, so a board emitting `<span>` or `<b>` could spoof output — including a fake green `[DMS] Authenticated`
  banner. Device lines are now escaped everywhere they're shown.
- **The experimental Network tab's attack actions now clear the safety gate.** Deauth / Beacon Clone / Karma
  actions fired with no confirmation, bypassing the arm gate the rest of the app enforces. They now go through
  the same danger classifier and confirmation.
- **OS and Tails metadata fetches re-validate every redirect hop.** A 302 could bounce a metadata fetch off the
  host allowlist and let an attacker-chosen endpoint serve the SHA-256 the flow trusts. Redirects are now
  followed manually and re-checked against the allowlist (SSRF), matching the download paths.
- **The offensive-macro arm gate catches HaleHound's attack verbs.** Underscore-joined commands (`wifi_deauth`,
  `ble_cinder`, `subghz_replay`, `mousejack`, `protokill`, `tag_disrupt`) slipped past the prefix list and
  played without the arm prompt. They're now covered.
- **The offline vault refuses to cache firmware it would flash wrong.** App-only, multi-file-offset firmware
  (Marauder, ESP32-DIV) needs a boot chain at per-file offsets the vault can't store; caching it would let an
  offline flash write an app image at 0x0 with no boot chain and brick the board. That firmware is now refused
  for caching (fail closed).
- **The vault survives a power loss mid-write.** The vault header (`vault.hdr.json`, the only wrapped copy of the
  data-encryption key and salt) and the vault blob (`vault.enc`, every node key and the secure-container key) were
  rewritten in place with a truncate-then-write; a crash between the truncate and the finished write left a 0-byte
  or partial file, and with no second copy that permanently destroyed every key. Both now write atomically (temp
  file + fsync + `os.replace`), so a crash leaves either the old complete file or the new one — never a torn hybrid.
- **A stale-stolen node-provision lock can't delete its successor.** The provisioning lock released by filename, so
  a lock stolen as stale and recreated by another process was then unlinked by the original holder — collapsing
  mutual exclusion and opening an AES-GCM nonce/epoch reuse window on a concurrent reservation. The lock now removes
  only the exact file it created, matched by device and inode.
- **A corrupt vault header fails closed instead of crashing management commands.** A truncated, empty, or non-object
  `vault.hdr.json` raised a raw `JSONDecodeError`/`KeyError` out of no-auth commands like `--gate-status`. An
  unreadable or incomplete header (including one missing its `salt`) is now treated as empty — the encrypted data
  stays sealed and the caller sees a clean state rather than a stack trace.
- **The physical-key password change can't wedge.** Changing the admin password tried to unwrap with the USB key
  even when the vault had no key slot (a gate/vault drift), which skipped the current-password fallback and
  permanently blocked the change while the key was inserted. It now uses the key only when it is genuinely a vault
  factor.

### Fixed
- **Connecting to a CYD no longer blanks its screen.** On CYD panels without the auto-reset transistor pair
  (2.8" 2-USB, Guition), opening the port with pyserial's default asserted DTR/RTS dropped the ESP32 into ROM
  download mode the instant you connected — the firmware stopped and the display went dark until a power-cycle.
  The port is now opened with DTR/RTS deasserted, on both the connect path and the enumeration probe, and the
  **CH340K** (`1A86:7522`) on those newer boards is recognized as an ESP32/CYD instead of a generic USB device.
  Hardware-validated.
- **Flock scans now live in one place you can find.** The live-drive checkpoint, the Load dialog's start folder,
  and a new **Open data folder** button all point at a single `~/.cyber-controller/flock` directory, so captures
  stop scattering to wherever the OS last browsed.
- **Firmware update checks stop crying "update available" forever.** A tag containing a character like `+` was
  sanitized before caching but not before the "is it cached?" test, so a cached firmware was perpetually reported
  as an available update. The comparison now sanitizes both sides.
- **A successful RTL8720 write is no longer mislabeled a skipped no-op.** The SPI "unprotect" failure markers
  were broad substrings that also matched the normal step name and the success word, so a good write reported as
  skipped. The markers are now failure-specific.
- **A missing-RSSI sighting can't hijack a mapped location.** Wardrive treated RSSI 0 (the parser's "no reading"
  sentinel) as the strongest signal, letting a reading-less sighting overwrite a genuine strong one. Sentinel 0
  now ranks below any real reading, in both the single- and multi-board sessions.
- **ESP32-DIV deauth events capture the target MAC.** An optional trailing capture group let the lazy match
  settle on empty, so the MAC was always `None`. A target-less deauth still registers; a targeted one now carries
  the MAC.
- **Auto-detect stops confusing Marauder with its siblings.** Marauder's fingerprint leaned on tokens GhostESP
  and ESP32-DIV also print (`scanap`, `BSSID:`, `Deauth sent`), misidentifying them. It now keys only on
  Marauder-specific tokens.
- **Device View writes to GhostESP / ESP32-DIV again.** The skin-to-protocol map used the wrong names, so the
  send silently refused. Corrected to the real protocol names.
- **The Targets table sorts RSSI and Channel numerically** (1, 2, 10) instead of lexicographically ("1", "10",
  "2").
- **A requested erase that fails now fails the flash.** Both the batch flasher and the flash engine continued
  after a skipped or failed `erase_first`, leaving stale NVS/SPIFFS behind under a "Flash complete". A failed
  wipe now aborts the write.
- **A stalled flasher or adb child can't hang the app.** `adb` and `rtltool` output is now drained on a side
  thread so the wall-clock timeout fires even when a wedged child emits nothing and never exits — previously it
  held the serial port until the next operation failed "port busy".
- **Concurrent flashes of the same firmware can't corrupt the shared cache.** A second flash could truncate the
  cache file mid-read of the first, flashing a corrupt/empty image while esptool still reported success.
  Downloads are now serialized per path, written atomically, and reused.
- **The audit chain survives concurrent writes.** Two threads appending at once could read the same predecessor
  and mint two entries with an identical `prev_hash`, breaking the tamper-evident chain. `record()` is now
  serialized.
- **Node teardown persists a consistent replay cursor.** The link is now detached before its replay head is
  read, so an epoch rotation mid-read can't persist a torn (epoch, highest) pair that spuriously rejects frames
  after a restart.
- **CYD detection reports "no response" instead of a false "bare ESP32".** A probe that produced no report block
  was read as a confident bare-ESP32 result; it now surfaces as a distinct no-response outcome so the safeguard
  isn't defeated.
- **A failed Windows self-update surfaces instead of pretending it applied.** If the swap couldn't replace the
  running binary, the helper now leaves the verified staged build in place, drops a breadcrumb the next launch
  reports, and relaunches the old build. The swap script is also written in the console OEM code page, so an
  accented Windows username no longer aborts the update after staging.
- **The Health tab's Device Health table populates.** The monitor wasn't wired to the device lifecycle, so the
  per-device table stayed permanently empty. It now registers and unregisters devices on connect/disconnect and
  back-fills what's already attached.
- **Macros recorded from the Devices tab and the Tk terminal capture their steps.** Neither send path notified
  the recorder, so a recording made there captured nothing. Both now feed it. Tk macro playback also reports
  completion and errors again (async playback had left the status reset and error dialog dead).
- **Serial and flash baud settings are honored.** The Default Baud Rate (Settings ▸ Serial) and Flash Baud Rate
  (Settings ▸ Flash) reached `settings.json` but no code read them, so lowering the baud for a marginal CH340K or
  long-cable board did nothing. The Qt, Tk, and web connect/flash paths now use them, and inert Settings controls
  with no consumer (connection timeout, flash mode, verify, auto-backup) were removed.
- **Flash restores are byte-exact.** `restore_flash` wrote with `--flash_size detect`, which re-patched the
  header byte on chips whose bootloader lives at 0x0 (S3 / C-series / H2) and tripped a spurious verify mismatch.
  It now writes with `--flash_size keep`.
- **A bad chip name is rejected loudly.** The Dead Man's Switch builder canonicalizes and validates the chip; an
  unrecognized spelling of an S3/C3/C6/H2 part used to default silently to the classic 0x1000 bootloader offset
  and soft-brick the board.
- **The web Flash page accepts a plugged-in port.** A device present at server start was never hot-plug-
  registered, so every port the page offered was rejected. The check now also accepts a live-scanned port.
- **More wiring fixes:** a sidebar device pick now drives the Devices tab; Flock live-scan diagnostics (including
  the busy/denied-port failures) show in a log pane instead of vanishing; the mode badge paints at launch; a
  broadcast to mixed-firmware ports re-stamps each port's line terminator so a CR-only Flipper isn't sent an
  ignored LF; the Tk auto-connect-on-detection toggle is consumed; F5 refresh and Ctrl+Tab tab traversal are
  wired in the Tk UI; and RayHunter install fails instead of reporting success when a config/init push fails.
- **Corrupt or hand-edited config no longer crashes the app.** A `null`/non-list `firmwares` or `hardware` in a
  saved loadout, a `null` settings section (`serial`/`ui`), a vault index that is valid JSON of the wrong type, and
  a non-object web-socket payload are now coerced or failed-open on the way in instead of raising `TypeError` /
  `AttributeError`.
- **Firmware images with an uppercase extension flash again.** Image discovery matched extensions
  case-insensitively but decompression didn't, so an asset like `Foo.IMG.XZ` was discovered, offered, and fully
  downloaded, then failed only at the decompress step — advertised as flashable but never flashable. Both sides now
  match case-insensitively.
- **The cache index, settings, and in-flight downloads survive an interrupted write.** The firmware cache index
  (`vault_index.json`), `settings.json`, and streamed firmware downloads now write atomically (temp + fsync +
  `os.replace`); previously a crash mid-write could discard the whole cache catalog, corrupt settings, or leave a
  torn image in the shared cache path.
- **Saving Settings no longer reverts a change made elsewhere.** The Settings save re-reads the file on disk and
  overlays only its own widget-backed keys, so a concurrently-persisted choice (update-suppression, interface mode,
  loadout) isn't rolled back; the access-gate config and factor writes are likewise hardened against clobbering a
  concurrent failed-attempt counter.
- **The Batch Queue's "Flash Queue" now flashes the queue.** The Batch Queue card and the in-app How-To advertised
  sequential multi-device flashing, but there was no control or logic to run it — you could add jobs and never flash
  them. A **Flash Queue** button now flashes each queued (port, profile) one at a time down the exact single-flash
  path.
- **The Firmware Vault directory and Default Port settings are honored.** The Settings ▸ Vault directory reached
  `settings.json` but every vault still used the hardcoded default (which itself pointed at a folder the code never
  used), and the Tk Default Port was saved but the Flash tab always preselected the first enumerated port. Both are
  now read and applied.
- **Inert Cross-Comm toggles replaced with the truth.** The "Auto-share discoveries" and "De-duplicate by MAC"
  checkboxes had no consumer — unchecking either did nothing. That behavior is intrinsic and always on (targets are
  keyed by `type:mac`), so the toggles are gone and the card now says so plainly.
- **"Deauth this client / AP" target actions resolve.** The Marauder, ESP32-DIV, and GhostESP scan parsers didn't
  tag discovered stations/APs with the discovery-order index those actions select on, so the actions were silently
  dropped. The parsers now assign the index — and where a firmware genuinely emits no client event (GhostESP), that
  limit is documented rather than faked.
- **OS-image signature checks defer to the hash when the key isn't imported.** A detached/clear-signed GPG check
  hard-refused a genuine image when the pinned key simply wasn't in the keyring (the normal first-run state); it now
  returns "undetermined" and falls through to the SHA-256 check, while a real bad signature still hard-refuses.
- **The Targets tab's actions clear the safety gate,** matching the Devices and Network tabs — an attack action
  floors to a lab-only confirmation before it runs.
- **Macros capture commands driven from the Device View and Remote tabs,** which bypassed the recorder before and
  were silently lost on replay.

### Added
- **SD-card imaging for the Raspberry-Pi profiles** (Pwnagotchi / RaspyJack / Kali ARM) via `discover_sd_images`
  / `flash_sd_image` — removable-target-only, read-back verified, and confirmation-gated (the whole drive is
  erased). The serial Flash path only carries a port and can't drive this; these methods do.
- **A 28-icon monochrome UI set** (`currentColor` line-art SVGs, generated) plus the LxveLabs contact rebrand
  (Discord + Proton). Internal/branding only.

## [1.6.3] (2026-07-06)

Four more security reviews followed 1.6.2, bringing the total to six. Each checked the previous round's fixes. The reviews closed additional safety and security gaps, completed two fixes from 1.6.2 and caught a regression before release. No firmware or breaking changes.

### Security
- **A gate clear now disarms the opt-in duress wipe.** `--clear-gate` removed the password/key but left the
  destructive `wipe_on_failures` threshold in the config; since a cleared gate reprovisions as
  unauthenticated first-time setup, the new gate silently inherited it — a few failed unlocks could
  irreversibly wipe secrets the owner never re-opted into. Clearing the gate now fully disarms the wipe.
- **The web remote can't pre-load the local duress wipe.** `allow_wipe=False` stopped the network path from
  *firing* the wipe, but it still advanced the shared counter that *arms* it. The wipe is now armed by a
  separate counter only local failures advance.
- **Offensive-macro arm gate catches real attack commands.** The play-time arm confirmation was matched by
  exact first-token, so `beaconspam`, `karma`, `AT+DEAUTHIDX`, `probe` played *without* the prompt and began
  transmitting. It now prefix-matches the firmware protocols' actual attack commands.
- **AutoRouter proximity floor** — an unknown RSSI (sentinel 0) no longer slips past an explicit `min_rssi`,
  so a "nearby APs only" rule can't fire an attack on out-of-range targets.
- **Web terminal** no longer leaks raw serial/OS exception text to the client (parity with the HTTP path).

### Fixed
- **A shared gateway dongle stays alive while any node rides it.** The refcount now counts NodeLink borrows,
  so disconnecting the Devices tab can't close the dongle out from under an attached node — and (from a
  follow-up pass) borrowing an *untagged* gateway no longer closes it on detach either.
- **`--deadman-setup` (and other CLI subcommands) run while the GUI is open.** The single-instance lock
  guarded every subcommand and returned success when blocked, so the DMS provisioning the GUI directs you to
  run was a silent no-op. The lock now guards only the interactive launch; a blocked op exits nonzero.
- **A denied access gate exits nonzero** instead of 0, so automation can tell blocked from succeeded.
- **Batch flashing extracts per-board ZIP bundles** (e.g. GhostESP) instead of writing the raw `.zip` and
  reporting success on a non-booting board (parity with the main flash path).

### Known issue
- The Windows `win_acl` per-user hardening no-op (see 1.6.2) is unchanged, pending an owner decision.

## [1.6.2] (2026-07-06)

A security-hardening release from a second, deeper adversarial review. It removes a class of *false
security* on the tool itself (the GUI Dead Man's Switch flow claimed protection it never applied), closes
several remote/supply-chain and OS-verification holes, and adds a per-port guard that stops a
double-flash from bricking a board. No firmware changes; no breaking changes to profiles or the CLI.

### Security
- **Dead Man's Switch GUI flow now fails safe.** The Qt and Tk "Enable Dead Man's Switch" flows opened
setup, provisioned a host-side guardcfg bundle, then flashed **plain** firmware and reported success —
the board ran vanilla firmware with no boot gate while the user believed it was gated. Both GUIs now
abort with clear next steps (use `cyber-controller --deadman-setup`) instead of flashing an unprotected
board that looks protected. (Actually wiring the gate flash into the GUI touches the eFuse/brick path and
remains CLI-only for now.)
- **Web remote can't lock the owner out or trigger a wipe.** A request with no credentials no longer
counts toward the shared brute-force lockout (an unauthenticated cross-site GET could previously lock the
local gate), and the network surface can never fire the physical duress wipe.
- **Socket.IO client is vendored, not loaded from a CDN.** It was pulled from cdnjs with no SRI; a
compromised CDN could run arbitrary JS in the authenticated remote. It's now served same-origin (tighter
CSP, works offline).
- **OS image verification hardened.** An unpinned GPG key no longer rubber-stamps any signature (Arch),
and Parrot's inline-clearsigned hashes file is now actually verified against the pinned key before its
SHA-256 is trusted (closes a MITM/compromised-mirror gap).
- **Bounded anti-replay after a crash.** The node receive-window head is now persisted as the session
runs (not only at clean detach), so a crash can't roll it back and re-open captured frames to replay.

### Fixed
- **Double-flash brick guard.** A second flash/backup/erase on a port already mid-operation is refused
(two esptool processes on one UART can brick a board); different ports still run in parallel. The web API
returns 409.
- **Packaged TUI no longer crashes on launch** — its stylesheet is bundled + resolved frozen-safe (third
instance of the frozen-resource class; the AST bundle-manifest guard now covers it).
- **Node gateway sharing.** Detaching/closing one wireless node no longer force-closes the shared dongle
(which killed every other node + the Devices tab); a NodeLink now detaches cleanly and leaks no callbacks.
- **Wildcard web bind** (`--host 0.0.0.0`) now adds the machine's real LAN origin, so LAN Socket.IO
handshakes aren't silently rejected.
- **Malformed profile handling** in the TUI and Tk flash paths (parity with the Qt guard) — a bad profile
is reported, not a crash or a silent no-op.

### Known issue
- **Windows per-user file hardening (`win_acl`) is a no-op when the current-user SID can't be resolved**,
leaving secrets (web session key, vault, settings) on their inherited ACL — potentially readable by other
local accounts on a shared machine. Flagged for an owner decision before changing that fenced-off code;
tracked with runtime evidence. Not a regression (present in prior releases). Single-user machines are
unaffected in practice.

## [1.6.1] (2026-07-06)

Hardware tests and a full code review uncovered flashing bugs. This release fixes those bugs and two privacy issues involving personal information in the bug reporter.

### Added
- **CYD board detection** — a "Detect board" button on the Flash tab flashes a tiny probe to read the
  panel's display-controller ID, touch type, and peripherals, then auto-selects the matching firmware
  variant. A CYD (ESP32-2432S028) no longer ends up with a blank/white screen from a wrong-driver build.
- **Report a Bug** (Help menu) — assembles a redacted diagnostics bundle (version, platform, recent logs,
  your note) that you can save, copy, or open as a prefilled GitHub issue to send back for fixing.
- **Hold-BOOT recovery hint** — when esptool can't enter the bootloader ("Wrong boot mode detected",
  "Failed to connect"), the log now says exactly what to do: hold BOOT, tap EN/RST, lower the flash baud,
  use a data-capable cable. Fires for flash, backup, and erase.
- **8 MB Dead Man's Switch guardian** partition table.

### Fixed
- **M5Stick and other multi-chip boards couldn't flash** — profiles whose boards span several chips
  (Marauder, ESP32-DIV, GhostESP, AirTag-scanner, M5Stick) pinned the chip to the first board, so an
  ESP32-S3/-C5 board got the wrong `--chip` (esptool aborted) and its build wasn't even offered. They now
  auto-detect the chip and the picker lists every board's build.
- **Operate tab didn't send commands** — the terminal now stamps the connected device's firmware on
  connect so commands route to the right backend.
- **Web Remote UI was non-functional in the installed build** — its templates/static were resolved via
  `__file__` and never bundled, so every page returned HTTP 500 once installed (dev was fine). Now bundled
  and resolved frozen-safe.
- **Vault download, Backup, and Erase blocked or could crash the window** — moved off the GUI thread onto
  worker threads (the vault download had been mutating widgets from a raw thread — a frozen-build crash).
- **A bad firmware profile could crash the app** — the flash path now guards profile parsing, and browsing
  to an unparseable `.json` no longer registers it as a flashable selection.
- **Dead Man's Switch "LOW = armed" always failed provisioning** — the fail-safe pull is now derived from
  the armed level.
- **Two mislabeled boards removed** — a Meshtastic nRF52840 board listed under esp32c6, and an ESP32-DIV
  classic-ESP32 board that could only ever be flashed wrong-chip S3 firmware.
- **CYD variant selection could pick the wrong display driver** — variant matching is now token-bounded, so
  a `cyd_2432S028` fragment can't match the `_2usb` (ST7789) build regardless of release asset order.
- **A shared serial port reused at a different baud** (e.g. a GPS opened at 115200 then reused at 9600) now
  warns instead of silently producing a "No Fix".
- Installed-build breakage from the 1.6.0 line: bundled starter macros, the Flock map tab, and broadcast
  gating now ship correctly.

### Changed
- Marauder ESP32-C5's "no upstream support files" abort now reads as a permanent gap for that chip, not a
  transient "fix the connection and retry" error.
- The Nodes banner no longer claims "no firmware yet" — the relay/node sketches ship (source-only) in
  `firmware/`; only live over-the-air attach/detach from that view is still pending.

### Security
- **Closed two PII leaks in bug reports.** BSSIDs (directly WiGLE-geolocatable → your physical location)
  are now redacted, and SSIDs are kept out of the captured log ring at the source. The prefilled GitHub
  issue **title** is redacted too, not just the body.

## [1.6.0] (2026-07-05)

The 1.6.0 line, complete. Everything the beta pointed at has landed: a live Flock driving map, concurrent
multi-device wardriving, recommended-hardware guidance, and real relay/node wireless firmware.

### Added
- **Multi-device wardriving** — a new Multi-Wardrive tab drives several boards at once from one shared GPS
  into a single merged WiGLE CSV, with per-board AP counts and a running total. Each board is sent its own
  firmware's native scan command (Marauder, GhostESP, Flock-You, and so on), and captures route through the
  shared DeviceManager, so a board already open in the Devices tab is shared rather than double-opened
  (which on Windows would fail with Access Denied).
- **Live Flock driving map** — the Flock Map tab now records a live drive: located ALPR cameras drop onto the
  map as they're found, each checkpointed to disk for crash-safety. The recorder keeps running while the tab
  is hidden; only the repaint pauses, and the map catches up when you return to it.
- **Wireless relay + node firmware** — real ESP32 sketches for both roles: a crypto-free USB↔ESP-NOW relay
  and an AES-256-GCM sensor node, with a byte-exact wire spec in `firmware/PROTOCOL.md`. The node's on-device
  crypto and anti-replay are contract-tested against the host (the sketches are source-only for now; compile
  and flash them yourself).
- **Parrot OS** in the Software-OS flasher — the version is auto-resolved from the official ISO index with
  SHA-256 + OpenPGP verification and a pinned offline fallback. The OS flasher now covers Kali, Tails, Parrot,
  and Arch.
- **Recommended-specs guide** (`docs/RECOMMENDED-SPECS.md`) — which of the four frontends fits which host,
  from a desktop GUI down to a headless Raspberry Pi.
- **Supported-boards tooltip** on the Firmware tab, and a **board-compatibility hint** that tints a firmware
  green or red against the connected board's chip (advisory only — it never blocks a flash).
- **Companion mobile app** is now its own project (Bluetooth + WiFi now, cellular later).

### Changed
- The wireless **Nodes** feature is real now: the relay/node firmware the host-side groundwork was waiting on
  ships in `firmware/`.
- Tightened the README voice. No facts, versions, flags, or commands changed.

### Fixed
- `from_checkpoint` no longer raises on a malformed checkpoint file — it returns an empty session, as documented.

## [1.6.0-beta.1] (2026-07-05)

First public preview of the 1.6.0 line. More is landing before the full 1.6.0 — a live Flock driving
map, multi-device wardriving, recommended-hardware guidance, and the wireless relay/node firmware. This
beta ships the pieces that are done and tested.

### Added
- **Parrot OS** in the Software-OS flasher — the version is auto-resolved from the official ISO index with
  SHA-256 + OpenPGP verification and a pinned offline fallback. The OS flasher now covers Kali, Tails, Parrot, and Arch.
- Hover over firmware on the Firmware tab to see a tooltip listing the boards and chips it targets.
- **Board compatibility.** Firmware appears in green or red based on the connected board's chip. It's
  advisory only: it never blocks a flash and never shows a false red on a guessed chip.
- **Flock Map tab** — the located-ALPR-camera map is a tab in the Operate surface now, next to Wardrive
  (it used to open as a separate Tools window).
- **Crash-safe Flock drives** — a scan checkpoints its located cameras to disk as it runs and can resume from
  that file after a restart. Two drives (or a synced set) merge by the strongest-signal rule.
- **Companion mobile app** is now its own project (Bluetooth + WiFi now, cellular later).

### Changed
- The wireless **Nodes** view is labeled a demo/placeholder — the host-side groundwork is in; the relay/node
  firmware is still to come.
- Tightened the README voice. No facts, versions, flags, or commands changed.

### Fixed
- `from_checkpoint` no longer raises on a malformed checkpoint file — it returns an empty session, as documented.

## [1.5.1] (2026-07-03)

Ships the accumulated work since 1.5.0.

### Security
- Web remote is covered by the persistent brute-force lockout; the access-gate failure counter is a lost-update-safe read-modify-write.
- The access gate fails CLOSED on a corrupt config instead of open; an enabled secure container is never silently downgraded to plaintext; its key is minted once, not re-minted on status/read.
- The ACL is granted by the process token SID, not a spoofable env name; a generated web password is kept out of logs, a tampered vault fails cleanly, and ACL-harden failures are loud. Corrected an audit-trail tamper-evidence over-claim.

### Added
- **In-app auto-updater** — a silent startup check against GitHub Releases, prompt-to-update with a "don't show again" option (re-prompting when two or more versions behind), graceful offline handling, and a Help-menu / command-palette "Check for Updates".
- **Three firmware profiles** (29 total): ESP8266 as a first-class chip + `esp8266_deauther`, M5Stick NEMO, and RogueMaster Flipper CFW.
- **`nrf_dfu`** flash backend (Nordic nRF52 DFU `.zip`).
- Per-device capability map, a connect-time firmware health probe, and firmware autodetect from the handshake reply.

### Changed
- **Grouped tab UI:** the tab strip folds into six top-level surfaces — Flash (Firmware + Software-OS), Connect (Devices + Health), Operate (Targets + Broadcast + Macros + Wardrive), Network (graph + Cross-Comm), Settings — and How-To moves into the Help menu.
- Cross-comm hardening: a `CrossCommHub` spine with driver-type dispatch, a Meshtastic Stream-API frame codec, and a binary serial write path.
- Release CI publishes one consolidated `SHA256SUMS.txt` and runs a VirusTotal scan on every release.

### Fixed
- Flash/serial robustness: kill the flash child on Ctrl-C and don't reuse a corrupt cached zip; serialize per-port connection builds (no concurrent-open leak); frame serial lines on CR/CRLF/LF (CR-only firmware was never framed); a loud error on an undetected flash size instead of a silent 4 MB truncation; fail loud instead of flashing a dead board or claiming an unrun verify; hardened the Windows raw-disk write path; robust reconnect + firmware probe; honor a pinned firmware version.
- The esptool version guard now flags 4.0–4.6 (the pin is >=4.7); benign RTL8720 "sync" chatter no longer reads as a flash failure.

## [1.5.0] (2026-07-01)

### Fixed
- **Access gate (data-loss).** A key-only gate under the default policy no longer burns every unlock attempt instantly (which tripped the lockout and any opt-in duress vault-wipe on a normal boot); and an exclusive policy whose factor isn’t configured is now rejected (no self-lockout).
- **Flashing.** Flipper (Momentum/Unleashed) flashes the real downloaded package instead of launching a bare qFlipper and reporting false success; backup detects the real flash size instead of truncating >4 MB boards; the batch flasher enforces the SHA-256 pin; the ESP32-C5 2nd-stage bootloader offset is 0x2000 via an esptool-faithful SSOT helper.
- **Safety.** Network-tab device-node commands are gated + no longer send unfilled `<…>` templates raw; BlueJammer control-map loader defaults `validated=False` (an unmarked map can’t send frames); RF-transmit commands (Tesla opener, SubGHz tx) now hit the lab-only confirmation.
- **Cross-device.** MAC-keyed target scan index is refreshed on re-observation (index actions stop firing at the wrong AP); the AutoRouter cooldown is atomic + bounded; the Dead-Man-Switch auto-auth reply goes to the device that emitted the prompt; per-device line terminator is re-stamped on send; on_line/ingest callbacks no longer stack on reconnect (both serial UIs); `TargetIngestor.attach` is idempotent; a device serial ERROR now reflects into `Device.connected`; targets-tab actions resolve against the pooled target.
- **Integrity.** Settings Save no longer wipes interface mode + loadout; the audit trail survives a torn JSONL line instead of disabling all persistence; Flipper SubGHz captures keep their protocol + key; the Dead-Man-Switch provisioner fails loud on an unknown flash_size instead of silently baking the 4 MB layout; the app version is single-sourced (`src/__init__` re-exports `src/version`).

### Changed
- **LxveAce violet.** The brand and interactive controls now use LxveAce violet (`#a371f7`), retiring the generic acid-green across all four front-ends (Qt/Tk/TUI/Web); functional green is kept for connected/online status and live serial output. Guarded by `test_no_acid_green`.

### Added
- **dfu-util + UF2 flash backends** *(experimental — HW-validation pending)* behind `FlashEngine._backends` for RP2040 / Pi Pico (DFU) and UF2 mass-storage bootloaders; download-or-local resolve, never fake success; unit-tested. See `docs/ROADMAP-FUTURE.md`.
- **`docs/ROADMAP-FUTURE.md`** — the forward roadmap (more backends/hardware, mission planner, RF/recon).
- **Regression guards:** bundle-manifest test (`build.py` data ↔ runtime `resource_path()`), firmware-profile count drift-lock (README ↔ shipped JSONs), and a `resource_path` frozen-bundle check.
- **Per-device capability map (network integration).** Each firmware/board now declares what it can do
  (`wifi`/`ble`/`subghz`/`nfc`/`ir`/`rfid`/`gps`/`lora`/`nrf24`/`deauth`/`badusb`…) via `BaseProtocol.capabilities`,
  surfaced as a capability chip line in the Devices tab so every connected device reads as a node in the
  network, and exposed via `protocols.capabilities_for(name)` for Broadcast/AutoRouter. `src/protocols/*.py` +
  `src/ui/qt/device_tab.py`; +tests.
- **Argument-entry form for placeholder commands.** Sending a command that contains `<...>` placeholders
  (e.g. `scanap -c <ch>`, `select -a <idx>`, `led -r <v> -g <v> -b <v>`) now pops a small parameter form —
  one field per token, occurrence-ordered so repeated tokens get distinct values — instead of transmitting
  the literal `<ch>`. Values are sanitized (control chars + angle brackets stripped, 64-char cap); hooks the
  single send chokepoint so typed and palette-selected commands are both covered. `src/ui/qt/device_tab.py`; +5 tests.
- **`{index}` target-action substitution + source-restriction.** Target actions that select by scan index
  (e.g. Marauder's `select -a {index}`) previously sent the literal text `{index}`. The resolver now
  substitutes a real per-device scan index when known, and — because a scan index is only valid for the
  device that produced it — **source-restricts** index actions to the discovering device and **drops** them
  when no index is known (rather than firing at the wrong AP). `src/core/action_resolver.py` +
  `src/core/target_ingest.py`; +4 tests.
- **BW16 right-click deauth-by-index.** The BW16 Vampire scan prints index + SSID but no BSSID, so those APs
  used to be dropped from the Target Pool. They now enter under a synthetic **source-tagged** key carrying the
  scan index, and BW16 gets a `Deauth (this index)` action (`AT+DEAUTHIDX={index}`) the resolver offers only
  on the BW16 that scanned it. Completes the one fully-verified firmware. `src/protocols/bw16.py` +
  `src/core/target_ingest.py`; +3 tests.
- **Removed phantom target actions** that referenced commands the firmware never exposes (presented as
  working but doing nothing): HaleHound `analyze`, Meshtastic `relay` (its serial link is protobuf-framed, not
  text), and Flipper `bt spam` (no stock-CLI command) — in both `TARGET_ACTIONS` and the broadcast map.
  `src/protocols/{halehound,meshtastic,flipper}.py`; +3 tests.
- **Per-firmware command terminator (Flipper CR fix).** The serial line terminator now follows the selected
  firmware's protocol — most firmwares submit a line on LF, but the **Flipper Zero** CLI shell only submits on
  CR (`\r`), so CC's commands previously never executed on a Flipper. `BaseProtocol.line_ending` (Flipper =
  `\r`, everyone else `\n`) is applied to the live connection on connect / firmware-change.
  `src/core/serial_handler.py` + `src/protocols/{base,flipper}.py` + `src/ui/qt/device_tab.py`; +3 tests.
- **Command-correctness pass (source-verified against firmware).** Fixed command tokens that didn't match the
  real firmware CLIs: **Marauder** v1.12.3 (`scanap`→`scanall`, `channel -s`, `sniffbt`/`sniffskim`,
  `blespam -t sourapple/windows`, `gpsdata`/`nmea`, `settings -s`, `led -s`) **plus a stateful multi-line AP
  parser** so the Targets tab actually populates (the firmware prints ESSID/BSSID/RSSI on separate lines);
  **GhostESP** (`attack -d`, `beaconspam -r/-rr`, `startportal`/`stopportal`, `capture -eapol/-stop`, `startwd`,
  `list -a`, `chipinfo`); **Bruce** (`ir rx`/`tx`, `subghz rx/tx/tx_from_file`, `badusb run_from_file`; reads its
  `COMMAND:`/`[CLI] Result:` shell; fabricated wifi/ble/nfc serial verbs removed — those run via menu/loader).
  Device-View skins updated to the corrected commands. `src/protocols/{marauder,ghost_esp,bruce}.py` +
  `src/ui/qt/device_view.py`; +tests. (esp32div/halehound kept pending hardware confirmation; Meshtastic is protobuf.)
- **Loadout — tailor the GUI to what you actually use.** On first run, pick the firmwares + hardware you use
  (or **Full Stack** = everything) and Cyber Controller hides the tabs you won't need (de-bloat); change it
  anytime via **View ▸ Loadout**. Orthogonal to Simple/Pro (which controls depth). Core tabs (Flash, Devices,
  Health, Macros, Settings, How-To) always stay; **fail-open** — Full Stack / unconfigured / empty shows
  everything, so nothing is ever stranded. `src/config/loadout.py` + `src/ui/qt/loadout_dialog.py`; +15 tests.
- **BlueJammer remote-controller framework.** `src/core/bluejammer_control.py` — a transport-abstracted
  controller for the BlueJammer's modes: **UART-first (the inter-board wire — no Wi-Fi AP/IP needed)** with
  the web UI (`http://192.168.1.1`) as an option. STOP (Idle) is the primary, ungated action; arming a
  jamming mode requires explicit confirmation (GUI gates it behind an RF-shielded-enclosure attestation,
  per 47 U.S.C. §333). **Fail-safe:** refuses to send until a hardware-captured/validated control map exists
  (a STOP that silently does nothing is the failure mode we avoid). The exact UART frames / HTTP endpoints
  are closed-source and captured on hardware (see the reverse-engineering plan). +10 tests.
- **BlueJammer control / STOP panel — full in-app remote control.** When a BlueJammer-V2 is the active
  firmware, the Devices tab shows a prominent control panel wired to the `BlueJammerController`: a large,
  always-available **STOP** (set Idle); an **RF-shielded-enclosure attestation** that gates the **arm-mode**
  buttons (Bluetooth / BLE / WiFi / RC-Drone), each behind a per-press confirm; a **Load control map…**
  action; an **Open control web UI** launcher; and a live status line. Proper remote control is the safety
  mechanism — arm and, critically, *instantly STOP* without standing next to an active transmitter.
  **Fail-safe:** the control frames are closed-source, so the app never sends guessed frames — live
  transmission activates once a **validated control map captured from your own device** is loaded (UART
  frames or web-UI calls); STOP / web UI / power remain available meanwhile. Illegal to operate outside an
  authorized RF-shielded lab (47 U.S.C. §333). `src/ui/qt/device_tab.py`; +7 panel tests.
- **Device View — Marauder / GhostESP / ESP32-DIV skins (now drives the device).** A new
  **Tools → Device View** opens an on-screen reconstruction of a firmware's on-board TFT menu (header,
  breadcrumb, selection highlight, submenus) at the device's real 240×320 resolution, scaled into a
  resizable window. **Clicking a menu item now sends that firmware's real serial command to the connected
  device** — but only when the active device's firmware matches the skin, and routed through the same safety
  prompts as the Devices tab; otherwise it stays a labelled **preview** (so it never sends one firmware's
  commands to another, and never implies control it doesn't have). Every leaf is grounded against the real
  protocol command set by tests. Honest framing: a faithful *reconstruction*, not a pixel mirror — only the
  Flipper's RPC can be a true mirror (planned). `src/ui/qt/device_view.py`; +12 tests.
- **Detachable / pop-out tabs.** Any tab can pop out into its own resizable, top-level window — drag it to a
  second monitor, resize it and dock it back on the tab strip. Detach via the tab-strip
  **⇱** corner button, **double-clicking** a tab, the tab right-click **"Pop out"**, or **Ctrl+Shift+D**;
  re-dock via the **⤓ Re-dock** button or simply **closing** the pop-out (closing re-docks by default, so a
  working panel is never lost). The set of popped-out tabs + their window geometry persists across sessions.
  Foundation for the planned per-firmware "Device View." (`src/ui/qt/detachable_tabs.py`; +10 tests.)
- **Cyberdeck-aware scaling.** The app now adapts to the screen instead of assuming a desktop: the hard
  900×600 minimum is **relaxed to fit small deck panels** (down to ~480×320 on an 800×480 / 1024×600 screen),
  the launch size is clamped to the screen, **high-DPI fractional scaling** is enabled app-wide, and the
  streamlined **Simple interface auto-engages on small/touch screens** (your explicit Simple/Pro choice still
  wins). (`src/ui/qt/screen.py`; +11 tests.)

### Fixed
- **Dead Man's Switch serial auth detection.** The host-side prompt/result patterns now match the boot-gate's
  *actual* serial strings (`suicide-gate: enter …` / `… wrong. attempts left: N` / `… locked for Ns.`), and
  benign `SM>{…}` status JSON is explicitly never treated as an auth prompt (safe to poll). (`deadman_auth.py`;
  +6 tests.) Full suite **488 passed / 2 skipped**.

### Distribution / trust
- **App icon.** Generated `assets/icon.ico` (multi-resolution 16–256 px) so the Windows `.exe` is branded in
  Explorer/taskbar (build.py already passed `--icon` but the file was missing, so it was a no-op until now).
- **Real Windows installer.** New `installer/cyber-controller.iss` (Inno Setup) packages a `--onedir` build
  (added to `build.py`) and registers the standard Add/Remove Programs keys, so the app appears under
  **Settings → Apps → Installed apps** with an uninstaller instead of being a loose `.exe`. CI builds it on
  release (best-effort; unsigned — see below).
- **Checksums.** The release workflow now writes a `.sha256` next to each binary (Windows/Linux/macOS)
  so downloads are verifiable.
- **Trust guide.** New `docs/WINDOWS-SECURITY.md` explains the SmartScreen "unrecognized app" prompt (and how
  to *More info → Run anyway*), why an unsigned PyInstaller build draws AV false positives, and three ways to
  verify the download yourself (SHA-256, VirusTotal, build from source). Code-signing remains the cert-gated
  follow-up that retires the prompt for good.

## [1.4.0] (2026-06-29)

### Added
- **Smart installation / version-aware startup.** Cyber Controller now reconciles the persistent config
  in `~/.cyber-controller` against the running version on launch (`src/core/install.py`):
  - **Upgrade** (config from an older version) → carried forward silently (settings already deep-merge
    onto defaults; the AES-GCM vault carries its own format version) and the version marker is advanced.
  - **Downgrade** (config from a *newer* version — the "paths collide / overwrite old install" case) →
    the GUI prompts: **Keep & Continue**, or **Back up & Start Fresh** (the old config is *moved aside,
    never deleted*, so it's restorable).
  - **Fresh / same** → recorded, proceed. A `.installed_version` marker is written so future launches can
    classify correctly. Safe + silent for headless/CLI use.
- Single source of truth for the app version (`src/version.py`), used by the window title + the installer
  logic. +9 tests.

## [1.3.3] (2026-06-29)

### Added
- **Animated startup for the PyQt5 desktop.** A frameless animated loading screen (logo + indeterminate
  progress sweep + status text) now appears while the dashboard builds, then cross-fades to the main
  window. Motion follows the project's motion-design tokens (fade-in OutQuart ~320ms, linear looping
  progress, fade-out OutCubic ~260ms). Honors reduced-motion (`interface.reduced_motion` /
  `CC_REDUCED_MOTION`). Reserved for the full GUI only — the lightweight Tk/TUI/web UIs are unanimated.

## [1.3.2] (2026-06-29)

Launcher / interface-selection fixes.

### Fixed
- **The "Select Interface" launcher was hidden by the splash and missing a mode.** When you launch
  without `--ui` (i.e. double-click the exe), the app shows a chooser for which interface to run — but
  (a) the always-on-top startup splash (added in 1.3.1) was covering it, so it looked like the app never
  asked, and (b) it only listed **3** of the **4** advertised UIs. Now: the splash is closed *before* the
  launcher appears, and the launcher offers all four — **Full GUI (PyQt5) · Lightweight (Tkinter) ·
  Terminal UI (Textual) · Web Remote (Flask+SocketIO)** — matching the website. Dialog resized to fit.
- **Web Remote was unusable from a packaged build** — a `--windowed` exe has no console to print the
  server URL, so picking "Web Remote" appeared to do nothing. It now **opens your default browser** at
  the server URL automatically once the server is warming up.

## [1.3.1] (2026-06-29)

Installer-UX + reliability fixes.

### Fixed
- **"Installation error" on the Windows .exe was a slow, feedback-less startup.** The `--onefile
  --windowed` build self-extracts ~80 MB to a temp dir on launch (~15 s on a cold first run) with **no
  visual feedback**, so users saw nothing for 15+ seconds and assumed it failed. Added a **PyInstaller
  splash screen** (the cc logo) that appears within ~1–2 s of launch and is closed by `launch_qt()` once
  the main window is ready (`pyi_splash.close()`). Verified end-to-end: splash visible at t≈2 s →
  clean hand-off to the GUI. (Full diagnosis captured in the internal engineering notes.)
- **MinigotchiV3 profile crashed the Flash UI.** Its resolver pointed at `dj1ch/minigotchi-V3`, which
  upstream renamed to `dj1ch/minigotchi-ESP32` (the old path now 404s) and — unlike the other
  source-only profiles — had no `on_error` fallback, so resolving it raised an uncaught HTTP 404.
  Corrected the repo + added the graceful `source_only_empty` fallback. `halehound` given the same
  defensive fallback (builds from source; no `.bin` release assets).

### Notes
- Recommended follow-ups for the installer (documented, not all doable in CI here): a `--onedir` build +
  real installer (Inno Setup) for near-instant startup, bundle slimming, and code-signing (unsigned exes
  can trip SmartScreen/AV — the most likely cause of a genuine failure on an end user's machine).

## [1.3.0] (2026-06-29)

Security-hardening + UX release.

### Added
- **Secure container (opt-in).** App-internal saves (e.g. recorded command sessions) are encrypted at
  rest with AES-256-GCM in a gate-keyed container (`~/.cyber-controller/secure`) that is **sealed and
  unreadable while the access gate is locked** — the key lives only inside the unlocked vault.
  Ciphertext-only writes (no transient plaintext), GCM-authenticated (tamper fails closed), 0600 + ACL.
  Toggle in **Settings → "Secure Container"**; integrated with the duress wipe.
- **Brute-force lockout** on the access gate — persistent failed-attempt counter (survives restart) +
  exponential-backoff cooldown; constant-time password compare.
- **Duress self-wipe (opt-in, off by default).** After a configurable number of consecutive failed
  unlocks, securely wipe the app's own footprint (vault/keys/config/container). Honest scope documented:
  defeats casual/seizure access, not a forensic lab on wear-leveled SSDs.
- **Dual-depth Simple/Pro interface.** A streamlined Simple view (fewer controls per tab) and the full
  Pro view (default, zero penalty). Toggle via **View → Interface Mode**, the status-bar badge, or
  **Ctrl+M**; persists. Streamlines Flash/Settings/Health/Software/Macro/Cross-Comm.
- **4 new firmware profiles** (drop-in JSON): **T-REX** (LilyGo T-Deck), **MCLite** (MeshCore),
  **ESP32 Bit Pirate**, **Hydra32 / ESP32-Deauther** (multi-file, SHA-256-pinned; offsets verified from
  the upstream partitions.csv). Registry → 22 profiles (21 flashable firmware + custom loader).
- **esptool range guard** — a clear "install esptool>=4.7,<6" message if an out-of-range esptool (v6+)
  is installed, instead of a cryptic argparse failure mid-flash.

### Changed / Hardened
- **Boot/startup-bypass resistance.** Modifying an already-configured access gate (clear / change
  password / change policy / add key) now requires **passing the gate first** — no pre-auth reset.
- Locked-state data-leak audit + offline-posture audit completed (see `SECURITY.md`); no telemetry,
  all network is user-initiated firmware/OS download.

### Internal
- New test suites: secure container + macro-container integration, access-gate mutation auth, esptool
  version guard, dual-depth UI, Hydra32 profile. Full suite **452 passed / 2 skipped**; flash-argv
  golden regenerated (purely additive).

## [1.2.1] (2026-06-27)

### Added
- **In-app access-gate setup.** The admin password / physical USB key / unlock policy can now be
  configured from the GUI — **Settings → "Access Gate (Security)" → "Set up access gate…"** — not just
  the CLI. Backed by the same salted-scrypt verifiers + gate-keyed encrypted vault; changes apply on
  the next launch. Verified end-to-end (set/clear password, policy change, vault provisioned and
  ciphertext-at-rest, wrong password rejected).

## [1.2.0] (2026-06-27)

Major feature + reliability release.

### Fixed
- **The Windows `.exe` crashed on launch without an error message.** CI never bundled the Qt QSS theme and
  `apply_theme()` read it with no fallback under `--windowed`, so the frozen GUI died at startup. Builds
  now go through `build.py` (single source of truth) which bundles the theme + every resource, and theme
  loading degrades gracefully. Verified: the built `.exe` launches the full GUI past startup.

### Added
- **Software-OS flashing** — a *Software OS* tab + `--list-os` / `--flash-os` CLI to write verified
  bootable operating systems (**Kali, Tails, Arch**) to USB, separate from firmware. Latest version
  auto-resolved online; the bundled catalog works fully offline; integrity-verified (SHA-256 + OpenPGP).
- **Wardriving** (lawful, owner-authorized) — a *Wardrive* tab + core that logs GPS-tagged Wi-Fi as
  **WiGLE CSV** (`WigleWifi-1.6`) from a GPS NMEA port + the ESP32 Marauder scan output.
- **Physical-key access gate + encrypted vault** — gate the app behind an admin password and/or a
  physical USB key; vault data stays encrypted at rest until unlocked (fail-closed; no boot-sequence
  bypass).
- **Tails flashing** (`--flash-tails`) and **Dead Man's Switch** setup, working in the frozen build.
- The How-To tab explains each tab and feature. The new interface also includes tooltips.
- A weekly CI job that refreshes the bundled OS catalog versions/checksums.

### Internal
- Added 14 tests for the OS catalog, 8 for wardriving and tests for the new Qt tabs. The full suite passed.

## [1.1.0] (2026-06-12)

This release adds features and tightens security while keeping backward compatibility. The test suite passed for every change below. Entries that also passed hardware tests say so.

### Added
- **Unified Action Broadcast** — one intent verb (e.g. *Find APs*, *BLE Scan*, *Deauth All*) fans
  out to **every connected radio at once**, each in its own native command, with results converging
  back into the shared Target Pool. New `src/core/broadcast.py` engine, a `BROADCAST_CAPABILITIES`
  map on all protocols, and a Broadcast tab in the GUI. *Live-validated:* "Find APs" → BW16
  `AT+SCAN` (dual-band) + GhostESP `scanap` (94 APs) simultaneously.
- **GhostESP `.zip` bundle flashing** — GhostESP ships per-board zips containing a `merged.bin`;
  the profile now extracts and flashes that at `0x0`. Path-safe `download_and_extract()` with cache
  reuse. *Validated end-to-end on a classic ESP32.*
- **Meshtastic per-chip zip flashing** — handles the 128 MB per-chip archives (factory bin @0x0,
  bleota @0x260000, littlefs @0x300000) with a curated board list. *Validated on a Heltec LoRa V3.*
- **BW16 / RTL8720DN (Realtek AmebaD) flash backend** — first-class support for a non-ESP32 radio
  (dual-band 2.4/5 GHz), including the `bw16` serial protocol. *Validated on real hardware.*

### Security audit (all 10 findings closed)
- **High.** Pin + verify the SHA-256 of the BW16/RTL8720 firmware bundle before flashing.
- **High.** Never silently serve LAN traffic on the Werkzeug dev server — require a reverse proxy or
  an explicit `CC_WEB_ALLOW_DEV_SERVER=1` opt-in for a non-local bind.
- **Medium.** `subscribe_serial` is idempotent + rate-limited and `remove_line_callback` was added,
  killing a callback-leak / serial-emit amplification DoS.
- **Medium.** The firmware vault's GitHub *API* GETs now go through the same SSRF allowlist (manual
  redirect re-validation) as the binary download path.
- **Medium.** Session + CSRF token are rotated on successful login (session-fixation defense).
- **Medium.** `install_rayhunter` validates `admin_ip` as a literal IP before it reaches argv / a URL.
- **Low.** Explicit owner+SYSTEM **NTFS ACLs** on `~/.cyber-controller` and the web secret key /
  encrypted vault / settings (POSIX `0600` is a no-op on Windows).
- **Low.** The hash-chained **audit trail is now durable** — append-only, owner-only, loaded and
  verified on startup; the web remote warns if it has no audit sink.
- **Low.** Removed the misleading no-op password "zeroization" in the dead-man auth relay.
- **Low.** Strict **CSP nonce** for `script-src` (dropped `'unsafe-inline'`); all inline scripts are
  nonce-tagged and former inline `on*=` handlers moved to `addEventListener`.

### Changed / Performance
- UI perf (no visual or behavior change): HealthTab reads the cached system-health snapshot instead
  of a 100 ms GUI-thread `psutil` block; per-class memoization of protocol command lists; bounded
  terminal/log memory via `maximumBlockCount`.
- Bruce firmware repo updated to the canonical **BruceDevices/firmware** (formerly `pr3y/Bruce`).
- Firmware profile count corrected to the verified **19**.

## [1.0.0] (2026-06-11)

The first official release included a rebuilt flash engine, the web remote, baseline security controls and the first set of firmware and profiles.

[2.1.0-beta.3]: https://github.com/LxveAce/cyber-controller/releases/tag/v2.1.0-beta.3
[2.1.0-beta.1]: https://github.com/LxveAce/cyber-controller/releases/tag/v2.1.0-beta.1
[2.0.0-beta]: https://github.com/LxveAce/cyber-controller/releases/tag/v2.0.0-beta
[1.1.0]: https://github.com/LxveAce/cyber-controller/releases/tag/v1.1.0
[1.0.0]: https://github.com/LxveAce/cyber-controller/releases/tag/v1.0.0
