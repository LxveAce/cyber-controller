# Changelog

All notable changes to Cyber Controller are documented here. This project adheres to
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- A firmware file of your own can be handed to the app, through `/api/firmware-files`. The app says what the file is: a whole image or an app, and for which chip. The files are kept in `firmware-files` in the app's own folder, for your account only, and can be listed and deleted. A file can have 64 MB at most.
- A file of your own can be flashed, through `/api/flash-file`. The board is read first, and a file built for another chip is not written. A whole image goes to the start of the flash. An app goes into the partition the board's own table gives for one, and a board that was last updated over the air starts it afterwards. A file that is not known for what it is can be written as it is, at a place you name, after the app has asked. The pages of the workspace do not offer any of this yet.
- A whole image of your own that is written at a place you name, from 0x0, is held against the board's flash as it is without a place, and the size in its bootloader's header counts, because such a write leaves the header as it is. At any other place a file is written as bytes.
- An app of your own is written only by a board's table whose app partition and slot data each begin at the start of a sector of 0x1000 bytes. esptool erases from the start of the sector a write begins in, and would cut off the end of the partition before it.
- The answer for a file that is not known for what it is offers a place only on a board that said how large its flash is. On any other board a place is refused, and the answer says why.
- The line that a file is written at a place comes when its write begins, after every check that can still refuse it.
- A flash of a file of your own that was written and verified is answered so also when the system does not let go of the flash's temporary folder. The folder is left, and the log names it.
- The app can be asked what is on a port, to back a board up, to write a backup back and to erase a board, through `/api/board`, `/api/backup`, `/api/backups`, `/api/restore` and `/api/erase`. A restore and an erase ask whether they are meant. The pages of the workspace do not offer them yet.
- A restore of a board. A backup is held against the board before anything is written: it has to match the SHA-256 that was recorded when it was taken, to come from the same chip, and to fit the board's flash. It is written back byte for byte, and esptool checks the hash of what it wrote.
- A restore, and a file written at a place you name, keep the flash mode and speed in an image's header as well as its size. esptool is told to keep all three, so it does not take the first two from `ESPTOOL_FM` and `ESPTOOL_FF` where the computer has those set.
- A RuView view. Enter the address of a RuView Wi-Fi sensing server that you run, on this computer or your network, and the workspace shows whether it answers, what it reads from, how fresh the data is, the latest reading, the nodes, vital signs and the recordings, and starts and stops a recording. Nothing is shown as live that the server did not call live, a value the server did not report is shown as unknown, and values the page could not renew are marked stale.
- A log file at `logs/cyber-controller.log` in the user data folder. At 1 MiB the file is kept as `cyber-controller-<n>.log` and a new one is begun. The app deletes none of them: when 32 files are full, one line says so, and nothing more is written to a file until you delete one. The console goes on. Sign-in tokens and socket session ids are left out of it.
- The authorized-use notice is shown once on first run and must be accepted before the workspace is used.
- Ctrl+M switches between Pro and Simple, and the chosen depth is remembered.
- Recon, a new view for network scans. With Nmap installed it runs your own Nmap with any options and shows its output live. Without Nmap a built-in scanner does TCP connect scans, service detection and name lookups. Each scan lists hosts, ports, services, OS guesses and script results, and is kept until you delete it. Two scans can be compared, a scan can be exported as JSON or CSV and an Nmap scan also as its XML, and an Nmap XML file can be imported. A scan that is labelled intrusive or disruptive asks before it runs. Cyber Controller does not include or download Nmap.
- Recon listens through a board. A connected board that runs ESP32 Marauder is offered as an engine. It listens for Wi-Fi access points and the stations seen with them, or for Bluetooth, until you stop it or for a length you set. What it hears is kept with the scan as sightings and can be exported as JSON or CSV. The board gets its commands through the same send as the Console, with the same gate, labels and confirmations. The Wi-Fi survey only receives. A Bluetooth scan on this firmware sends scan requests to the devices it hears, and the page says so before it starts.
- Recon, Inventory: the hosts of every kept scan and what every survey heard, in one view. A host and a sighting with the same hardware address are shown as linked, and every link is marked as inferred.
- A guide to Recon, `docs/RECON.md`: what each of the three engines does, which scans ask before they run, how to read what a board reports, and a table of Recon beside Nmap.
- Recon scans the network a board has joined. A Marauder board that has joined a network runs a ping sweep, an ARP sweep, one service's port on every address, or every port of one address, and what answers is listed as hosts and open ports like any scan. A board says what answered and nothing else, so an address or a port that is not listed is not known to be down or closed. It does not say when a sweep is finished either: a sweep runs until you stop it or for a length you set, and the scan says so.
- An unlock panel on the Selected Device card for a board waiting at its Dead Man's Switch prompt. It shows what the board printed and the attempts the firmware reports, and sends the password once. The password is not logged, audited or kept.
- An Identify button for a connected board. It asks the board what it runs and names the firmware when the answer proves it.
- Settings, Safety: "Identify boards as soon as they connect", off by default.
- Running a macro asks for the values its placeholders need.
- A macro editor under Operate, Macros. Write a macro step by step, pick commands from the firmware's own list, reorder steps, and save, rename, duplicate or delete it. No device has to be connected. The page asks before unsaved changes are dropped, and a macro changed somewhere else is not overwritten.
- Macros can be recorded. Press Record, send commands to a connected device from the Console, the Terminal or Broadcast, and the commands become the steps of a new macro with the pauses between them.
- A step can check the board's reply. "Expect in reply" is a pattern the answer must contain within two seconds, or the macro stops at that step.
- `--no-browser` for browser mode. The server starts and no browser is opened.
- The Windows installer accepts `/NOICONS` and then makes no Start-menu shortcuts.
- `CyberController.exe` carries its version. The file's Properties page shows it.
- `--recover-gate` rebuilds an access-gate configuration that cannot be read, from the admin password or an inserted key that opens the encrypted vault. Before, the only way on was `--clear-gate`, after which the app would not start and its advice was to delete the vault.
- The access gate is set up, changed and removed in Settings, Access Gate: a password, a USB key on a removable drive, what a start asks for, a recovery code, and removing the gate. Before, the gate could be set up only from a terminal, and the packaged Windows build has none. A change is taken only at this computer, and a gate that is set asks for its password, its key or its recovery code again first. After a first password or key the app holds the encrypted vault at once, with no restart. If a successful change has an unreadable answer, the card says it may have happened and reads the gate's state again.
- A recovery code for the access gate, for a forgotten password or a lost key. `--new-recovery-code` makes one and shows it once. Typed where the password is asked for, it opens the app whatever the policy, and `--recover-gate` takes it too. A new code works beside the one before it until it is confirmed or used. `--remove-recovery-code` removes it. Before, a forgotten password or a lost key meant deleting the vault and everything in it.

- Settings, Activity Log. The app has always kept a log of what was done with it, and now shows it: where the file is, how large it is, that it is not encrypted, and its last 200 records in plain words. Check walks the log's hash chain and says whether it is whole. Clear empties the log, at this computer only and after the access gate has been asked again, and tries to leave one record that says so. Its answer says when that record could not be written.
- Settings, Access Gate sets the duress wipe: after how many wrong secrets in a row the app destroys its keys. The card lists what goes and what stays, and the number is typed twice to turn it on. Before, it could be set only from a dialog that nothing opens.
- `--reset-after-wipe` starts a copy fresh after its duress wipe ran. A packaged build asks the same in a box at the next start. A folder the app cannot list counts as remaining; if the container cannot be removed, the refusal names it and the wipe mark stays.
- The access gate writes to the activity log: an unlock and what it was made with, each wrong attempt, a start that was refused and why, and each change of the gate, whether it was made in Settings, in the setup dialog or from the command line. It never records what was typed.
- `scripts/check_wheel.py` builds the Python package from a clean copy of the checkout, compares it file by file with the source, installs it into a new environment and starts it. The Tests workflow runs it on every push. No job built the package before, and the script that checks one had gone on asking for a page template that was removed.
- A flash can be asked for as the app alone or in full, through `mode` on `/api/flash`: "app" or "full". Any other word is refused before anything starts. With no mode the flash is what the firmware's profile says, as before. The final `flash_progress` event carries `mode`, the mode a firmware of parts was flashed or refused in, and `try_mode`, the other mode where that one gets past the refusal. The pages of the workspace do not offer this yet.
- The image an ESP8266's ROM loads, written at a place of 0, is written as it is without a place: esptool sets the size in its header to the board's. Before, a place of 0 kept the size the file was built for. At any other place the file is still written as bytes.
- An app of your own is not written by a table in which another partition begins in the last sector of the app's partition. esptool erases whole sectors up to the end of what it writes, and would cut off the first bytes of that partition. The answer names the partition.
- An LxveOS board in `/api/devices` carries `tx` in its `telemetry`, from its status line: whether its build can transmit attacks at all.
- LxveOS: a board's one-tap commands include Stop the evil portal (`evilportal stop`) and Stop BLE HID injection (`badble stop`).
- What each connected board can do to a found network, station or device, through `/api/targets/actions`: every action with the commands it would send, its danger and the words you are asked with. One is run through `/api/targets/action`, with the same Dead Man's Switch check, consent and request limit as a typed command. It is refused before anything is sent when its commands changed since the list was made, for example after a new scan, or when the port is busy with a flash or another action. A run cut off part way says how many commands went, and one whose last write the app cannot be sure of says so. Neither is tried again. A target action is not put into a macro being recorded. The pages of the workspace do not offer this yet.
- A target action that sent a command is in the activity log, with its commands, the target, the port and how many of its commands went.
- The record of a target action that was cut off holds only the commands that went, and is said to transmit only when what went does. A command whose write the app cannot be sure of is named apart, as not known, with a password left out of it. The activity card shows both.
- What a diagnostics report will take out before it is shown, in `src/core/redaction.py`. The secrets, user names, computer names, network names and device names the app holds are taken out by their value, case ignored for names and for secrets of sixteen hex digits or more, and two that overlap go whole as one. So are quoted and flagged passwords, keys, tokens and session ids, `Basic` and `Bearer` credentials, the user and password in a URL, the query of a signed download link, also URL-encoded once or more, private keys, a PuTTY key's private lines, also quoted or logged, and an SSH2 key between lines of four dashes (a key written whole and plainly goes from its BEGIN line to its END line, and any other key, cut off, dressed, or logged between other lines, loses its BEGIN and every run of sixteen or more of base64's letters in the lines from it on, until thirty-two lines in a row hold none, while those lines stay, so a path, a hash or a long name near such a key goes too), GitHub tokens, emails, MAC addresses in three forms, IP addresses that are not loopback, coordinates, WPA hash lines in any case and a PMKID as a board prints it. An address or a MAC written right after a word goes with the word, as in `ip_2001:db8::1` and `id7192.168.1.5`, and so does a port after such an address, as in `src_192.168.1.5.443`, while a C++ name such as `std::bad_alloc` and a date and time written with dashes stay. The home folder, and on Windows its short form such as `JANEQ~1.EXA`, becomes `~` in any case and either slash, also URL-encoded once or more, a folder beside it whose name goes on from the home's, as `Jane.old`, is a path, other folders of a person, a drive or a share, however its slashes are written, also URL-encoded once or more or as a `file:` or `smb:` address, become `<path>`, and ports become `<port-1>`, `<port-2>` and on, the same name always the same mark, also with a serial number in it. Each kind has its own mark and is counted, so are the lines that lost something to a private key and the runs taken after a key that did not end plainly, and names under three characters and secrets under four are not looked for and are counted too.
- One capture is deleted with `DELETE /api/captures/<key>`. Its record goes, and a capture file it names is left where it is. The capture a crack is running for is not deleted until the crack ends. Beside its rows `/api/captures` now says how many captures the list keeps and its limit, how many new ones it did not keep, whether it is full, how many rows of its file it could not read, whether it is saved, and in words what is wrong with its file. The pages of the workspace do not offer this yet.
- One target is removed from the target list with `DELETE /api/targets/<key>`, and `GET /api/targets/state` says how many targets the list holds, its limit, how many went from it because it was full and whether it is full. One BLE report is removed with `DELETE /api/ble-observations/<id>`, the BLE report list is emptied with `POST /api/ble-observations/clear`, and a full BLE history in memory is emptied with `POST /api/ble-history/clear`. Each is a record in the activity log. The pages of the workspace do not offer these yet.
- The oldest older file of the activity log can be deleted by itself, through `DELETE /api/activity-log/files/<name>`, at this computer only and after the access gate has been asked again. Only the oldest is taken, so that the files that are left can still be checked, and the file the log is writing now goes only with Clear. The app tries to record the file's name and how many records it held; the answer says when that record could not be written. `/api/activity-log` lists the files, oldest first, with their sizes and the times of their first and last records, and says when the log is full and what it did not write. The pages of the workspace do not offer the delete yet.
- A wordlist that was downloaded into the app's folder can be deleted, one at a time, through `DELETE /api/wordlists/<name>`. Only a `.txt` file that lies in that folder goes. The lists that come with the app, and a list of your own that the cracker reads where it is, are never deleted. A list that a running crack is reading is refused until the crack ends, and a list that Windows will not let go of is refused in the system's words. The activity log says which list was deleted.
- The app's log files can be listed and deleted one at a time, through `/api/logs`. The list gives each file's name, size and when it was last written, and says when the log is full and how many lines were not written or may not have been written after a stream error. The file the app writes to now is not deleted. Once a file is deleted, a full log writes again, and its first line gives the same count and uncertainty. A log file named with `--log-file` is kept the same way, and the list says only that the log is written elsewhere. The pages of the workspace do not offer this yet.
- Two copies of the app, or the app and one of its commands in a terminal, can write their logs to one folder. Each sets a full log file aside under a number of its own, and neither replaces the other's file.
- A line of the log that could not be written to a file, because the disk was full or the folder was gone, is counted as one not written, and the first line written after it says how many were not written. Only files count toward the 32 log files that are kept: a folder or a link with a log file's name does not.
- A diagnostics report made once, in `src/core/diagnostics.py`: `build_report` gives its text with the SHA-256 and the size of its bytes, so what a person reads is what is saved. It holds the person's note of up to 4,000 characters, ten facts by name (any other fact is named with no value), and this run's newest 300 log records, the end of the log file or no log, and stays under 512 KiB by leaving out the oldest records and saying how many. A log file that is not a plain file, such as a pipe or a device, is not read, and the report says so. Neither is a link at the log file's place, which is never followed, nor on Windows a file another program keeps, such as one in a folder that syncs, which reading could fetch from another computer. A log file whose name Windows can take for a device, and on Windows one on a network path, are not read either, and nothing is asked of the system or the network for them. The report says which of these it found. All it holds but its own words goes through the redactor once, so a name that is also one of its words is not given away by a mark, and the report begins by saying that the app has not sent it, what was taken out by kind, and what it cannot take out. Nothing in the app shows a report yet.
- `/api/mesh/status` takes `?port=` and answers for that port's Meshtastic node. Without a port it answers for the only one, or says that none is connected and identified, or that there are several and lists their ports.
- The mesh status of a node says how many other nodes it knows and how many of them it heard directly, as counts only, and its region and preset by name. Its identity gives the node's id and hardware model.
- Each answer of `/api/mesh/status` that withholds the node's state says why in words, in `message`. A node whose backend lost part of what it sent says to disconnect it and connect it again.
- The app can keep the messages a Meshtastic node hands to it, and send one as your own. The 1,000 newest messages are kept for each port, in memory only, so they are gone when the app closes. At 1,000 the oldest message of the port goes for each new one, one that came in or one you sent, so that nobody on the mesh can stop you from seeing or sending a message by sending many, and the list says how many went since it was last cleared. A repeat of a message that went is not kept again while it is among the last 10,000 that went from the list. You can delete one message or all of a port's. A message is held against what the node told the app before it goes: a channel that is set up, a node in its list, and 233 bytes at most, counted in bytes. A refusal says why and ends "Nothing was sent." A sent message is kept as sent, and the app says "The mesh does not confirm delivery"; one whose write failed with no word on whether it arrived is kept as uncertain. The pages of the workspace do not offer any of this yet.
- `/api/mesh/messages` lists the Meshtastic messages of a port, sends one as yours to everyone on a channel or to one node named by its id, deletes one, and clears all of a port's once the request says it is meant. A board at its Dead Man's Switch gate is answered in the gate's words, with `gated`. Each message kept, one that came in or one you sent, goes to every open page as the event `mesh_message`, and one that went from a full list to make room as `mesh_message_dropped` with its id, before the message that took its place. While messages have gone, the list says how many in `message`. The pages do not offer any of this yet.
- `/api/mesh/nodes` gives the nodes and the active channels a connected Meshtastic node told the app of: name, id, hardware, role, hops, the signal of the last packet the node heard from each, its last-heard time by the node's clock, and battery. No position, altitude or key is in it.
- The activity log has a line for a Meshtastic message sent, with its port and whether the app knows it went, and one for the messages of a port cleared, with how many. Neither holds the text or the other node.
- One intent to every capable board at once, such as Find APs, Deauth All or STOP ALL, through `/api/broadcast/intents` and `/api/broadcast/intent`. The list gives each intent with how many boards are ready for it, the commands each board would be sent in its own firmware, why a board is left out, and the words you are asked with before an intent that transmits. An intent is sent only while those commands are still the ones you were shown, with the same Dead Man's Switch check, consent and request limit as a typed command. STOP ALL is never refused for the request limit, and it leaves out a board at its Dead Man's Switch prompt and stops the others. A board busy with a flash or another action is left out by name. The answer gives each board's account, says when the app cannot tell whether a command reached a board, and is not tried again. An intent is not put into a macro being recorded. The pages of the workspace do not offer this yet.
- Each board an intent went to is in the activity log, with the commands that went and whether they transmit.
- STOP ALL pressed again while an earlier one is still being sent to a board sends that board nothing more and says "STOP ALL is already being sent to COM7." Every other board of the request is sent it as before.
- An intent that fails in the app part way says for each board that the app cannot tell which commands reached it, and records each one. It used to end in an error with no words and no record.
- The activity log says an intent went to "one of several boards" only when it went to more than one, and says "Tried to send" when the app did not see the write end.
- `GET /api/firmware-list` gives the firmware list to a program: every firmware as a row, with why the workspace cannot flash it on this computer, the kind of that reason, its tool and whether the tool was found, and the groups the rows are in. It lists the firmwares the app read at its start, as the flash route knows them. It takes a signed-in session, only reads, and records nothing in the activity log.
- Meshtastic builds for its nRF52840, RP2040 and RP2350 boards, such as "rak4631" or "meshtastic-pico2w-2.5.0", can be flashed through `/api/flash` with `"unproven": true`: the flash copies the build's UF2 file to the one board in bootloader mode, as the flash tab of the older window did, and needs no port. Without the word the answer is 409 with `"confirm_required": true` and "No board has shown this firmware flashed with a copy to a UF2 drive yet, so the workspace does not offer it.", and nothing starts. Before, such a build went to esptool on the port that was named, cut that port's connection and was refused as a build of another chip.
- Each row of `GET /api/firmware-list` says in `port` what its flash does with a serial port: "handed" to the tool, "freed" for qFlipper, which is not handed it but has the app's connection on it closed first, or "none" for a tool that finds its board itself.
- `GET /api/downloads` lists what the app keeps of its downloads, the newest first: the firmware, release and build each one is of, its size and when it was kept. `DELETE /api/downloads/<name>` deletes one with its record, and the activity log says so. Before, the store refused a download at 2 GB and nothing in the app could make room.
- `/api/variants` says when GitHub gave its list, why GitHub was not asked and until when it takes no more requests, and for each build that esptool writes the release of the copy kept on this computer.
- The final `flash_progress` event says the release that was written, when the copy was kept where a kept copy was written, why GitHub was not asked and until when it takes no more requests.
- `POST /api/cancel` asks the work on a board's port to stop: a reading, a backup, a restore, an erase, a flash or a flash of a file of your own, named by the id its events carry, a flash's `flash`, or by the port alone. It answers that the stop was asked, which is no proof that the work has stopped. A write is stopped in its middle only when the request says `confirm`, as an erase is asked, since the board may then not start until it is flashed again. Anyone signed in may cancel, and the activity log says who asked.
- Work that was cancelled says so in its last event, with `stopped` "cancelled", and in words: "Cancelled. Nothing was written.", no backup made or nothing erased; that a write was cut in its middle, so the board may not start until it is flashed again, and can be; that an erase the chip already had may run to its end; and for a tool that is not esptool, that what it had written is not known. Wherever the app ended esptool it asks for the board's reset button to be pressed. `/api/board` answers `not_read` "cancelled" for a reading that was cancelled.
- `POST /api/cancel` answers 409 `cannot_stop` for the Realtek tool, a Rayhunter install and a copy to a UF2 drive, with or without `confirm`: "The app cannot stop this work on <port>. It goes on to its end." Nothing the app has can stop them, and no record says that a stop was asked.
- `GET /api/targets/actions` gives each action a `doubt`: for an action on a row's number, why the scan that row came in may not be the board's own list, in plain words that name no network, else empty. Beside it, `names` gives what the board's list read at the rows the words are about, each with its `row`. The page does not show them yet.
- An LxveOS board's arm gate in the workspace, through `/api/arm`: ask the board for a code, send the number you typed, ask its state, disarm it, and read what it said of its gate since it was connected, in words. The app never fills in the code and keeps it in no answer, record or log. Disarm is never refused by the limit on requests or for a code sent with it, and a disarm pressed again while one is on its way sends nothing more and says so. A board that does not answer is said not to have, with what to do when it is locked. A board whose firmware the app does not know is told so, and is sent nothing.
- Each arm step sent to a board is in the activity log, with the port, the step and the state the board said after it when the app took its word, never the code. A disarm reads as sent, with what the board then said.
- `/api/safety-state` names each connected board that says it is armed or waits for its code, in `armed_boards`, and each attack a line reported as started without an answer to the app's stop, in `still_running`. Either makes it say ARMED. A disarm does not end such an attack. A nearby name can write the start line, so the list does not prove the attack is running.
- Confirming an attack to an LxveOS board that is not armed says what the board last said of its gate since it was connected, that a device near it can write that line so the app cannot be sure of it, and that the command may transmit. Where the board has not said, said a word the app does not know, or is armed longer than the app can count, it says the app does not know whether the board is armed. The attack is still sent once it is confirmed: the board is the gate.
- `/api/safety-state` says `sure: false` and `armed: true` while the app cannot be sure of a board, and names each such board in `not_known` with why, in words: it has not said its state since it was connected, said a word the app does not know, said it was armed when its connection ended, or was running an attack when its connection ended that the board has not said stopped since in answer to the app's own stop. What a board says of its gate holds only for the connection it was said in. Pages are told when a board's word or the end of its connection moves this state.
- An LxveOS board's word that it is not armed, cannot transmit, or that an attack it ran stopped is taken as what it last said only as its answer to the app: the first such line after a step of the arm gate, or after arm, disarm, status or a stop sent from its terminal, within the 1.5 seconds a step waits, when the board had printed nothing for a second before it, and not while the app saw its evil portal or karma access point start, unless the app sent the portal's stop. A network's name, a station's and what a portal's visitor typed are printed as they came and can hold a whole line of the board's, so such a line from anywhere else changes nothing. A word that the board is armed, or that an attack started, is taken from anywhere. An answer the app does not take names the board in `not_known` of `/api/safety-state` as `not_taken`, with why in words, and the words before an attack then say the app does not know whether the board is armed. The line the board logs when it starts is no longer read: after a reset, what the app saw running stays until it is stopped through the app.
- `tests/test_nothing_removed_on_its_own.py` reads the app's source for removals of these shapes: a file or folder deleted, a file moved over another (`os.replace`, a path's `rename`, `shutil.move`), a rotating log, a bounded list or queue (`maxlen`, `pop(0)`, `popleft`, `popitem(last=False)`), and a slice that keeps the newest. It holds each against one list with its reason: a person's own delete, what the app made and never finished, working state, no data, a live list that counts what went, or a store writing a whole new copy over its older one. A new removal fails the test with its file and function until somebody says whether it is a person's data. A removal of another shape is not found by it: an entry taken out of a table in memory, a `clear()`, or a write that opens a kept file over it. Before, a deletion of the oldest activity log file was added and every test stayed green.
- A diagnostics report from the workspace. `POST /api/diagnostics` makes one of a note and the log asked for, and answers its whole text, its SHA-256, its size, what was taken out, and the plain address of the public issue page, which the app never opens and puts nothing of the report in. Every Wi-Fi key the app recovered, as text and as hex, each capture's PMKID and hash line, the same of a saved capture the list could not read, every token, password and key of your settings, also one written as a number, kept in a list or an object at any depth, or under a field of an object so named, a RuView address that holds more than a host and a port with its password and each value of its query whose key names a secret, `GITHUB_TOKEN`, `GH_TOKEN`, `CC_WEB_PASS` and a web password the app made are taken out wherever they appear, and so are the names the app holds, a board's USB serial number, a device's tags and the RuView host's name and user among them, and each part of the RuView address that can be a token, which is taken out only where it stands as a whole word. The web user is taken out only when you named one, so the default `admin` stays as you wrote it. Your own secrets and names, your boards' and this computer's are always looked for: the names of networks and what captures hold are looked for after them, the newest capture first, as far as the report's limit of values allows. A value that was too short to look for, was not text or did not fit, and any other part of the RuView address, which is looked for only with the rest of it, is counted in the head, once however often it was held. A character UTF-8 cannot hold is written as `?`. `GET /api/diagnostics/<id>` gives the same bytes as a file to save. Both answer only at this computer, to a signed-in session. The newest four reports are held in memory, each for 30 minutes by the clock of the wall as well, so a computer that slept gives none out, and no file is written. Each download is written in the activity log with its size and SHA-256, and a request for its headers alone writes nothing. A part of the app that cannot list its names, or a settings file that cannot be read, no longer stops a report: its head says what may not have been looked for.
- `POST /api/device/relayed-firmware` says which firmware the board behind an LxveNode runs, by its name, and an empty name goes back to none. The app then reads that board's lines with that firmware's parser, from the moment it is chosen and on every later connection while the node's record stays (`relayed_firmware`). It is not given back when the node's port goes away and comes back, even with the same USB vendor, product and serial number: the app cannot be sure that is the same node, and the board behind it, reached by radio, can change while the node is away, so it is named again then. It is not kept across a new start of the app, and the node's record then shows it empty. It refuses a port that is not an LxveNode ("COM9 is not an LxveNode, so it relays nothing."), a name the app does not know ("nosuch is not a firmware the app knows.") and the node's own firmware ("lxvenode is the node's own firmware. Name the firmware of the board behind it."). Until one is chosen the far board's lines are shown as plain text, as before.
- When a routing rule sends a command, the destination board's terminal says which target a board reported and that a nearby device may have made it print the row. If the write raises, the terminal says the command may have reached the board.
- Adding or arming a dangerous routing rule asks for consent with words that say a nearby device can make a connected board report a target that is not there, with an address or a name it chose.
- Signed-in reads of `/api/version` now include the running version, the recorded version, the installation outcome and any warning.
- Firmware rows now say which outside tool their selected backend needs, where the app found it, what it could read of its version, whether its command is known to work, and what to do next. `GET /api/firmware-requirements` can check a selected profile and build on request. It starts a bounded version check only with `check_versions=1`; an ordinary firmware list starts none.
- `GET /api/recon/requirements` gives the Nmap path and version Recon found and says that its built-in scanner needs no outside tool. The active Orbic install says it needs no adb, while the retained legacy install still does.

- Local OS workspace routes can prepare Tails, Kali Live, Arch, and Parrot images, show their source and check state, and write one after an erase question names the selected disk and its volumes. The question always warns that the app cannot distinguish blank media or copies made from one image, and says not to change the medium after answering. The selected drive and checked image are compared again before writing; the raw write handle checks the confirmed disk signature. Work status reports the write and read-back; an unfinished-write note stays with its medium. Closing during confirmation checking ends the job before writing. On Linux and macOS, the bound workspace write requires the app to run with administrator rights, so it offers no erase question otherwise. A ready job can be cancelled and expires after 15 minutes. The Software OS page does not offer these controls yet.
- Signed-in reads of `/api/help/guide`, `/api/help/howto` and `/api/help/terms` give the bundled workspace guide, How-To and full Terms as plain text without a network request. The Qt guide remains available to the Qt window. The workspace page does not show these texts yet.
- `GET /api/analyzers` gives a signed-in, read-only BLE and Wi-Fi analysis snapshot with device and network rows, recent BLE signal samples, Wi-Fi channel counts and reported security grades. The workspace page does not offer it yet. A name printed by a board can forge a whole observation row, so the reported identities are not verified.
- Settings has one Theme choice, Dark. It is saved with the other settings and read back on a new start. The workspace already uses Dark; choosing it changes no colors. If the settings file cannot be written, Save and Reset say the changes hold only until the app closes.
- Serial Defaults offers 19200, 38400 and 57600 baud alongside the five existing rates. A selected rate is saved and used on the next connection. If the settings file cannot be opened, the card says the change holds only until the app closes.
- `POST /api/device/firmware` lets a signed-in person choose a connected board's line-based parser and command table when that firmware has a STOP ALL line. It refuses firmware with no STOP ALL line and refuses a node link itself until it answers Identify; it also refuses a choice while the board's Dead Man's Switch gate is showing. A choice writes no bytes to the board and drops earlier proof only when the firmware name changes; a chosen name is identified only if that same firmware answered Identify on this connection. Clear is offered only while a choice is in force. It restores the name the board had before that choice on this connection, keeping proof only if the name is the one proved on this connection, or leaves the name empty if none was known; the answer says whether STOP ALL will send that firmware's stop lines, send nothing because it has no line, or send nothing until Identify names it. A new device record after a physical replug loses the choice. Each accepted choice and clear is in the audit trail with the person, port, and names before and after. The workspace page does not offer this choice yet.
- `POST /api/device/firmware` lets a signed-in person choose a connected board's line-based parser and command table when that firmware has a broadcast command table. It refuses firmware with no broadcast command table, explains when STOP ALL has no line for it, and refuses a node link itself until it answers Identify; it also refuses a choice while the board's Dead Man's Switch gate is showing. A choice writes no bytes to the board and drops earlier proof only when the firmware name changes; a chosen name is identified only if that same firmware answered Identify on this connection. Clear is offered only while a choice is in force. It restores the name the board had before that choice on this connection, keeping proof only if the name is the one proved on this connection, or leaves the name empty if none was known; the answer says whether STOP ALL will send that firmware's stop lines, send nothing because it has no line, or send nothing until Identify names it. A new device record after a physical replug loses the choice. Each accepted choice and clear is in the audit trail with the person, port, and names before and after. The workspace page does not offer this choice yet.
- Local OS workspace routes can prepare Tails, Kali Live, Arch, and Parrot images, show their source and check state, and write one after an erase question names the selected disk and its volumes. The question always warns that the app cannot distinguish blank media or copies made from one image, and says not to change the medium after answering. The selected drive and checked image are compared again before writing; the raw write handle checks the confirmed disk signature. Work status reports the write and read-back; an unfinished-write note stays with its medium. Closing during confirmation checking ends the job before writing. On Linux and macOS, the bound workspace write requires the app to run with administrator rights, so it offers no erase question otherwise. A ready job can be cancelled and expires after 15 minutes. The Software OS page does not offer these controls yet.
- Signed-in reads of `/api/help/guide`, `/api/help/howto` and `/api/help/terms` give the bundled User Guide, How-To and full Terms as plain text without a network request. The workspace page does not show them yet.
- Signed-in reads of `/api/version` now include the running version, the recorded version, the installation outcome and any warning.
- `GET /api/firmware-list` gives the firmware list to a program: every firmware as a row, with why the workspace cannot flash it on this computer, the kind of that reason, its tool and whether the tool was found, and the groups the rows are in. It lists the firmwares the app read at its start, as the flash route knows them. It takes a signed-in session, only reads, and records nothing in the activity log.
- Quartermaster Node firmware in the flash list, for ESP32-C5, C3, C6 and S3 boards. The image is downloaded from the upstream repository at a fixed commit when you flash, and its SHA-256 is checked before anything is written. A flash is a first install: it clears the node's own settings. The update that keeps them is not offered, because the app cannot read a board's partition layout.

### Changed
- On Windows the interface chooser and the unlock prompt of the access gate are dialogs of Windows itself. The Windows build no longer carries PyQt5, which made up more than half of it: the folder build is 58 MiB where it was 138. Linux and macOS are unchanged.
- The unlock prompt of a gate with only a password, or only a key, asks for that one thing. It used to say "Enter the admin password AND insert the physical key" either way.
- After a duress wipe the app stays shut and says why. Before, the wipe removed the access gate along with the keys, and the next start let in whoever had been guessing.
- Only a wrong secret counts toward the duress wipe. The right password with the USB key not in no longer counts, so forgetting the stick cannot destroy your data. It still counts toward the lockout.
- The duress wipe is set to 3 wrong secrets or more. 1 and 2 are refused, and a 1 or 2 that an older version stored is read as 3.
- A duress wipe is recorded in the activity log, with the start it refuses and the fresh start.
- A password in a command is left out of the activity log. `join -a 3 -p <password>` is recorded as `join -a 3 -p [removed]`. Which commands carry a password is read from the app's command lists for each firmware, and what follows `--password`, `psk=` and the like is left out on any firmware. The board still gets the command as typed. Records that an earlier version wrote are not changed: the Activity Log card says when the log still holds some, and clearing the log removes them.
- The activity log is limited to about 16 MB. At 4 MB the file is set aside and a new one is started, and three older files are kept. Before, it grew without limit and was read whole at every start.
- A client that is not signed in can no longer add a line to the activity log with every request. The first refusal is written and the ones that follow within a minute are counted. Keys typed into the host terminal are counted the same way.
- A failed web sign-in records the user name only when it is the right one. Anything else may be a password typed into the wrong box.
- The macro list shows every saved macro, plain and encrypted, and names the files in the macros folder it left out and why. Two macros with the same name can both be played.
- A recording stops taking steps at 128 and says how many commands it left out. Its first step no longer carries the time it took to send the first command.
- Opening the server address in a browser goes to the workspace. The older pages stay reachable at /devices, /flash, /targets, /nodes and /remote.
- Closing the interface chooser quits. It used to start the desktop interface.
- The "Web based" choice says it opens in the browser on this computer and names what another device needs.
- Settings, Remote Access shows the desktop session's one-time password.
- Closing the app during a flash still waits for the flash to finish. The log now says which port it is waiting for, and after 15 minutes the app gives up with an error that names what was still running.
- The Tkinter and terminal (Textual) interfaces are removed from the source and from packaged builds. Neither could be started any more. `--ui tk` and `--ui tui` still open the browser interface with a notice.
- The `tk` and `tui` install extras are removed, and `full` no longer installs Textual.
- A failed update check now says why: no connection, GitHub rate limit, GitHub error, timeout or an unreadable answer.
- "Check now" in the minute after an update check shows that check's result. It used to show "check failed". Settings, Updates opens on the result of the check made at start.
- An update check that could not reach GitHub can be tried again at once. The one-minute wait applies after GitHub has answered.
- "Touch mode" is removed from Settings, because it had no effect in the workspace. The settings API no longer accepts flash verify, auto backup or flash mode, which no flash path used.
- The Firmware list offers Flash only for firmware this build can flash on this computer. Other firmware is listed with the reason, and illegal-tx and lab-only labels are shown.
- Connecting to a board no longer sends it anything. The app used to type `help` and `status` into every board as it connected. A board at a Dead Man's Switch prompt can count a typed line as a wrong password, and one that printed its prompt before the port opened gives no sign of it. Connect now listens, and Identify is a separate step.
- Identify sends one command to a board that stays silent and never repeats a command. The old probe sent up to six. A Meshtastic node is asked with its binary request only when the device is set to Meshtastic, not as a fallback for a board that did not answer.
- Routing rules send only to a board identified on the current connection. A rule that fires for any other board says why on that board's terminal.
- A dangerous command is confirmed on the server for every way of sending it: typed, button, broadcast, macro and the terminal socket. The two Safety settings decide whether it asks.
- A routing rule's command is judged again when it fires, with the target's values filled in. A dangerous one goes out only from a rule that was armed for it, and the SAFE lamp reads ARMED while such a rule is enabled.
- A broadcast is sent to each board as a single command through the same checks. One board at its Dead Man's Switch prompt stops the whole broadcast.
- The version is 2.1.0-beta.1. A release cannot be built from a tag that names another version than the source does.
- A Windows build is made from a fixed list of packages, `requirements-build-windows.txt`, so two builds of one version hold the same libraries. The installer is compiled with one fixed version of Inno Setup.
- A Windows release is started before it is uploaded. Both downloads are asked for their pages, the app is checked for every data file it looks up, its window and its interface chooser are opened, and the installer is installed, upgraded and uninstalled.
- The old tab window's code is no longer packed into builds. Nothing could start it. The aircrack-ng pack is packed into Windows builds only, where it runs.
- `--gate-status` and Settings show the same access-gate state, in words, and say when the gate's settings or the encrypted vault cannot be read. Settings used to show a damaged gate as not set up.
- When the key that is in already satisfies the access gate, the app starts without asking. A gate with only a key used to wait for Enter, and one that takes a password or a key showed the unlock prompt anyway.
- The encrypted vault keeps no keyslot for a password or a key the gate no longer has. After `--recover-gate`, a key that was lost used to go on opening the vault's file.
- `--clear-gate` removes the access gate and keeps the encrypted vault. The app then starts without asking and opens the vault itself. Until a password is set or a key is made again, the vault's data is protected by nothing but the file permissions, and the command says so. It used to leave a vault with no gate in front of it: the app would not start, and the advice was to delete the vault. On a gate whose settings cannot be read, `--clear-gate` first asks for what opens the vault.
- A start that the access gate refuses says why: settings that cannot be read, a vault with no gate, or a lockout and how long it lasts. Each message names the way out. It used to say only "Access denied".
- A USB key can be on a drive that reports as fixed. An external SSD says it is fixed, and so do many large sticks. The app looked for a key on removable drives only, so such a drive could hold no key. On Windows it now also looks in the top folder of every other drive, except the one that Windows or the app's own data is on. The lists of drives mark such a drive as one that reports as built in, and `--gate-status` says where the key is.
- The Linux and macOS builds are made with the PyInstaller version the Windows build is made with. Before, each took the newest version there was on the day.
- Each bundled lookup table, MAC vendors and Bluetooth company names, ships with the note on where it comes from, in every build and in the Python package. The Bluetooth table's note holds the licence of its source in full. That licence is BSD 3-Clause, and the note had called it MIT.
- Flashing asks which build is for your board. With no build chosen the app wrote the firmware's default for the chip, and for a firmware with many boards that is one board's build, which leaves a blank screen on another. It now takes the only build there is for the board's chip, and where there are several it stops before any download and offers them in the firmware's picker.
- A build that was chosen and is not for the board's chip is refused, and the builds for that chip are offered. It used to be replaced by the default, with one warning line in the log. The refusal says which of two things is the matter: the release has that name for another chip, or it does not have the name at all, which happens when a list is older than the release. A firmware with no build for the board's chip says so.
- The board is asked what it is before every flash through esptool, before anything is fetched, and what it says is what counts. A board that does not answer is not flashed. It used to be taken for a classic ESP32, or for the chip its firmware's profile names, and a build for that chip was downloaded. A firmware whose release has builds for more chips than its profile lists can now reach them.
- The chip is read only from the lines in which esptool states it. A port whose name holds the name of a chip no longer counts as a board that answered.
- The size of the board's flash is read in the same call as its chip, and a merged image is held against it before it is written. Its partition table has to end inside the board's flash. The size in its header counts on the chips where esptool does not set it to the board's size during the write, a classic ESP32 and an S2 among them. An image that does not fit used to be written first and reported as failed afterwards. An ESP8266 image is not checked.
- Every `flash_progress` event names the firmware and carries an id of the flash, and the answer to `POST /api/flash` carries the same two. A flash that is refused because the port is busy sends no final event, so it cannot be taken for the end of the flash that is running. `GET /api/variants` says whether the list of builds could be fetched, and why not.
- Backups of a board's flash that the app takes by itself are kept in `backups` in its own folder, for your account only. `--list-backups` with no folder looks there. It used to look in a folder named for an older name of the app, which nothing filled.
- esptool 5 is handed the names it gave its commands and options. The app wrote the older names, which esptool 5 still takes with a warning for each, so every flash log opened with several lines about deprecated names. An older esptool is handed the names it knows.
- The final `flash_progress` event carries `not_read`: why the board could not be read (`no answer`, `no port`, `no tool`, `unknown chip` or `not read`), or an empty text.
- What a flash downloads is kept in `downloads` in the app's own folder, for your account only, and the archive of rayhunter's installer in `rayhunter-downloads`. Both used to lie in the system's temp folder, as `marauder_fw` and `rayhunter_fw`, where on a computer with several accounts another account could make the folder first. Nothing in the old folders is used, moved or removed, so the first flash of each firmware downloads again.
- A download for a flash has a limit: 64 MB for a file, 256 MB for an archive that a file is taken out of, and 2 GB for all that is kept. One that is over a limit is refused, and the flash ends with a sentence that says so. A download is written to the disk as it arrives. Before, it was held in memory whole, whatever its size.
- A download for a flash is held against what its release lists for it: the size, and the SHA-256 where GitHub gives one, as it does for releases since June 2025. A file that is not the one the release lists is not kept and not flashed.
- While a file for a flash arrives, the flash log says every few seconds how much has come. Before, a large archive had one line when it started and one when it was there.
- A flash through a tool that is not esptool looks for the tool before it downloads anything. Each end before the tool is started says that nothing was written, and why. Once the tool was started, the final `flash_progress` event says that something was written, and nothing is called verified, because no tool's own word for it is read. This is so for qFlipper, the Realtek ImageTool, dfu-util, cc2538-bsl, hackrf_spiflash, nrfutil and a UF2 copy. RayHunter is not installed from the firmware list, and a flash of it says so and that nothing was written.
- The final `flash_progress` event of a flash that ended well gives the engine's own last word where it has one, and "Flash complete" where it has none.
- A Flipper firmware whose release has more than one package asks which one, where the first was taken.
- The install hints of dfu-util, cc2538-bsl, hackrf_spiflash and nrfutil no longer name packages to install. Nobody had checked those names.
- A Flipper flash where qFlipper-cli is not found says so. Where the qFlipper app with a window is installed, it says where, and that its Install from file puts the package on with its resources. Where no qFlipper is found, it says that Get qFlipper on the Flipper Zero card fetches it. It used to say that the computer did not have the qFlipper app, also where it had.
- The app alone of a firmware goes where the board's own partition table puts it, as a file of your own does: into the partition the table gives for an app, with the data that says which slot to start emptied, in one write. A board with no table, a table that could not be read and an app too large for its partition are refused before anything is written. The BLE Collector, whose profile asks for the app alone, goes this way too.
- A full flash of a firmware that has no bootloader and partition table for the board's chip ends right after the board is read, before anything is downloaded, and says that the app alone can be flashed to a board that already runs it. ESP32 Marauder on an ESP32-C5 or an ESP32-C6 is such a case. It used to download the build and end with "Flash failed" and no reason.
- ESP32 Marauder: the BFFB is two boards, as upstream names them, the Marauder Dev Board Pro (BFFB), an ESP32, and the BFFB v2 (ESP32-C5-DevKitC-1), an ESP32-C5, and their builds are labelled to match. The M5 Nano C6 is a board, so its build is in the list of builds.
- A flash copies each file it writes into a folder of its own in the temp folder before the tool starts, up to 64 MB for one file, and removes the folder when it ends.
- A firmware whose profile can find no file of its release says so first, in the firmware list and when it is flashed. The nRF Sniffer for 802.15.4 and BlueStress say "The firmware is not published as a fixed version yet, so there is nothing to download." The list said "Flashing with adafruit-nrfutil is not available in the workspace yet." for the nRF Sniffer. A flash of such a profile with a tool that is not esptool ends with "Nothing was written." and the reason, before any tool is looked for and before anything is fetched.
- `scripts/audit_profile_assets.py` tells a profile that can find no file by the app's own check, which also knows a chip_map that is neither a fixed chip nor rules, and its note names the key of the profile.
- Wireless nodes: the app now says they cannot be used yet, and why. Earlier entries called them working. The app cannot put a key into a node, and the node firmware in `firmware/node` does not use the keys the app uses, so no message gets through. The node status, the Nodes page and the answer to each node action carry `usable` and `why`, and the firmware's README and protocol say the same. Nothing was removed and no action is refused. The pages of the workspace keep their old words for now.
- The activity log also leaves out what follows `--auth`, `--cookie`, `--sid`, `--apikey` or `authorization` in a command, as it does after `--password`.
- The log no longer lists every request to the web workspace with its address, path and query. The app writes one line per request: the method, the route as written in the source, the status, and "here" or "from the network". "Here" is what the access gate takes for made at this computer, so behind a trusted proxy every request is "from the network". A method other than GET, HEAD, POST, PUT, PATCH, DELETE or OPTIONS is written as `OTHER`. A request that matched no route says `(no route)`. A failed request is written at INFO, one that ended well only with `--log-level DEBUG`.
- The capture list keeps 5,000 captures. A new capture past that is not kept, and the first one while the list is full says so in the log and in a `capture.refused` event. A capture of a network the list holds is still merged into its record. The list's file and its folder are kept to your account, as backups are, since the file holds every recovered key.
- A delete of a capture that could not be saved says so: the answer carries `saved` and `problem` of the list, and the activity log adds that the capture is back when the app starts again. A full capture list counts each capture it did not keep once, however often a board reports it, and the file a board saved for such a capture is given to no other capture.
- The BLE history says when it is full. Its status in `/api/ble-history` gives `full`, `kept` and `limit`, and while it is full a reason: "The BLE history is full: it keeps 4,096 reports this run. Later reports are not kept." Its counters have `full_rejected`, the reports it refused.
- The target list says how many targets went from it because it was full. It holds the 5,000 targets seen most recently, and a new one takes the place of the one seen longest ago. `GET /api/targets/state` gives the count of those that went since the list was last cleared, with a sentence that says it, and the first to go after a clear is said once in the log. A target you remove is not counted.
- The BLE report list says how many older reports went from it for newer ones. It shows the 200 newest reports. Beside the reports `/api/ble-observations` says how many the list keeps, its limit, how many went since it was last cleared and whether it is full, with a sentence that says it once some went.
- A full activity log deletes nothing. When it has reached about 16 MB in four files it stops writing, counts each record it leaves out with the times of the first and the last, and writes that count as one record once its oldest file is deleted or it is cleared. Nothing the app does is refused because the log is full: a sign-in goes ahead and is counted. The Activity Log card says so. Before, the oldest of the four files was deleted to make room. A log kept in memory, where the app could not make its file, keeps its first 5000 records and counts the rest in the same way.
- The mesh status no longer gives a link SNR for the node itself, which a node never measures for its own row. Its freshness is the time since the app last heard from the node, by the app's clock. The node's own last-heard, which is 0 without network time, is not read.
- The config request of a Meshtastic node refuses the two special nonces, 69420 and 69421, which ask the node for part of its state. 69420 used to be sent as 69421.
- The firmware list says the true reason for six firmwares whose files it finds: Sniffle, Z-Stack, CatSniffer, PortaPack Mayhem, WHAD ButteRFly and RNode on the nRF52840 say that no board has shown them flashed with their tool, so the workspace does not offer it, and that the app can get the file and the command ready. They said flashing with their tool "is not available in the workspace yet".
- The custom and ESP-AT rows of the firmware list say they are flashed as a file of your own, not from the list. They said the workspace cannot take a local file.
- RayHunter's description says it installs onto the Orbic over the network, with the project's own installer, as the Orbic card does. It said it installs over ADB and needs platform-tools.
- A flash of RayHunter from the firmware list starts nothing and says "Nothing was written. RayHunter is installed over the network from the Orbic card on the Dashboard, not from the firmware list." It used to look for adb, download the latest release and run the older installer, and its end did not say whether anything was written. Another firmware that names the adb backend says "Nothing was written." and the reason the firmware list gives its row: "Not flashed from this list. Use the Orbic / rayhunter card on the Dashboard."
- The older flash page lists only the firmware the workspace can flash on this computer. It listed all 52.
- A picker takes the list of builds GitHub gave in the last ten minutes and sends nothing. A flash asks GitHub first. Each answer is kept on disk, so a new start of the app does not ask again within those ten minutes. Without a token GitHub allows 60 requests an hour, which the pickers alone could use up.
- When GitHub cannot be asked, because its limit is used up, the network does not answer or its server cannot answer, a flash through esptool writes the copy of the build that was asked for kept on this computer, by the same steps as with the network, and says which release it was and when it was kept. Before, the only offline copy was the vault's, which only the Qt window could set, and the workspace ended in "Flash failed".
- The firmware vault is folded into the kept downloads. Its folder and what is in it are left as they are, and the folder is no longer made at start. The Settings field is still read, checked and saved. `--check-firmware-updates` checks each firmware a download is kept of.
- The workspace's rule that a name from a board, the air, a file or the network is shown as text, never as markup, is now held by a test, and so is the rule that an address the page links to, loads or opens a window on comes from the app or through a checker. The test reads every script of the page and what each helper that builds markup returns; the few places the page builds from its own values are listed beside it, each with its reason. The page's escaping also turns `'` into `&#39;`, and its policy lets a form post only to the app (`form-action 'self'`).
- The Qt desktop window hands only `http` and `https` links to the system. A link of any other scheme, with or without a host, such as a `file:` or `smb:` link to a share or a `mailto:` link, is refused: the window stays where it is, nothing is opened, and the log says "A link to smb was not opened." without the address. A link that asks for a new window is decided the same way before anything is loaded. The app's own pages, and the `blob:` link the incident report is saved through, stay in the window.
- An access point of GhostESP's older one-line form, `SSID: ... | BSSID: ... | CH: ... | RSSI: ...`, carries no list number, so no deauth by number is offered for it, as for any row the board did not number. The app used to count one itself, and the board knows no such number, so `select -a` could pick another network. The form counts only as a whole line. GhostESP 2.2.2 does not print it.
- RayHunter's install from the Orbic card keeps the installer's archive in the app's store of downloads, under the release's own name and with a record of where it came from and of which release, so `GET /api/downloads` lists it, it counts in the 2 GB all kept downloads may take, and `DELETE /api/downloads/<name>` deletes it. The archive is written as it arrives and held to the release's digest and to the checksum on its way in. It was read whole into memory and written into a folder of its own, `rayhunter-downloads`, which is left as it is.
- LxveOS: the app is never sure of a connected board whose last word is that it is not armed, waits for its code or cannot transmit, and the words before an attack never say that such a board refuses the command. The board prints what devices nearby send on the same line on which it answers the app, so a device near it can write that word. `/api/safety-state` answers `sure: false` and names the board in `not_known` as `air_can_write`, with what it last said and how to be sure, and the SAFE lamps read NOT SURE. A word that it is armed is believed as before.
- LxveOS: the words for an attack the app saw start and not stop say which line stops it, `evilportal stop` or `badble stop`, typed in the board's terminal.
- The activity log says that a disarm was sent and what the board then said. It no longer says that the board was disarmed.
- A board's word that would make the app less careful is taken by one rule for every firmware, from a table each firmware's parser hands: only as the answer to a question the app sent, on a line that was quiet before the question, with nothing known to run that prints what devices nearby send. LxveOS is the first firmware with a table. Bytes a board sends with no line end now count as printing, so an LxveOS answer that came while the board printed so is not taken, and the lamp says why. A question asked again before the board answered the first takes no answer at all, since the app cannot tell which of the two a line answers.
- `/api/gps` names the board that gave the position it answers (`port`) and says whether the app can be sure of it (`sure`). A board that prints the names of the networks it hears can be made to print a GPS sentence as a name, so an answer is marked `"sure": true` only when the app knows that the board on its port runs nothing that prints what other devices send, which today only an LxveOS board's own lines can tell. Every other answer is marked `"sure": false` and carries `why`: which port the position came from, what that board runs or that the app does not know, and that a device nearby could have sent it as a name. Each port keeps its own last position, and the newest one that is sure is answered, else the newest one. The pages do not read the mark yet, so the map still follows the position.
- LxveNode: the line to type to stop something seen running behind a node, and whether that thing prints what other devices send, come from the table of the firmware chosen for the far board. A node with none chosen is read by every firmware's table, as before.
- LxveNode: the lamp is never sure of a connected node whose far board can be armed, or said it is, or was seen to start something. The app takes no word of that board that would make it less careful: a relay's lines carry no seal, and anyone near either board can write "safe" or "stopped". So the lamp says what that board said, that what calls for care stays until the node's port is disconnected, that the app does not take such a board's word that it is safe or stopped, and to check the board itself. It never tells a person to ask that board or that typing a line changes what the app shows, and what ran behind a node when its connection ended is told the same way. With nothing named, it says "COM9 is an LxveNode. The app does not know what the board behind it runs, so it cannot say whether that board is armed. Name that board's firmware if it is one the app knows. If it is not, or no board is behind the node, the app cannot say, and this stays."
- STOP ALL says of an LxveNode that the node has nothing of its own to stop and that the stop was NOT sent to the board behind it, and, when a firmware is named for that board, the lines that stop it, to type in the node's terminal, and that the app does not take that board's word that it stopped, so what the app shows of it stays. It used to say "unsupported by this firmware". Nothing is sent to the node, as before.
- A Recon survey or sweep that ended because a stopscan was sent to the board from outside it, from the Console, STOP ALL or a macro, now says that a stopscan was sent from outside and that the survey ended and sent no stop of its own, and tells you to send stopscan from the Console if the board is still scanning. It said the board had stopped. The board's stop line is one a Bluetooth name with line ends can write, so the app knows only that a stopscan went to the board and that line was read. The survey still ends at once, and what is sent to the board is as before.
- A macro whose step checks were met ends with "Playback complete. A step's check was met by a line read from the board's port" and says that the app cannot be sure the board itself answered, because a board that prints the names of devices nearby can print a name that reads like the line a check waits for. The next step still goes on a met check, and a check that is not met still stops the run. A macro with no check ends as before.
- During STOP ALL, a Flipper Zero's result shows the first line its port printed that matches a command end or a prompt taking a press, if one arrives while the app listens. The result says the app cannot tell whether the Flipper stopped, because a device in a Sub-GHz chat can send the same line. With no such line within two seconds, it says none was seen. A position from a Flipper port is marked sure only after that connection answered the app's Flipper probe and nothing the app sent there is known to print externally chosen text.
- The Windows installer check verifies the setup file's receipt and identity before installing. A missing or changed setup file, a wrong identity, or a window it could not verify fails the check and blocks release upload.
- A beta or alpha build now offers later published prereleases of its own numeric version and later final releases. A final build is offered only final releases.
- Choosing `both` with a password and a key, and no confirmed recovery code, first says that losing either the password or the key then loses everything in the encrypted vault for good, and offers to make a recovery code. Removing the recovery code of a vault that needs both says the same first, and goes on only when you answer yes.
- A change of policy brings the encrypted vault in line with it: under `password` or `key` only that factor opens the vault, under `either` each one does, and under `both` only the two together. It asks for the current password when the vault needs it for the change.
- Under `both`, a new password needs the key in its drive, and a new key needs the current password. If the password is forgotten and the key is lost, unlock with the recovery code: `--set-admin-password` then offers to make the new password the one thing the app asks for.
- Settings, Access Gate and `--gate-status` say whether the encrypted vault needs the password and the key together yet, and where the policy is chosen they say that the two together open it and a recovery code is the one other way in.
- A recovery code counts as the way out of a vault that needs both only once it has opened this vault: when it is confirmed or used with the vault open. A code whose keyslot was changed since is not, and the app asks.
- Under the policy `password` or `key`, the other factor's way into the encrypted vault is no longer taken away at an unlock or by a change of policy without a word. It stays, and the status says so, until a change of policy or an unlock asks you and you answer: make a recovery code first, or go on without one with your yes.
- The unlock prompt says when the encrypted vault still opens with one factor alone, and once you are in it asks what to do: make or prove a recovery code, or leave it for now, and under `password` or `key` also go on with your yes.
- Settings, Access Gate offers, after an unlock by the recovery code, a new password that alone opens the app, as `--set-admin-password` does.
- Removing a recovery code now needs the encrypted vault open and readable. If it is shut, the app says to open it and try again. You can explicitly remove the code from the gate alone; it then warns that the code may still open the vault's file until the vault is next opened and settled.
- At unlock, the encrypted vault is called open only after its protected data can be read. If it cannot, the app says it has no repair copy and points to a matching backup of the vault header and data kept by the owner. Recovery-code removal gives the same advice and still offers the separate gate-only choice.

- The interactive `--flash-os` and `--flash-tails` erase questions name the drive model, capacity, volume labels, and kind, and warn about indistinguishable blank or copied media. The selected drive is checked again at the write boundary even with `--yes`, which skips only the question. On Linux and macOS, these bound writes require the app to run with administrator rights and refuse before the question otherwise. The existing OS drive list also marks fixed and unknown disks.
- Closing a desktop webview or Qt window while board work or an OS image is active keeps the window open and names the work in one page notice. You can keep the app open or ask it to close after the work is safe to leave. A bounded wait error leaves the window open and names what is still running. An OS image still being checked stops before writing.
- The desktop close notice also lets you end work and close now after a second, explicit yes that names what may be left incomplete. A close wait that runs out can be started again. A termination signal ends the Qt event loop and runs the bounded teardown even while a person's close would be held.

- Removing a recovery code now needs the encrypted vault open and readable. If it is shut, the app says to open it and try again. You can explicitly remove the code from the gate alone; it then warns that the code may still open the vault's file until the vault is next opened and settled.
- At unlock, the encrypted vault is called open only after its protected data can be read. If it cannot, the app says it has no repair copy and points to a matching backup of the vault header and data kept by the owner. Recovery-code removal gives the same advice and still offers the separate gate-only choice.
- The Settings reset question now names saved upload tokens, the RuView address and token, Nmap path, custom vault location, choices and extra settings it can remove. It says pointed-to files and remote recordings remain, and a token or key without another copy may not be recoverable.
- After a Settings reset, the page names the fields actually changed or removed, up to 64 names of 80 characters each, and counts any more. It shows no saved values and says when no fields changed. If the settings file was not written, it says the reset holds only until the app closes and the saved file was not changed.
- Choosing `both` with a password and a key no longer goes on without a recovery code. The encrypted vault is made to need the two together only once a recovery code has been made, typed back and seen to open it, and until then each still opens it alone. Settings, `--gate-policy both` and the unlock no longer offer a yes to going on without one: they say why, and where to make a code, confirm it and choose `both` again. A vault that already needs both is kept as it is.
- Identify reports when an answer names another firmware than the one a person chose, without replacing the choice. Firmware changes, including Identify's own answer, set the port's DTR and line end before STOP ALL can select a line for that firmware. STOP ALL selects the current firmware when it sends and checks for a change before each later line; a change cuts the rest and is reported as an incomplete stop. A chosen name keeps earlier proof only when it is the name already proved on this connection; otherwise only its own Identify answer proves it, and a host write does not prove the board stopped. Every connected board skipped by STOP ALL is told nothing was sent to it and it may still be transmitting; a board removed before selection gets a nothing-sent result.
- Identify no longer names a board whose answer has lines of two firmwares that take commands. A nearby network's name can write such a line. A board seen for the first time stays unnamed, and STOP ALL sends it nothing and says so. A board known to run a firmware keeps it and is not called proven by such an answer, even with that firmware's own line in it, so automatic sends to it wait for proof. A name can still name, rename or prove a board whose own answer has no line of any firmware that takes commands, by writing one firmware's whole line.
- Identify reports when an answer names another firmware than the one a person chose, without replacing the choice. Firmware changes, including Identify's own answer, set the port's DTR and line end before STOP ALL can select a line for that firmware. STOP ALL selects the current firmware when it sends and checks for a change before each later line; a change cuts the rest and is reported as an incomplete stop. A chosen name keeps earlier proof only when it is the name already proved on this connection; otherwise only its own Identify answer proves it, and a host write does not prove the board stopped. Every connected board skipped by STOP ALL is told nothing was sent to it and it may still be transmitting; a board removed before selection gets a nothing-sent result.
- During STOP ALL, a Flipper Zero's result shows the first line its port printed that matches a command end or a prompt taking a press, if one arrives while the app listens. The result says the app cannot tell whether the Flipper stopped, because a device in a Sub-GHz chat can send the same line. With no such line within two seconds, it says none was seen. A position from a Flipper port is marked sure only after that connection answered the app's Flipper probe and nothing the app sent there is known to print externally chosen text.
- The Windows installer check verifies the setup file's receipt and identity before installing. A missing or changed setup file, a wrong identity, or a window it could not verify fails the check and blocks release upload.
- A firmware whose profile can find no file of its release says so first, in the firmware list and when it is flashed. The nRF Sniffer for 802.15.4 and BlueStress say "The firmware is not published as a fixed version yet, so there is nothing to download." The list said "Flashing with adafruit-nrfutil is not available in the workspace yet." for the nRF Sniffer. A flash of such a profile with a tool that is not esptool ends with "Nothing was written." and the reason, before any tool is looked for and before anything is fetched.
- `scripts/audit_profile_assets.py` tells a profile that can find no file by the app's own check, which also knows a chip_map that is neither a fixed chip nor rules, and its note names the key of the profile.
- The firmware list says the true reason for six firmwares whose files it finds: Sniffle, Z-Stack, CatSniffer, PortaPack Mayhem, WHAD ButteRFly and RNode on the nRF52840 say that no board has shown them flashed with their tool, so the workspace does not offer it, and that the app can get the file and the command ready. They said flashing with their tool "is not available in the workspace yet".
- The custom and ESP-AT rows of the firmware list say they are flashed as a file of your own, not from the list. They said the workspace cannot take a local file.
- RayHunter's description says it installs onto the Orbic over the network, with the project's own installer, as the Orbic card does. It said it installs over ADB and needs platform-tools.
- The older flash page lists only the firmware the workspace can flash on this computer. It listed all 52.

### Fixed
- Generator rejection messages remove terminal escapes and control characters before clipping the detail.
- A firmware cache replacement briefly refused by Windows is retried for a bounded time after releasing the fetch lock, while the older bytes and record stay recoverable.
- A whole image whose partition table lists the bootloader and the table itself, as ESP-IDF 5.5 and later can make one, is held against the board's flash by where its partitions end. Such a table was taken for none, and the image was written without that check. The two records are passed over only where they begin before 0x9000. One that begins later counts like any other partition.
- While a board is backed up, its backup is not in the list of backups and cannot be deleted until it is whole, and a backup that fails removes only its own file. On Windows a firmware file that arrived while the list of files was being read is no longer lost. An app that is stopped while it takes a firmware file or a backup no longer leaves an empty file in the list for good. The name of such a file is held by a marker beside it, ending in `.taken`, which the app removes when it is done. After a day, a marker left by a stopped holder is removed; one whose holder still lives keeps its name.
- The list of backups no longer fails when a backup is deleted while the list is made.
- A firmware file that the app refuses, and whose sender then stops without closing the connection, is let go of after 30 seconds. Before, the server waited for the rest for as long as the sender kept the connection open.
- Deleting a firmware file or a backup says that it is in use only when a program has it open. Any other refusal says that the file was not deleted, with the system's reason. A backup whose record or name the disk refuses says so in the system's words, and no longer with a path of the computer.
- A firmware file that arrives very slowly is no longer removed by the next one while it is still arriving.
- The bootloader of an ESP32-H21, an ESP32-E22 and an ESP32-S31 has its place in the flash from esptool now. The app had another place for the three, and a board flashed that way would not have started. No firmware in the list has a build for one of them yet.
- A windowed build that could not show its unlock dialog went on to a console prompt nobody could see or type into. It now refuses the start and says why.
- Wrong web passwords no longer lock the access gate. Five failed sign-ins to the web interface, from any device on the network, used to lock the unlock at the computer for up to an hour, and a web sign-in cleared the gate's count of failures. The web sign-in now keeps its own count, which survives a restart, and the gate keeps its own.
- Marauder: stations are listed, each with the access point it belongs to. The app knew only an older line format, so with current firmware no station was recognised.
- Marauder: a probe request or a deauth frame seen during a sniff is no longer listed as an access point. The wardrive log does not record them as access points either.
- Marauder: access point names are read exactly. The two bytes the firmware prints after a name are removed even when they contain A to F, and a name that ends in two numbers keeps them.
- Marauder: a target's number in the board's list is used only while it can be right. It is dropped when the board starts its list again, during and after a Recon mission, after `clearlist -a` or a reboot, and on a new connection. Number-based actions come back with the next scan started from the app.
- Marauder: `list -s` is labelled as saved network names, which is what it prints. `list -c` is the station list.
- Marauder: Bluetooth scan rows from a build with no screen are read as rows. Those builds print each row with no line end, so the rows arrived as one long line when the scan stopped and were taken for a single device.
- Marauder: a scan started from the app gets its target numbers on a board that answers fast. The app told its reader about a command only after the write had returned, and a board on a fast USB link echoes before that. The scan then had no numbers and number-based actions were not offered.
- Captured handshakes, PMKIDs and recovered keys are kept between runs. The capture library is saved as `captures.json` in the captures folder and loaded at start. Before this it lived only in memory and was empty after every restart.
- Nothing is sent to a board waiting at its Dead Man's Switch prompt except the unlock. Before this every send path could type into it.
- The Dead Man's Switch unlock is sent as `unlock <password>`. The app used to send the bare password, and the gate firmware reads a bare password that begins with `sm_` or `wipe` as a command that asks to erase the board. Entered twice, such a password erased it.
- A board that asks for its password to confirm an erase is sent nothing, the unlock included. The password would erase it. The unlock panel says so and tells you to restart the board, which brings its unlock prompt back.
- A macro with a placeholder that has no value is refused. It used to send the placeholder text to the board.
- A command keeps its danger label after its placeholders are filled in, and a macro is judged for the firmware of the board it runs on.
- GhostESP client deauth selects the access point by its own index.
- A macro stays with the board it was started on. If that board is disconnected or swapped for another on the same port, the macro ends there and sends nothing to the new one.
- Browser mode opens the browser already signed in on this computer. A fresh install no longer ends at a password prompt.
- A second launch shows "Cyber Controller is already running" in a message box.
- A start-up failure (an error before the window, a denied access gate, a port that cannot be bound) shows a message with the path of the log file.
- With an access gate, browser mode shows the unlock dialog. A launch waiting at the prompt no longer blocks later launches.
- When the system webview cannot open, the app tries the Qt window, where Qt is installed, and then the browser. A missing WebView2 runtime counts as a failure. On a Windows computer without that runtime the app used to open the workspace in the browser and say nothing. It now says what is missing, that the workspace opens in the browser instead, and where Microsoft's runtime is to be had. Nothing is downloaded.
- The desktop window's web password is no longer placed in the environment of child processes.
- Downloads work in the desktop window, and the window fits small screens.
- SIGTERM, and Ctrl+Break on Windows, shut the app down cleanly in browser mode and in the system-webview window.
- SIGTERM and Ctrl+Break also close the Qt window cleanly.
- Ctrl+C and SIGTERM work in browser mode after a desktop window failed to open. The failed window's handler used to swallow them.
- A Qt window that fails to start leads to the browser interface. It used to end the launch.
- Once the app has begun closing, no crack, macro or tool install can start. A request already in progress could start one that then ran for as long as the close waited.
- A crack tool that cannot be terminated no longer keeps the macro and the tool installs from being told to stop.
- Closing the app while an update check waits on a network that does not answer no longer takes five seconds and fails.
- The live connection works when the app is opened over IPv6 loopback (`http://[::1]:<port>`).
- `--port 0` works. Live updates connect on the port the system chose.
- A web server that cannot bind its port says so, with the address and the port.
- A saved firmware folder that no longer exists does not stop the app from starting.
- The older pages keep their live connection.
- Closing the app while a crack, a macro or a tool install is running no longer leaves an invisible process behind. That work is stopped and the app exits.
- Stopping a crack now also stops a tool that starts just after the stop, such as hashcat after the capture converter.
- Two captures saved at the same moment can no longer leave the older library on disk, and one damaged row in the saved library no longer stops the app from starting.
- A flash whose image needs more flash memory than the board has is now reported as failed, with the reason, instead of as a success with a warning.
- A beta or release-candidate build is now offered its final release instead of being told it is up to date.
- "Auto-check for updates" now controls the update checker. With it on, the app checks once at start and once a day.
- Settings no longer locks when a stored baud rate is not one of the listed values. The value is shown as a custom option.
- A firmware vault folder that cannot be created is rejected on save, with the reason, instead of stopping the next start.
- Opening the workspace no longer contacts 192.168.1.1 or starts PowerShell. The Orbic status, crack-tool detection and removable-drive scan run when their card or tab is opened.
- The web app manifest no longer names icon files that do not exist.
- `docs/RECOMMENDED-SPECS.md` describes the two interface modes that exist, the desktop window and the web interface.
- The diagnostics log buffer keeps collecting after logging is reconfigured. Before, it could go silently empty.
- A capture file with Prism headers is read. Before, such a file gave no handshakes. A damaged record is skipped and the rest of the file is still read.
- A crack result in hashcat's older output layout is read. Before, it was dropped and the network read back as not found.
- A password that hashcat wrote hex-encoded is shown decoded, with its spaces and separators kept.
- A recovered key that is not valid text is kept. It is stored and shown as bytes in hex, apart from the password, in the capture library, the API and the Password column.
- A gate command run in a terminal while the app is open can no longer lose a change to the vault or make a second container key. Every writer of the vault and the secure container takes one lock shared between processes.
- A gate configuration file that is not valid UTF-8 is reported as corrupt and the gate stays closed. Before, reading it raised an error in the unlock, the status commands and the web interface.
- The duress wipe and macro deletion overwrite only the app's own plain files. A link, a junction, or a file with a second hard link is left untouched, and the wipe does not report success for content it could not destroy.
- The Windows permission helper starts `icacls` from the system folder instead of by bare name.
- A data folder that holds only `vault.enc` is recognised as an existing installation.
- Packaged Windows app: a flash that failed in esptool, such as a board that did not answer, ended in a dialog titled "Unhandled exception in script" and the flash never came back. It now ends with esptool's own error line in the flash log.
- Installed Windows app: every start wrote a warning and a traceback about a splash screen into the log. Only the single-file download has a splash.
- Windows installer: an upgrade removes the old version's program files first. A file that a new version no longer has used to stay in the program folder.
- Windows installer: installing or uninstalling while Cyber Controller is running stops and asks for it to be closed.
- Access gate: making a new physical key for a gate that has only a key no longer destroys the encrypted vault. The new key used to be written over the old one before the vault had been re-keyed, and the node keys, the container key and every encrypted macro were lost. A key is now replaced in steps that leave the old key or the new one working at every moment, a crash or a pulled stick included.
- Access gate: changing the admin password is safe against a crash in the same way. A crash at the wrong moment used to leave a gate that took the old password and a vault that took the new one.
- Access gate: a key cannot be made in a folder the app never looks in. It used to be accepted, could then never be presented, and the default policy asked for it at the next start.
- Access gate: a key file that belongs to another installation is never written over.
- Access gate: a key the gate accepts and the vault does not know, which older versions could leave behind, gets its place in the vault at the next unlock.
- `--create-physical-key` and `--set-admin-password` say when a change was refused, say that nothing was changed, and exit with a code that is not zero.
- Access gate: a settings file with the wrong kind of value in it, such as a number where a salt belongs or a counter of a billion, is treated as damaged and keeps the gate closed. It used to make every unlock fail or raise an error, with no way to clear it, because clearing asks for the gate first.
- Access gate: a key file or a vault header that is not what the app writes is refused. It used to be used as far as it parsed.
- Access gate: after the computer's clock was set back, a lockout lasts one cooldown. It used to last until the clock caught up, which could be years.
- `python -m build` in a checkout started `build.py`, the PyInstaller script, in place of the packaging tool of the same name. It now says what the script is and how the package is built, and builds nothing.
- The firmware card read "Flashed + verified" after every flash that ended well. It says "Flashed and verified" when esptool verified everything it wrote, and "Flashed" otherwise. A flash that was refused before anything was written reads "Nothing was written", not "Flash failed". A tool that answers only yes or no, such as qFlipper, gives no such word, and a flash it could not do reads "Flash failed".
- A copy of a firmware kept for offline use is held against the board's flash size before it is written, like a download.
- A profile that asks for a full erase gets it as part of the write, in one connection, after the build is chosen and downloaded and after esptool has made its own checks. A flash that cannot download its file, or that the app or esptool refuses, no longer leaves the board erased.
- The flash log ends with its last line once, in green or red by how the flash ended. It used to print that line twice. The older page at `/flash` no longer tells you to leave the build on "Default".
- A firmware file with nothing in it is refused before anything is written. esptool skips such a file and ends well, so a flash of an empty download read as complete, and a full flash with an empty app wrote the boot files and left a board with no app on it.
- A letter in a file's path no longer stops a flash. esptool 5 prints the path of each file it writes, and a path with a letter outside the system's code page, which a user's own folder can carry, ended the flash as its first file began.
- Started from a terminal on Linux or macOS, esptool 5 wrote its output for a terminal. The flash log carried cursor codes, and the progress of a write came as one line when the write was over. esptool is now told to print plain lines, and codes that come all the same are left out.
- Every chip family esptool names is read by its own name. An ESP32-C61 used to be read as an ESP32-C6 and an ESP32-P4 as a classic ESP32, and such a board was offered another chip's builds.
- With esptool 4.7 or 4.8, a flash, an erase or a backup of an ESP32-S2 or S3 over the chip's own USB read as failed after it was done. That is how a Flipper WiFi dev board is flashed. Those versions cannot restart such a board and end with an error. It now counts as done, and the log says to press the board's reset button.
- A board that could not be read says why. A port that could not be opened, an esptool that could not be started and a chip esptool does not know all read "The board did not answer", with the advice to hold BOOT. Each has its own words now, with what esptool or the system said about it, and holding BOOT is said only for a board that did not answer.
- A backup and an erase no longer take a board that did not say what it is for an ESP32. They start nothing and say why. A backup reads the size of the flash in the same call as the chip, and a flash larger than 32 MB is read in full. It used to be cut to 4 MB.
- A flash writes the build of the newest release. For a firmware whose files have the same name in every release, as the archives of RNode and GhostESP do, the app wrote the archive an earlier flash had left, flashed and verified, after a newer release was published. A kept download is now used again only when the record beside it says that it is the file the release lists today, and the file still is what was recorded.
- A flash whose download the app refused ends with the reason. Before, it ended as "Flash failed" with the reason in one line of the log.
- A file of a release whose name Windows takes for a device, such as `COM3.bin`, is not downloaded, and neither is one with a colon in its name.
- A GitHub token in `GITHUB_TOKEN` or `GH_TOKEN` is sent to GitHub's API and no longer to an address the API redirects to.
- A build whose profile pins its SHA-256 is held against the pin as soon as it arrives. A download with other bytes is refused and leaves nothing, and the file kept before stays with its record. Before, it took the good file's place and was refused only when the flash was about to write.
- A disk that fills up while a download is written ends the flash with the system's reason. Before, the error of closing the half file could take the place of that refusal, and the flash then wrote a kept copy for a flash without the network.
- What an interrupted download left is removed before the room for downloads is counted. Before, such leftovers could refuse every later download with the advice to delete kept downloads, and were never removed.
- The 2 GB for all kept downloads count every folder in `downloads`, and downloads that run at the same time are held to it again as each one is put in place. A download of no bytes is taken also when the folder is full.
- A file of a release whose name ends in a dot or a blank is not downloaded: Windows reads such a name as another file's. Neither is one whose name has the shape the app gives a file that is still arriving, which the clean-up would have removed.
- A kept download whose record could not be written loses nothing. The file kept before stays with its own record. Before, both were removed.
- A file that cannot be replaced is said to be "in use" only when Windows says another program has it open. Every other refusal is said with the system's own reason. Before, every refusal read "in use by another flash".
- A percent sign in the name of a file that is downloaded no longer moves the bar of a flash.
- A flash through a tool that is not esptool is handed the file its build names. A Meshtastic build for an nRF52840, RP2040 or RP2350 board names its UF2 file inside the zip of all such boards, and the whole zip went to the board's drive and read as "Flash complete". No page of the workspace starts such a flash.
- dfu-util, cc2538-bsl, hackrf_spiflash, nrfutil, qFlipper and a UF2 copy are handed only a file of the kind they take, known by its bytes. A file of another kind is refused before the tool is started, for example "Nothing was written. cc2538-bsl takes an Intel HEX file, and "coordinator.zip" is an archive." cc2538-bsl takes any other file for a raw binary and writes it after it has erased the chip.
- A build that was named for one of those tools has to be in the release. A default build was flashed in its place, and also where there were several builds and none was named.
- A UF2 file is copied only to a drive that holds INFO_UF2.TXT, also where the profile names the drive. With two boards in bootloader mode nothing is written, and each drive is named with the Model and the Board-ID its file gives. The file used to go to the drive with the lowest letter. A copy that ended well says "Copied to <drive>. The app cannot see whether the board took the file."
- A tool that is not esptool, found on the computer and then not started, no longer reads as a flash that wrote something and failed. It says "Nothing was written. The program <path> could not be started." dfu-util is started by the program that was found, so one found as `dfu-util.cmd` is not lost at the start.
- cc2538-bsl is handed an Intel HEX file only under a name that ends in .hex, .ihx or .ihex. Without python-magic the tool goes by the name, and wrote an Intel HEX file under any other name to the chip as a raw binary after it had erased it. Such a file is refused before the tool is started.
- A UF2 copy writes the bytes of the file and nothing else. It also set the file's times and flags after the bytes, a step that can fail once a board took the whole file and restarted, and the flash then read as a copy that did not end.
- A qFlipper flash that went well no longer reads "Flash failed" when its scratch folder could not be removed, as when a scanner still holds the file. The folder is left and logged. The folder nrfutil makes a package in is removed also when the package could not be made.
- A firmware file that cannot be read, because another program holds it or this account may not read it, is refused before any tool that is not esptool is started. hackrf_spiflash was handed it.
- A file compressed with bzip2 or xz is known for an archive. hackrf_spiflash, which takes a file with no known mark as a raw binary, would have written one to the HackRF as it was. A Flipper package compressed that way is known for one.
- One board in bootloader mode found under two names, as where a mount folder is a link to another, is one board. The flash was refused as one with more than one board.
- An app alone is never written with the whole flash erased first. That left a board with no bootloader and no partition table. The two together are refused.
- A downloaded build whose own header names another chip than the board's is refused before esptool starts, in words that name both chips. A whole image for another chip used to be written.
- ESP32 Marauder: the builds for the POOM, the Seeed XIAO ESP32-C5 and the Waveshare ESP32-C5-Touch-LCD-3.5 are offered for an ESP32-C5, and no longer for a classic ESP32. They and the build for the M5Stack Core2 for AWS have labels. "Marauder v8" is an ESP32-C5 in the list of boards.
- The BFFB guide, the README and the hardware matrix no longer say that Marauder is flashed in full to an ESP32-C5, or that its download is checked by SHA-256.
- A flash writes a copy of its own of each file it downloaded, taken while no other download can replace the kept file: the build, each boot file and a file taken out of an archive, through esptool and through the tools that are not esptool. Every check is made on that copy. Before, a second flash that fetched a newer release of the same build at the same moment could put its file under the same name, and the first board was written with it while its flash named its own release.
- A file that cannot be copied for a flash, because it is gone, cannot be read or does not fit on the disk, ends the flash with "Nothing was written." and the system's reason. Before, a flash through esptool ended with "Flash failed" and no reason, or wrote a kept copy for a flash without the network, and a file of your own was named with its path.
- A refused download through a tool that is not esptool, or of the Realtek bundle, is said once, in its own words. They used to follow "could not be downloaded:", so that "Nothing was written." stood twice.
- The app alone of a build no longer reads "Flash failed" when its folder could not be removed, as when a scanner still holds a file in it. The folder is left and logged. A folder a flash had to leave is removed by a flash that begins more than a day later, so that a copy of a firmware of your own does not stay after you deleted the file.
- A flash that cannot make its folder in the temp folder, on a full disk or where your account may not write, ends before anything is done with "Nothing was written." and the system's reason. It used to end with no words and as not known whether anything was written, with the folder's path, your user name in it, on the progress line. A file of your own said "Flash failed" with that path.
- A part of a build's archive that the board can start without, such as RNode's console image, is passed over only when it is not in the archive. A refused download of it ends the flash in its own words, and any other failure ends the flash too. Before, the flash went on, wrote the board without the part and said that the part was not in the zip. A boot file of a firmware's tree is taken from the next branch only when a branch does not have it, and no longer after a refused download or a network that did not answer.
- A tool that prints nothing for 5 minutes, when it is esptool, or for 10 minutes, when it is any other tool the app runs, is ended, and its port is free again. A tool that hung held its port until the app was restarted, and its flash, backup, restore or erase never ended. esptool gives up on a step after 4 minutes at most and says so, and a tool that is printing, however slowly, is never ended.
- Work whose tool the app ended says so, and what the board was left with: nothing written, no backup made or nothing erased; that the write had begun, so the board may not start until it is flashed again, and can be; or that the erase was already with the board and may run to its end. Whenever esptool was ended it says to press the board's reset button. Such a write used to read as written, and a reading of a board cut after its chip as a board with no flash size, of which a backup then read 4 MB.
- When the app ends a tool, it asks the system to end the processes the tool started, on Windows too. A child that keeps the output open reaches a short drain limit, at which the app asks the system to end it and does not report success. If the app cannot see the tree end, it says the port may still be held.
- A tool that could not be started, for any reason, has written nothing, and the answer says so and names the program, for esptool too. Only a program that was not there was taken for one: a file that is no program raised an error, and a write, a restore or an erase whose esptool could not be started said it had begun.
- A Rayhunter install, and an operation of qFlipper control on the Flipper Zero card, that print nothing for 10 minutes end with their answer. The page used to wait for good. The installer's command is echoed with one prompt.
- The lines of a tool name each file and folder of its command by its name, not by its path. The command the log shows held the folders of the computer, and esptool 5 prints the path of each file it reads and writes. esptool 4.7's word that an erase begins arrives as it begins, not when the erase is over.
- A Rayhunter install that the app ended because the installer printed nothing for too long no longer says "not installed". It says that the app ended the install, and that what the installer had already changed on the device is not known.
- When Windows did not answer the app's question whether a tool's processes had ended, the app took them for ended, and one of them could go on holding the port. They are now ended, and the log says that the app could not see the tool end and, for a tool run on the port, that it may still hold the port.
- Sniffle, Z-Stack, PortaPack Mayhem, WHAD ButteRFly and RNode on the nRF52840 find their files in their releases. Each profile was written for a resolver the app does not have, and a flash of one ended on a resolver's error or with no build. Sniffle has the eight builds of its table, Z-Stack the six coordinator zips, each with its chip, Mayhem a build for the HackRF One, the PortaRF and the HackRF Pro out of its one archive, ButteRFly the package of the Nordic dongle, and RNode the packages of its three boards. Their tools are still not offered in the workspace.
- A Z-Stack zip is flashed as the one .hex it holds. One that holds no .hex, or more than one, is refused before cc2538-bsl starts, for example "Nothing was written. CC2652R7_coordinator_20250321.zip holds no file that ends in .hex."
- Z-Stack's first board is the SONOFF Zigbee 3.0 USB Dongle Plus (ZBDongle-P, CC2652P), as cc2538-bsl's README calls the CC2652P dongle, also in the README. It was called the ZBDongle-E.
- A download for a tool that is not esptool that the app refused ends with the refusal's own words. They came after "could not be downloaded", with "Nothing was written." twice.
- A build named by part of its name is taken only where that part fits one build. A name is the whole name of a build, the chip of builds, or whole pieces of a build's name, where a piece ends at `_`, `-`, `.` or the name's end. "CC2652R" took Z-Stack's CC2652R7 zip, which cc2538-bsl would have written after its erase, and a part that fitted several builds took the first GitHub listed. Such a name is now refused with the builds it fits, "Nothing was written. cyd_2432S028 fits more than one build of this firmware. Choose one.", and a build's label no longer names it.
- WHAD ButteRFly's one build, the Nordic dongle's package, is no longer flashed where no build is named. The profile also names the Makerdiary MDK dongle, an nRF52840 that takes another file with another tool. The flash now says "Nothing was written. This firmware's one build here is for Nordic nRF52840 Dongle (PCA10059). Name it to flash it." and offers that build.
- A file of your own that is the image an ESP8266's ROM loads, at a place of 0, is no longer asked about as written as it is, and the activity log no longer says so. esptool sets the size in its header there, so it is written as a file with no place is, and nothing is asked at a place of 0 for it.
- LxveOS: a board that answers Disarm is read as having said it is not armed also when its event lines are off, as they are after every start. It stayed ARMED in the app.
- LxveOS: after a wrong or late arm code the board is read as in the state it names, not armed. It stayed waiting for a code in the app.
- LxveOS: the arm state is read only from the board's own arm lines. A network named "disarmed" in a scan made an armed board show as SAFE, one named "ARMED" made a safe board show as armed, and a password typed into a portal could set any word as the state.
- ESP32 Marauder: an access point is no longer offered Karma Clone. It sent the network's number to `karma -p`, which Marauder reads as a place in its list of probe requests, so the portal went up under a name nobody chose, or nothing happened. `karma -p` stays in Marauder's commands and the terminal.
- ESP32 Marauder: Probe Flood marks the chosen network with `select -a` before it floods. It used to flood whatever had been marked before, or nothing. Like Deauth AP, it is offered only by the board that found the network.
- ESP32 Marauder: Beacon Clone sends the network's name in quotes, so a name with a space is added whole and not cut at the space. A name with a quote in it cannot be quoted for Marauder, and Beacon Clone is not offered for it. Its words say that it adds the name to the board's list and then spams every name in that list, including the ones added before.
- ESP32 Marauder: Deauth AP, Probe Flood and the client's deauth say that Marauder's `select` switches a network's mark, so a network marked before is unmarked and the attack goes to every network still marked. Evil Portal says that it leaves its network marked.
- ESP32 Marauder: Deauth Client is now Deauth Client's AP, and says that it disconnects every client of the client's access point. Marauder deauths by access point, not by client.
- Flipper Zero RFID Emulate and Bruce SubGHz Replay say that, as sent, the board only prints how to use them, because they need a saved signal or key that the app does not fill in.
- Flipper Zero: the action called SubGHz Replay is now SubGHz Test Signal. Sent with nothing after it, `subghz tx` does not replay a captured signal. It sends the Flipper's own test signal, a fixed Princeton key at 433.92 MHz, ten times, and its words and the command's entry in the Flipper's list now say so. It is still offered, still an attack and still lab-only.
- LxveOS: `evilportal stop` and `badble stop` are sent without a confirmation. Each was read as the attack it stops, and a person was asked to confirm a stop as if it were one.
- The app's request lines in the log file and the recent-log buffer that a bug report is made from no longer hold a place, a query or a client's address. A map tile's zoom and numbers, the Flock overlay's box and a client's address were in every request line. The app's lines for a refused or accepted WebSocket no longer name the client's address, and name the web user only with `--log-level DEBUG`.
- The recent-log buffer takes out the sign-in token, the Socket.IO session id and terminal colour codes, as the log file did. It kept all three.
- An error in a web request that nothing handled is logged with its route and traceback, no longer with the request's path and its values.
- A target action logs the port and the first word of each command it sent. It logged the whole command, so the name of a network it was run on went into the log file. The whole command is written only with `--log-level DEBUG`.
- A request to the web workspace, signed in or not, can no longer put a terminal control code or a line of its own into the console, the log file or the recent-log buffer through its method. The app's request line wrote the method as the client sent it.
- A mission step refused on a port that is not armed is logged with the first word of its command. The whole command, which can name a network, is written only with `--log-level DEBUG`.
- An AutoRouter rule that fires logs that it matched a target, without the target's MAC. The MAC is written only with `--log-level DEBUG`.
- A saved capture list that could not be read was written over by the next capture, and every recovered key in it was gone. A file that is not a list is now set aside beside it as `captures.unreadable-<date_time>.json`, a row that cannot be read is written back as it was, and a file the system will not open is not written to for the rest of the run. A save that fails is said, in a `capture.save_failed` event and in `/api/captures`. It used to be passed over, and every capture after it was lost when the app closed.
- A folder named with `CC_CAPTURES_DIR` keeps the rights it has. The first save of the capture list used to keep it to your account alone, and every other account and group lost its access to it and to the files in it. The list's file is still yours alone, wherever it lies.
- The capture list is written to a file that is yours from its first byte, and a save that fails leaves no copy of it behind. A failed save used to leave every recovered key in a file other accounts could read. A save no longer starts a program on Windows, which made every capture line of a board wait for it.
- Two saved rows of one network are read as one capture, and the row with a recovered key keeps it. The later row used to take the place of the earlier, and the next save lost it. A saved row with a time that is no text is held apart as a row that cannot be read; it used to stop every save for the rest of the run.
- A crack started just as its capture was deleted is refused. It used to run for a capture that was gone, and its result was kept nowhere. A delete no longer keeps a stop of the crack, or the app's close, waiting while the list is saved.
- A reason the system gave no words for is said by what it was raised with, and no longer as "The system said: None."
- The BLE history in memory no longer drops its oldest report to take a new one. At 4,096 reports it keeps what it has and refuses the rest, and a position read before is still there for the whole run. Before, a page that had read an early report was told that older reports had aged out.
- Clearing the activity log happens whole or not at all. When the system will not let go of the count of records a full log did not write, as Windows does while another program has the file open, the clear is refused before any file is touched and says so. It used to empty the log, write no record that it was cleared, and answer that the rest was as it was.
- Deleting the oldest file of the activity log names the file that was seen: `DELETE /api/activity-log/files/<name>` takes the `first` that `/api/activity-log` gives for the file, the hash of its first record. A request sent again, a double press or a second window with an old list is refused, where it used to delete the next file, which had taken the same name.
- A full activity log that has room again writes its count of what it did not write once. While the system holds the count's file, the count is not written again, and the records after it are written. The same count used to be written again with every record, and the records themselves were lost.
- The activity log is read, and a delete or a clear that was done is answered as done, while another process sets a file of the log aside. Those answers used to fail with an error.
- A folder where the activity log keeps its count of unwritten records no longer stops the log. The count is kept in memory for the run, and `/api/activity-log` says that it cannot be kept on disk and why.
- A settings file that cannot be read is no longer written over by the next save. It is moved to `settings.unreadable-<time>.json` beside it, kept to your account, and the defaults are used. Before, one save after a damaged `settings.json` replaced every preference and the WiGLE token with the defaults. `GET /api/settings` carries a `problem` line, with the name the file was kept under, for as long as the run has one set aside.
- A settings file that the system will not open is no longer written over either. What you accept or set then, the first-run notice included, holds until the app closes, and the answer of the notice and of every settings save, and `GET /api/settings`, say why in the system's words as `problem`. The notice can be accepted and the workspace opens.
- While a Recon survey runs, a write of its sightings that the system refuses is tried again, up to three times, 50 ms apart. On Windows a file that a virus scanner or a backup tool has open for a moment cannot be replaced, and the write was dropped until the next interval. One that still fails is said in the log, and the next write has the sightings. A survey that ends while the disk still refuses is kept in memory with its sightings, and is saved when the disk takes writes again.
- The same for the hosts of a running Recon scan. A write of them that the system refuses is tried again, up to three times, and one that still fails is said in the log. A write that failed is tried again once in the interval that spaces saves, with what was found since, and not at every host found. A scan that ends while the disk still refuses is kept in memory too.
- A Recon scan whose last save was refused by the disk is kept. After five tries the scan used to be dropped from the service, what it found since the last write that was made was gone, and it read back as interrupted though it had ended as done, cancelled or failed. It now stays in memory with its true end state, its hosts and its sightings, and says so: its record has `saved` as false, and `problem` with what the system said. It is saved when another scan is saved, when asked through `POST /api/recon/scans/<id>/save`, and when the app closes, and then reads from disk like any other. `unsaved_scans` in the answer for `/api/recon/engines` counts them. What is still held when the app closes with the disk refusing is lost. The pages of the workspace do not show this yet.
- Recon refuses to start a scan while eight scans could not be saved and are kept in memory. Each holds all it found, and a disk that took the small files at the start and refused the large ones at the end let scan after scan pile up. The refusal says so and names the way out: save them again, or delete them. A scan that is already running ends as it would, and no kept scan is dropped to make room.
- What a diagnostics report will take out (`src/core/redaction.py`) takes out an IPv6 address with everything written together with it, as one mark: an IPv4 address it ends in, as in `2001:db8::192.0.2.1`, a zone, a port straight after it, as in `2001:db8:1:2:3:4:5:6:443`, and a second address joined to it by a colon. Before, the IPv6 part of an address with an IPv4 tail stayed, an address with a port stayed whole, and two addresses joined by a colon, or one longer than 45 letters with its port, kept groups of an address. A time of day stays, and so does `::ffff:127.0.0.1`, as `127.0.0.1` does.
- The Mesh card shows a connected and identified Meshtastic node. It always said no reader was available: its route read a provider nothing passed, while the app decoded the node for nobody.
- A Meshtastic node whose first answer came too late, or carried a frame the app could not read, is no longer said to be still sending its settings for the rest of the connection. The mesh status says that the app could not read the node's settings and its node list, and to disconnect the node and connect it again. The app does not ask the node again by itself.
- A Meshtastic node on the preset LONG_FAST, or with no region chosen, has its preset and region in the mesh status. A node does not send a setting that is at its default, and the app read such a one as not reported. A node that runs modem settings of its own has no preset named, and `radio.custom` says so.
- A message that a connected Meshtastic node hands in is kept by the app. The app decoded it and then dropped it, so a message sent to your node while it was on the app was lost to the app.
- A signal that is not a number, hops past 255 or a name of more than 256 characters, sent by another node on the mesh, no longer breaks the list of nodes or the list of messages. Each is none in the answer, as the status already had it, and the answers stay readable as JSON.
- A password in the second or a later line of a target action is left out of the activity log, as one in a single command was. It stayed in the record. Lines recorded before this are still in the log until it is cleared.
- A password in the lines of a target action or a broadcast is left out of the event the app makes of the run, as it is left out of the activity log. The Cross-Comm tab showed it in its event log and action history.
- Kali Linux ARM and RaspyJack say in the firmware list that the app has no single image of them to write. They said that writing SD card images is not available yet, which is not what stops them.
- A Flipper row of the firmware list where only qFlipper-cli is missing names qFlipper-cli and says that the qFlipper app with a window is here and can install the package by hand. It said qFlipper is not installed.
- One damaged firmware file no longer stops the firmware card. A file that is not valid JSON made the whole card fail to draw, so nothing could be flashed from it. Its row now says "The app's own file for this firmware cannot be read, so it cannot be flashed.", and every other firmware can still be flashed.
- A flash of Pwnagotchi, Kali Linux ARM or RaspyJack ends with "Nothing was written." and the reason its row in the firmware list gives. It ended with the names of the app's own functions for writing an SD card.
- The install of RayHunter from the Orbic card refuses a release whose .sha256 file for the archive has no address, cannot be fetched, is not text or does not begin with a SHA-256 of 64 hex digits, also where CC_RAYHUNTER_SHA256 is set, and says which, for example "could not get the rayhunter installer: the release's rayhunter-v0.13.0-windows-x86_64.zip.sha256 holds no SHA-256 digest". Such a file ended in a bare Python error, or was held against the archive only once it was downloaded. The install now asks for the checksum before it downloads the archive, so a refusal downloads nothing.
- `/api/flash` refuses a firmware the firmware list does not offer because nothing can work there, with 409, the list's own sentence as `error`, the kind of the reason as `why` and the key of the profile as `key`: no file or image to write, an SD card image, RayHunter, which installs from the Orbic card, a file of your own, a tool the app does not know or that is not on this computer, and a profile file that cannot be read. Nothing is started, no connection is closed and nothing is recorded. Such a firmware could be posted from the older flash page or by a script, and it closed the connection on the port and went on to a path that could not flash it, for RayHunter the older install over adb. Six firmwares whose tool no board has shown working yet (CatSniffer, Sniffle and Z-Stack with cc2538-bsl, PortaPack Mayhem with hackrf_spiflash, WHAD ButteRFly and RNode on the nRF52 with adafruit-nrfutil) now need their tool on this computer and `"unproven": true` in the request. Where the tool is not found, the answer is 409 with the missing tool as the reason, for example "Needs cc2538-bsl, which was not found on this computer.", with the word or without it. Where the tool is found, without the word the answer is 409 with `"confirm_required": true` and nothing starts, and with it the flash goes on as before and its record in the activity log says `unproven`. The three Flipper firmwares follow `CC_QFLIPPER_AUTOFETCH` on Windows, the one system the app fetches qFlipper on: there, set to fetch qFlipper, they flash, and the firmware list gives their `tool_found` as "fetch". On another system they say that qFlipper is missing and are refused. The firmware is now checked before the port, so a request that is refused is no longer told that a port is required or unknown.
- `/api/activity-log` names the log's file from your home folder, as `~\.cyber-controller\audit-trail.jsonl`, and a log kept elsewhere by its file's name alone. Every path below your home folder in a record is shown from `~` too, in records written before as well, and the log itself keeps a path you set, such as the Nmap program's, as you gave it. A home folder that is a drive's root or cannot be found has nothing below it, and a place of the log's file that would still hold your user name is not given. It used to give the whole path, with your user name in it, to anyone signed in.
- After you remove a target, the target list no longer says that it holds the 5,000 targets seen most recently, also when it is full again, until it is cleared. `GET /api/targets/state` then says how many targets went from it while it was full since it was last cleared, and `removed_since_cleared` says that you removed one. The BLE report list does the same for its older reports, and a full list says "1 seen longer ago has gone" for one.
- A clear of the BLE history asked for while a page of it is read waits until the page is answered, so the page's rows, cursor and status are of one run, and the next read is told the cursor is of an earlier run. A page used to carry the old run's rows with the new run's status, and could skip the first reports after the clear.
- The answers that set the Nmap program's path in Recon and the RuView server's address say as `problem` when the settings file could not be opened and the change holds only until the app closes, as the settings routes do.
- A crack whose capture was deleted as it started says "That capture was deleted just now, so no crack was started. Choose another capture." It used to ask you to select a captured handshake first.
- A flash through dfu-util, hackrf_spiflash or a UF2 copy, which only `"unproven": true` lets through while no board has shown them, no longer needs a serial port. A port that is named all the same is not looked up, checked busy, held or closed, and the flash's first line says so, for example "hackrf_spiflash finds the board itself, so COM5 is left alone." or, for a UF2 copy, "The app looks for the board's UF2 drive itself, so COM5 is left alone." A port counts as named only when it is a text of one printable line of at most 64 characters, the blanks at its ends taken off; any other text is as if none was named, so no line, event, record or log holds it. The answer and the record of the flash carry `port: ""`. Its `flash_progress` events carry as their port the name the flash is held under, such as "hackrf_spiflash (no port)", so that the firmware card of a board flashed on a port at the same time does not take them for its own. Before, every flash had to name a port the app knew, held it for the whole flash and closed the app's connection on it, so a board that shows no port could not be flashed without naming another board's, whose monitor or scan was then cut. esptool, qFlipper and the Realtek tool ask for a port as before.
- Two flashes with no port through one tool no longer run at once. The second is answered 409 "Another flash with dfu-util is running. Wait for it to end and flash again.", or for a UF2 copy "Another copy to a UF2 drive is running. Wait for it to end and flash again.", and while the first runs `/api/health` lists it among `busy_ports` as "dfu (no port)".
- A used-up GitHub limit is no longer taken for a network that does not answer. A flash, a picker and every tool say until when GitHub takes no more requests where its answer says so, and the app sends GitHub's API nothing until then. A missing release, a refusal and a profile that cannot find its builds each say what they are. Before, each ended in "Flash failed" or "could not be fetched", and only a 404 got a hint.
- An answer of GitHub's that the app refuses as too long or as ended early no longer leads to a kept copy after "Nothing was written.", and neither does a missing release or a broken profile.
- The offline copy is held against its record: the firmware, the build and its SHA-256, with its boot files of the same archive or address. Before, any file at the vault's path was written at 0x0 as one whole image, the archive of another board too.
- `--check-firmware-updates` no longer says every cached firmware is up to date when GitHub could not be asked. It says why.
- A release whose answer has no tag is refused, and is no longer taken for one called "latest".
- A fault of this computer's own disk during a flash, a kept file that is gone, that another program holds, or that cannot be opened or unpacked, no longer leads to the kept copy of an earlier release and to the words that GitHub could not be reached. The flash ends with nothing written and names the file that could not be read, with the system's reason.
- `DELETE /api/downloads/<name>` no longer deletes a file a flash is fetching, checking or copying. The answer is 409 and says it can be deleted when the flash is done.
- `--check-firmware-updates` says of a firmware whose release the app pins that GitHub was not asked, and of a kept download that names no firmware that it is kept and not known. Neither is called up to date. The downloads of the tools that are not esptool now name their firmware and release.
- The build picker no longer says a build of HackRF, a DFU board, a cc2538, a Flipper or a Meshtastic UF2 board is kept on this computer. A flash of those still needs GitHub. Only the builds that esptool writes are flashed from a kept copy.
- The end of a GitHub limit is read by GitHub's own clock. On a computer whose clock was behind, the app waited up to an hour and named the end of that hour, and on one ahead it asked again each minute while GitHub still refused. Where GitHub's answer does not say when it was sent, the app says it asks again in a minute instead of naming a time.
- `DELETE /api/downloads/<name>` with the name in other letters is refused with 409 while a flash uses the file, on a volume that ignores case as macOS's own does. Before, it removed the file under the flash.
- Identify no longer takes another board for a Bruce board because a word inside one of its lines, such as a network's name in a scan's row, holds Bruce. A board is read as Bruce from a line that begins with Bruce's own words.
- Closing the app during a reading of a board or a backup waited for it, up to 15 minutes, and then stopped with an error box while esptool went on holding the port. The reading and the backup are now ended at once, and so is a flash that has not begun to write. A write or an erase that has begun is still waited for.
- When the app ended a tool, for a cancel or for its silence, it stopped reading what the tool printed at once. A cancel that came just after esptool said that a write or an erase began, and before the app read that line, was answered with "Nothing was written" or "Nothing was erased" while the board was being changed. The app now reads everything the tool printed before it says how the work ended. Where it could not see the tool end, a write or an erase says that whether it began is not known.
- When the app ended a tool run on a port and could not see it end, the port was called free all the same, and a second esptool could be started on it. Such a port now stays busy until the tool is seen gone, and new work on it is refused: "A tool the app ended on <port> has not gone yet and may still hold the port. Unplug the board, or close the app and open it again."
- A port that a tool the app ended may still hold is called that wherever it is busy: by a flash, a connection, an identify, a command, an unlock, a broadcast, a macro and the terminal. They said it was busy with a flash or with another operation, though nothing ran, and did not say that unplugging the board frees it. Work that runs on a port keeps the words it had. `/api/health` lists such a port under `held_ports`, apart from `busy_ports`, and no longer calls it flashing.
- A flash, a restore, an erase or a backup whose reading of the board ended by itself, and left something the app could not see gone, started its next esptool on the same port all the same. It now ends there with the words for a port a tool may still hold, and nothing is written.
- The app stops giving numbers for a Marauder board's list when a line in it cannot be the board's own row, and keeps why. It used to go on numbering the networks after such a line: a network's name that held a line end split its row, every network after it got a number one off from the board's, and Deauth AP, Probe Flood or Evil Portal could mark the network listed next to the one you chose. At such a line, at a network printed twice in one list and at an `add -a` or `load -a` you sent, the app drops every number of the list and gives none until the next `scanall` you start.
- The parser no longer makes a capture or a file path from a line Marauder never prints. It read "Handshake captured", "EAPOL found" and "PCAP saved to" from any line of a Marauder board, so a network's name could put a handshake that was never captured in the crack list, or a path the app then looked up on this computer.
- A Marauder network's name in the target list is the one the board's own list gave it. A name from the air could print lines in an older form that no Marauder prints for a scan and give its own name to another network the board had listed, so the target showed that name with the other network's address and number, and a person who chose it by name acted on a network they did not mean. While the board's list holds an address, also after its numbers were dropped and until a new list begins, such lines no longer name that network.
- The capture list, the crack and the Crack Lab's field no longer ask this computer about a path a board printed. The capture list asked Windows at every page load whether the path a board gave for a capture was a file, the crack used that file, and the Crack Lab put the path into its field, so a nearby network's name that made a board print a path such as `\\host\share` made Windows sign in to that host as you. A capture is now crackable from here only by its inline line, the Crack Lab's field stays empty for a capture with no file of the app's own, and the capture export calls the column `board_path`. No board's file was ever readable from here, so nothing that worked stops working.
- The Crack Lab stages a capture's hash line in the captures folder under a name the app makes: from the network's address only when it is one, else from a short hash of the capture's own key, so the same capture loaded again is staged in the same file. A bssid a board printed, such as `\..\..\x`, used to put the file outside that folder. A file that would still not be in the folder is not written, and the Crack Lab says so.
- A crack started from the page removes the file it writes the capture's line to also when that write fails or the crack cannot be started. A crack that could not be started used to leave every later crack refused as already running until the app was restarted. A failed write now says "The capture's line could not be written to a file for the crack, so no crack was started."
- On the page, a capture that cannot be cracked from here says that it has nothing this app can crack from, and that a file the board saved for it is on the board. It used to say it had no local capture and to retrieve its .pcap first, which nothing in the app does.
- A crack from the page with the aircrack engine is refused at once, saying that aircrack reads a capture file, and which engines crack from the line: the native engine cracks a PMKID line, and hashcat cracks a PMKID line and an EAPOL line, so an EAPOL line is sent to hashcat alone. It used to start and end with "not a capture file" and the name of a temp file you never chose.
- On Linux and macOS, the box that says why Cyber Controller did not start, the box that asks whether a wiped copy starts fresh, the unlock prompt and the interface chooser show a name a board or a network sent exactly as written. A name holding HTML could make them draw something else, and a link in a box opened when you clicked it.
- On Linux, the tray message of the Qt desktop window that says a key was recovered shows the network's name as written. The desktop's notification service could read a name holding HTML as markup and show bold text or a link the app did not write.
- WiGLE's reply to an upload is shown as the server wrote it. A reply with `&` or `<` was shown as `&amp;` or `&lt;`.
- A GhostESP handshake is listed only from three whole lines in a row as the board prints them, `Handshake found!`, `AP=` and `Pair=`, and it carries the pair. While a probe listen ran, two probe requests from a phone nearby, whose names the board prints as they came, listed a handshake that was never taken, for any access point the phone named.
- A GhostESP station is listed only from whole lines in the order the board prints them. Three probe requests from a phone nearby made a station that does not exist under a real access point's list number, and "Deauth Client" was then offered against that access point.
- The last access point of a GhostESP scan is in the target list as soon as the board prints it. It waited for the next command, and the line after it lost its own event. A BSSID, RSSI or Channel line that came after an access point is no longer taken into it.
- A whole line that is a command the app sent to a GhostESP board, behind the board's prompt or alone, is read as that command's echo and not as the board's answer, so a name you type into a command such as `beaconadd` or `connect` is not read as a row. Only the board's own prompt is taken off a line: a name of 1 to 31 letters, digits, `_` or `-`, in the board's colour codes or none, then `> `. A record the board prints right behind its prompt is still read.
- Identify no longer takes a board for a GhostESP board because a word inside one of its lines, such as a network's name in a scan's row, holds "GhostESP" or "[Ghost]". A board is read as GhostESP from a line that begins with GhostESP's own words, such as its answer to `help`.
- While GhostESP's pineapple detector runs, the names it prints for one transmitter no longer make an access point row. Five short names with line ends in them wrote a whole row there, with any address and list number, and "Deauth AP" was then offered for a network nobody chose. From the line `SSIDs (n):` on, no line is read as a row until more bytes have passed than those names can hold, so a row the board prints right after that line can be missed.
- The target list keeps the security a GhostESP C5 or C6 prints for an access point on a line after its address. A target the list already held kept only a new signal, channel, name and number. A later `Unknown`, which the board prints for a kind of security it has no name for, such as OWE, fills an empty field and does not replace a security or a vendor the list already holds.
- The install of RayHunter from the Orbic card says why GitHub gave no release in the words a flash uses, for example "GitHub takes no more requests from this computer until 21:40. Without a GitHub token it allows 60 an hour." It said the bare error, "HTTP Error 429: refused".
- The install of RayHunter refuses an archive larger than 256 MB, a .sha256 file longer than 4096 bytes and a `CC_RAYHUNTER_SHA256` pin that is not 64 hex digits, and keeps nothing of them. An answer of any length was read whole into memory, and a pin of another form downloaded the whole archive before it was refused.
- `DELETE /api/downloads/<name>` no longer deletes RayHunter's archive while the install unpacks it. The answer is 409.
- A second install of RayHunter from the Orbic card, while another is still fetching, unpacking or running its installer, ends at once and says that an install of RayHunter is already under way. It waited without a word, and behind a download that trickled every later install waited until the app was restarted. Two installers can no longer sign in to the same hotspot and restart it at once.
- A Flipper Zero's command line now opens once the Flipper has answered the app's identify on that connection, or once the board is marked as a Flipper: the app then holds the port's DTR line high, until a later identify of the port goes unanswered. Before, the app held DTR low on every port, and Flipper firmware from 1.3 on does not listen then. A port that is a Flipper's by its USB identity alone keeps DTR low, because a Flipper in USB-UART bridge mode has that identity too and hands DTR on to a board wired to it. For the same reason a Flipper that identify named opens its next connection with DTR low, until it answers identify again.
- Identify can name a Flipper Zero. It raises the port's DTR line for its question, a random word that is no command, and sends it with the carriage return the Flipper's command line needs. Only the command line's own answer to that word names the board a Flipper, so the terminal shows that it could not find that command. Before, it asked with DTR low and a line feed, and a Flipper never answered. When the Flipper's command line does not answer, DTR is low again as soon as identify is done, also when a macro or a broadcast took the port meanwhile and another identify of the port waits behind it, and also when the Flipper had answered an earlier identify on that connection. The board is then unknown again. Where its line was high before the question, identify says that the Flipper may be busy with a command, in USB-UART bridge mode or in use by another program, that a command it was running may have ended with the line, and that it takes lines from the app again once it answers Identify or you mark it as a Flipper Zero.
- Identify no longer names a board a Flipper Zero from what it prints. A scanning board prints the names of networks and Bluetooth devices as it hears them, and a name that held the Flipper's prompt `>: ` or the words Flipper Zero could make an ESP32 read as a Flipper.
- Identify no longer raises the DTR line of a port with a Flipper's USB identity for a Meshtastic node's framed request, and no longer takes the node's answer for a Flipper's. Once the app set such a port to the Flipper's firmware by itself, the line went high on the board behind the Flipper's USB-UART bridge.
- A firmware you set for a board while identify waits for a Flipper's answer moves the port's DTR line and line end at once. They stayed as identify had set them until its wait ran out.
- Connect no longer asks a Flipper Zero that has answered Identify on that connection. With "Identify boards as soon as they connect" turned off, a second Connect, such as one in another panel on a port the first one holds, asked it again, and a Flipper busy with a command did not answer and lost its DTR line and the command. With the setting off, Connect now writes nothing to any board, and with it on it does not ask a Flipper that has answered.
- An identify that a newer identify of the same port overtook writes nothing to the board, and says that another identify took its place. Pressed twice, Identify could put the Flipper question into the board twice, and a Dead Man's Switch gate behind a Flipper's USB-UART bridge took each for a wrong password.
- A firmware you set for a board moves the port's DTR line and line end also while a macro or a broadcast holds the port. It used to wait until the run let the port go, and the run's lines went out with the line a Flipper question had raised.
- A BW16 scan is read as one list of the board's own rows. A network's name is printed inside its row as it came over the air, and a name with a line end in it can print a row of its own: it could rename a row, and "Deauth (this index)" then went to the network that really had that number. A list whose numbers do not rise, that gives a number twice, that holds a line which is no row, or that no AT+SCAN of the app began is now doubtful, with every row in it. In the workspace, a deauth by number on such a row asks first, whatever the Safety settings say, and says why before the usual warning. It runs once the person says yes to those words.
- After AT+SCAN the access points a BW16 listed before lose their numbers, and "Deauth (this index)" is no longer offered for them until the board lists them again. Before, a row of an earlier scan kept its number, which may now be another network's.
- A BW16 line in the bracketed layout no longer gives an access point the address it printed, which a network's name can print. The row is kept by its number, and the address beside it as what the line said.
- Identify no longer takes another board for a BW16 because a word inside one of its lines, such as a network's name in a scan's row, holds `AT+` or a Realtek boot word. A board is read as a BW16 from `[Vampire Deauther Ready]` or a line that begins with one of those words.
- A BW16 row whose network has no name no longer shows the name an earlier scan had at its number. A new row at a number now replaces all the row before it gave there: the name, also when it is empty, the channel, the signal and whether its scan is doubtful. Before, a hidden network at number 3 could read as a name a nearby device had forged at 3 in an earlier scan, with no doubt beside it.
- A yes to an action on a target counts only for the words the app asked it with. A request that says the person confirmed is asked again, in the words of now, when the app asked nothing yet for that action on that target, or asked in other words: another name at the number, or a doubt that came with a new scan. Before, a yes given to one question ran the action after the question had changed. A yes is taken as it is checked, before anything is written, so two requests that carry it at once run the action once. A run that then wrote nothing, because another run held the port, the board had no link or its Dead Man's Switch prompt refused it, leaves the yes standing. This holds in the workspace. The desktop Targets and Network tabs still ask in their own way.
- In the workspace, every action that sends a BW16 a number now says that the board acts on its own row of that number, and that the name the app shows was read from the board's list, which a device nearby can write into. A name on the board's last row can print a row after it that no reading can tell from a network's. It asks only as the Safety settings say when no doubt was seen.
- The words of a doubtful BW16 scan no longer put a network's name inside the app's own sentences, where a name could close its quotes and add words in the app's voice. The names come after the sentences, a line each that begins "The board's list read at row <n>:", cut to 32 characters and with control, format, direction and line separator characters taken out.
- AT+SCAN to a BW16 is noted before it is written. A board that answered before the write returned had its list's head taken as one nobody started, and the next head a network's name printed was then taken as the board's own.
- A BW16 scan keeps the names of its newest 256 rows, where it kept every name until the board's next tag line. A doubtful scan whose older names went says so.
- A BW16 scan asked for while the board was still printing its last list is doubtful. The board reads AT+SCAN only once it has printed the list it is on, and a network's name in the rest of that list could print the head line the app was waiting for: its rows were taken as the board's own, and the board's real list after it was said to come from a scan the app did not start. Now every list from then until the next scan that begins cleanly is doubtful, and a deauth by number on its rows says "The app asked for a scan while the board was still printing its last list, so it cannot tell which list is the new one. Scan again when the list has stopped."
- Another network at a BW16 row's number is first seen when the board listed it there. It kept the first-seen time of the network that had the number before, in the target list and in the CSV export. A row with the same name keeps its time.
- A network's name the app cannot show, such as one made only of zero-width or direction characters, no longer reads as no name beside a deauth by number. It reads "The board's list read a name at row <n> that the app cannot show.", and `names` gives it as null, so a yes given while that row was a hidden network does not count for it.
- A saved capture whose count is text, or no whole number, is held apart as a row that cannot be read, and a report of its network makes a capture of its own. It used to stop every later report of that network from being kept, and the list from being saved. Only a file written by hand or by another version has such a row. A count written with a point, as `3.0`, is read as that number, and its capture shows as before.
- Two saved rows of one network with two different recovered keys keep both, and both are shown. The capture has the first, and `GET /api/captures` gives the other with it in `other_keys`, with the network name of its row, since one access point can carry several networks; its row is kept as it was and written back, and `other_key_rows` counts such rows apart from the rows that cannot be read. A key that a new crack of the capture replaces is kept beside it the same way, under the name of the network it was recovered for, also when the access point has taken another name since, and a key is shown once. `GET /api/captures` gives a cracked capture's `cracked_ssid` beside its key: the network the key was recovered for, which can differ from the capture's name. Deleting the capture deletes both, and its answer and its record in the activity log say how many such rows went and the network names they were of, with no key. Before, the first took the other in and the second key was gone at the next save.
- A Recon scan that could not be saved is in the list of scans and in the export of every scan even when its folder is gone, newest first with the others, and can be deleted from there. Scans that begin in the same second are listed in the order they began. An unsaved scan used to be found only by its ID.
- An activity log file with no record that can be read can be deleted: `DELETE /api/activity-log/files/<name>` takes `"first": null` for it, as the list gives it. It used to be refused, and as the oldest it held back the delete of every later file until the log was cleared. The answer and the record say it held 0 records, and give its `lines`. A file whose records are among damaged lines is said to hold only its records, with its `lines` too. Null for a file that holds a record is refused, and nothing is deleted.
- A clear of the activity log that the system stops part way writes a record that says how many records went before the system kept a file, and the Activity Log card has words for it. The record goes into the file the log writes now as it stands, also when the log is full, so a file the system holds cannot stop it. When even that write is refused, the answer says the log could not record it. A clear stopped before any file went keeps the count of what a full log did not write. Before, those records were gone and the log said nothing of a clear. The chain still checks from the file that was kept.
- No record of the activity log goes unsaid when the system refuses it: another program holds one of the log's files, a file of the log cannot be written, or the disk is full. Each record it could not write is counted as a full log counts one, the count is written to the log once there is room, and `/api/activity-log` says so in `message`, of the last record it tried: "The activity log could not write its last record: a file of the log was held by another program. Closing that program lets the log record again. 3 records were not written." "Held by another program" is said only where the system said so. For any other refusal the words say that a file of the log could not be written, with the system's own words and no path. When the count's own file cannot be written either, the count is kept for the run, and the answer says so. Before, each such record was lost with no count and no word, for as long as the file was held, as after a clear that the system stopped part way.
- A file of the activity log that another program holds no longer leads to deleting the older files. The log makes room whole or not at all: when a file cannot be moved, or the first record of the new file cannot be written, every file that was moved is moved back, and the log is not said to be full. Before, the older files had moved already, the log said it was full with places empty and asked for its oldest file to be deleted, and each delete took another kept file and made no room.
- The count of records the activity log did not write is let go only once the record that says it stands in the log. When that record cannot be written, the count stays and takes in the record that was being written. It used to be let go first, and was lost with that record.
- A count of unwritten records that cannot be read is said as not known: "An unknown number of records were not written.", and the record of it says so once there is room. It used to start again at one and be said as "1 record was not written."
- A record of the activity log that the system refuses part way no longer breaks the chain or writes over the oldest file. When the last record of the current file cannot be read, the record is counted, where it used to continue the chain from the file before it. When the size of the current file cannot be read, no file is moved, where a full log used to move its files along over its oldest one.
- The activity log is whole after the app ends in the middle of a record, killed or with the power gone. A log that ended between two moves of making room is no longer said to be full with a place empty: it is full only when every place holds a file, and the next record finishes the moves. Before, it asked for the oldest file to be deleted, which was a file it still had room for.
- The current file of the activity log begins with the record that says the log goes on from the file before, also when the app ended before that record was written, the record was torn or the file was removed by hand. Before, the check called that file broken once the older files were deleted, though nobody had changed it.
- The count of records the activity log did not write is said once. It is given a mark when it begins, and the record that says it carries the mark, so a count whose record the app wrote just before it ended is not written again at the next start, and a count that a gate command in a terminal wrote while the app could not remove the count's file is read and said. Before, the first was said twice and the second was removed unread, and its records were lost. A count file written by an earlier version has no mark and is said as before.
- A copy of the activity log that a mend of a torn line left, because the system kept it or the app ended, is removed by the next mend and by a clear. When the system does not let it go, the clear's answer says that a copy holding records from before the clear is still there, names it, and says that clearing again removes it once the system lets it go. Before, nothing removed it, and records a person had cleared stayed on the disk.
- When the system does not confirm that the activity log's last record is on the disk, `/api/activity-log` says so in `message`, in the system's own words with no path, until a later record is confirmed. The record is not counted. Before, only the app's own log was told.
- A record of the activity log whose details JSON cannot hold, such as a set, is written with the details it can hold, and names the others in `left_out`. It used to raise an error, was neither written nor counted, and stopped the action that asked for it.
- LxveOS: a code reads as lapsed 30 seconds after it was asked for, and ARMED as old 2 minutes after the board was armed or last sent an attack, though the board keeps saying pending and armed until a command finds them over. Asking the board its state used to keep a dead code waiting and an idle board ARMED for good.
- LxveOS: a question to a board takes one answer. A second word about the arm gate in the same wait, which a portal's visitor can type, was taken over the board's own answer.
- A board whose port the system no longer lists, a USB cable pulled, while the app saw it run its evil portal or keyboard or heard it say it is armed, stays in `not_known` of `/api/safety-state` with the words that it may still be sending, and its record gets that back when the port is there again. It went with the port, and `/api/safety-state` said it was sure. When the board's USB serial number does not show that it is the same board, the words say the board on the port now may be another one.
- LxveOS: on a build where BLE or Wi-Fi is not active, the board's word that it cannot run the keyboard or the portal, in answer to the app's own `badble stop` or `evilportal stop`, ends it. A keyboard start line typed by a portal's visitor stayed on the lamp for good.
- The SAFE lamps of the workspace read SAFE only when the app answers that nothing is armed and that it is sure. A board that says it is armed and an attack the app saw start and not stop read ARMED, with the reasons in the lamp's tooltip. When the app is not sure, as of an LxveOS board that says it is not armed, or has not answered yet, the lamps read NOT SURE in amber, with the app's words in the tooltip. They read SAFE from the routing rules and the consent boxes alone, also before the app had answered and when asking it failed.
- A board connected again before the app's port watcher saw its port come back keeps the warning of what it ran. The watcher put a new record over it, and the warning was gone.
- A warning kept for a board that may be another one says so also when the board said it was armed, and says that it goes when the app is started again or when it is removed in the app. Only a board known to run LxveOS is told to type its stop line. `POST /api/arm/remove-warning` removes such a warning while no board on the port is connected, and the activity log says so. A board of another firmware on that port could not clear it, and it came back on every unplug.
- A Flock-You board's camera is listed once, from its JSON line, and only with a MAC as the firmware prints it. Each camera was counted twice, from the human line too, and a network named with `flock`, a line end and `{"mac_address":"flock"}` made the target list and the Flock map show a camera that was not there. The human line is still shown in the terminal, and a line without a real MAC says "A Flock-You line named no MAC address, so the app does not list it as a camera." A camera whose address came in capitals once and in small letters another time is one camera in the list and on the map.
- A presence reading printed on a plain serial port is no longer taken as a room's presence, because a network's name can write such a line. The log says so once for the port, and `/api/sensing` lists it under `not_taken`, newest first, as "A presence reading came from COM9, which is not a node link. A plain port can carry a name heard from the air, so the app does not take it.", with how many older ones went as `not_taken_dropped`.
- STOP ALL now reaches a connected Flipper Zero. It presses Ctrl+C, which ends a command running at the Flipper's command line, and it says that the app cannot tell whether the Flipper stopped.
- A line typed to a Flipper Zero whose DTR line is low, an intent, a target action, a macro or a mission step sent to it, and its STOP ALL still go, and now say that the Flipper's command line was not open: firmware 1.3 or later has not run what was sent, older firmware may have run it without answering, so check on the Flipper before you send it again. Identify, or marking the board as a Flipper Zero, opens its command line.
- The end of a wardrive no longer sends a Flipper Zero `stopscan`, a command it does not know.
- An Identify waiting behind a running action is no longer cancelled by the probe on connect when that probe is refused, because its setting is off or the Flipper already answered on that connection.
- Whether a Flipper Zero's command line was open is read from the DTR line the port took, not the one the app asked for. A port that refused the line, such as one that is going away, was taken to have it high, and STOP ALL said its presses went to an open command line.
- A line or a STOP ALL to a board no longer waits while a board that has just connected reads the setting "Identify boards as soon as they connect". With a damaged settings file that took seconds.
- The activity log no longer deletes records written by a newer version of the app when an older version opens it.
- The check of the activity log no longer calls the log broken at a record this version cannot read, such as one a newer version wrote, for that alone. Such a record must still carry the hash of the record before it, and the record after it goes on from the hash it carries. Its own hash is checked where it is the one this version computes. Where it is not, the check cannot tell a newer way of hashing from a change: the links hold, and the check's answer counts that record in `unchecked`. `/api/activity-log` and the check's answer give `unread`, how many such records the log holds. A line of JSON that carries no hashes is no record, and the check is broken at it.
- Opening the activity log no longer takes off a last record that lost only its line end, as when an editor saves the file without one, or a record written on to the end of a torn line. The record is kept, and given back its line end.
- After a line of the activity log that is not a record, the next record no longer says that the log went on in a new file.
- Looking at the activity log no longer reads all of its files each time to count the records this version cannot read, and the app's own log says that count once while it stands.
- The activity log keeps its last record after a power cut that left NUL bytes at the end of its file. Opening the log used to take the record off with them. A line of the log nested too deep to be read no longer stops the log: it is kept as a line that is not a record, and the records after it are written, where they used to be lost and the log could go on in memory only. A torn last line is mended only while the log's lock is held, so a record another copy of the app writes meanwhile is not lost, and the record of a clear stopped part way no longer runs on to a torn line.
- A download that slows to almost nothing ends by itself. When less than 16 KB has come in the last minute and the file is not whole, the download stops, nothing is kept, and the words say the file stopped coming. Before, a host that sent a few bytes in each wait could keep a download going for ever.
- Two manual installs of Rayhunter at once no longer write over each other's config and init script. Each install uses files of its own and removes them when it ends, also when it fails. The config is now pushed with unix line ends, as the init script already was.
- A save of the settings that fails no longer leaves `settings.json.tmp` in the folder. The error is raised as before and the saved settings stay as they were.
- LxveOS: a question the app sends while a line of the board's is being read counts as asked while the board printed, so a line a device nearby writes right after it is not taken as its answer, and the lamp says the board was printing. The line used to be counted as heard only once it had been read.
- A GPS sentence whose checksum is wrong is no position. Before, the app cut a sentence at the star without reading what stood after it, so a line the reader had cut or mixed moved the position all the same. A sentence with no checksum is read as before. A right checksum does not show who sent the line.
- Text another device sent to a Flipper Zero no longer makes targets. A Flipper in a Sub-GHz chat prints what it receives as it is, and a message shaped like a Sub-GHz, NFC, RFID, infrared or Bluetooth reading made a target or a count in the signal totals. A Flipper's own command line prints no such format, so the app now shows these lines in the terminal and reads nothing from them. The Flipper's commands and its target actions stay, but no board makes an RFID target now, and its Sub-GHz action is offered only for a Sub-GHz target that another board found.
- A board that printed the Dead Man's Switch prompt is no longer shut off until it is unlocked or connected again when it goes on printing with nothing typed, since the gate prints nothing after its prompt until a line is typed. A network's name could write that prompt and keep STOP ALL from a board that was transmitting. The next prompt of that port says "COM7 printed ordinary output after the Dead Man's Switch prompt, with nothing typed. A gate prints nothing until it is typed into, so COM7 is not waiting at it. A device nearby may have sent that prompt as a name." On that connection the app then writes nothing to the board on its own, a routing rule or the probe on connect, in case it was at its gate after all, and the steps of a macro, a mission or a Recon survey wait until you send that board a line yourself, a STOP ALL or a broadcast that reached it among others not counting; a person's own line and a stop still go. A row that only holds the gate's words further in, as a scan row of a network named so does, lifts the gate, and a line that says unlocked on a board that showed no gate changes nothing.
- When the app is not sure a board is at its Dead Man's Switch gate, it says so and sends it nothing. When the prompt came while the board was running an evil portal or the karma access point, which print what other devices send, a name may have written it, or the board may be at its real gate, which erases it after 2 wrong lines by default or as few as 1. The app cannot tell, so it writes nothing there, a stop neither: STOP ALL goes to every other board and counts that one as `held`, and its words say that the stop was not sent, that the board may still be transmitting, that the app takes the gate away when the board prints a line that is not one of the gate's own, and to unplug the board until then. No request sends a line past a gate: an `anyway` in one is not read. The doubt ends when the board's serial link drops or comes back, and when the gate refuses an unlock you typed into its form; the words of a gate that a node link rides behind name the gateway's port. `/api/safety-state` and every refusal at a gate, a refused broadcast among them, give `sure` and `why`, and the list of intents gives `ready` and `held`. A gate shuts its port even when the question of what the board runs fails.
- A network's name with no line end in it, printed first in an LxveOS board's scan row, can no longer pass for one of the board's own event lines or for a start. A name that holds a line end can still write such a line, and only the board's firmware can stop that. The app still reads a line reporting a karma portal start with the name it used.
- LxveOS: a network's name with no line end in it, printed in an uninterrupted scan row, starts nothing. A `probes` or `apaudit` row can be interrupted by another task's line and leave the name at the first column. The app can then read it as a start.
- An LxveOS pcap line that names no file no longer adds an empty row to the capture list.
- LxveNode: a line that looks like the node's own no longer sets an arm state or picks the parser of the board it relays. The base prints the far board's bytes as they came and its radio carries no key, so a name the far board prints, or a device nearby that speaks the node's radio, could write `LXNODE/0 node arm=armed` or `target=generic`. The arm word is kept as `node_arm` and applied to nothing, and the named firmware is only shown, as `target_said` in the node's telemetry. The text of an `rx` line is cut at its line ends, as the reader cuts a board's output, and each part is read as a line of the far board's own.
- LxveNode: a line typed to a node, in the terminal, a broadcast, a rule and a macro, is judged as the firmware named for the board behind it judges it when that firmware has the line, and otherwise by the most dangerous reading of every firmware the app knows, the node's own among them. An attack of the far board went out with no question, with a firmware named or none, and its stop was asked about as dangerous. A node with nothing named now asks before any line that some firmware calls dangerous. Nothing is refused that went before.
- LxveNode: a line the base passes on keeps its leading blanks when the far board's parser reads it, as it does from that board connected directly. Two requests that name the far board's firmware at once leave the last one named and reading the lines.
- A folder ending in `.bin` is no longer listed as a backup. Only backup files appear in the backup list.
- When the firmware-files folder cannot be listed, its list says why and asks you to check read access. No file is removed.
- On Linux and macOS, a missing qFlipper-cli badge says to install qFlipper for that system and put qFlipper-cli on PATH. The Flipper Zero card can fetch it only on Windows.
- Identify counts a line that begins with a firmware's own tag for that firmware alone. A Flock-You detection whose network name contains `scanall` no longer names the board Marauder or loses its Flock-You detections. Identify also no longer renames a board whose answer names a firmware with a command line, or that is known to run one, to a firmware with none: ESP32-DIV, HaleHound, BlueJammer, Flock-You, the drone mesh, the CSI sensor or Meshtastic. A board that prints only lines of one of these and is not known to run anything else is still named by them.
- A board that prints a Dead Man's Switch password back has it taken out of the lines shown to the app's readers for the rest of that connection, including an echo that comes after other output and a gate refusal returned by the unlock and safety-state routes. Marauder's trimmed echo is covered too. A password with four or more characters after trimming is replaced wherever it appears, so a matching word in a network name changes to `[removed]` there. A shorter password is taken out only of a command echo. If a line runs past the reader's 64 KiB limit, its fragments are passed on as `[removed]` while a password is held. The watch still reads the board's original lines, and only its returned line can change what later readers get.
- In the workspace, an attack by number on a Marauder board (Deauth AP, Probe Flood, Deauth Client's AP, Evil Portal) asks for Safety confirmation before writing anything. After a yes, or at once when confirmation is off, it asks the board which network that number is, with `info -a` and the number. None of the attack is sent when the board names another network, gives no whole answer, or another line is written to that port during the wait. The run answers 409 and says what the app saw. The list of actions shows the question as `check`, and a check that went has its own activity record. A matching answer is in the sent run's note and is not taken as sure, since a device nearby can write it. The wait holds no port, so a typed line, a stop, a disarm, or another action can go through before the app decides whether to send the attack. Stop a running scan first, as its rows break the answer.
- On Windows, access-gate files and the app's data folder lose explicit grants to other accounts when their permissions are hardened. Only the current account and SYSTEM remain.
- Clearing the activity log and deleting its oldest file now need the shared lock. If another program holds it, nothing is removed. Each answer gives both what was removed and whether the operation's own record was written; a failed record is said to be absent.
- A count of activity log records that could not be written now adds this copy's pending count to the count on disk while the shared lock is held, so another copy's count is not replaced.
- A full Recon survey keeps the most recently seen sightings. It lets the least recently seen one go when another arrives, counts what went, and says so in the running and saved answers.
- An older build keeps a newer installed-version record, skips migration and warns before continuing against existing state. An invalid record is kept and reported as unknown.
- An update check with an invalid version or a full first release page without a newer eligible release reports an error instead of claiming the build is up to date.
- A forced `PYWEBVIEW_GUI=mshtml` choice is named when the desktop falls back to a browser, without claiming that WebView2 is missing.
- A diagnostics report now hides an unquoted secret across a lone carriage return, through the next LF, CRLF or end of text. A board's separate CR-only line after a secret can be hidden too, because the report cannot tell it from the secret's continuation. A CRLF keeps the next line visible.
- The coloured LxveOS console prompt now produces the same prompt event as the plain one. A prompt event changes no arm gate state, and a nearby name can still write a whole prompt line.
- A direct settings save reads the existing file before replacing it. If its contents cannot be read as settings, the original bytes are kept beside the file before the new settings are written. If the system refuses to open it, the file is left alone and the edit holds only until the app closes.
- Settings save and reset, first-run acknowledgement, Recon Nmap, and RuView configuration responses include `run_only: true` when an edit holds only until the app closes. A written edit has no `run_only` field.
- LxveNode: a gate line inside a relayed `rx` frame raises a guard on any port, including one whose record names another firmware. That named plain record still follows the plain rule: printed output can lift the guard, even if the port is really a node's. While no firmware is named, a versioned node frame latches the node guard rule. A named LxveNode port keeps its guard and erase question against later printed lines, and its unlock uses `unlock <password>`; an unnamed port at an alias prompt keeps the bare unlock form even after a node-looking frame. A short gate prompt split across frames is joined, including after an ordinary frame. An older bare-only gate may count `unlock <password>` wrong, so unlock it at the board. An automatic drop keeps a node guard in memory only while this app runs and the node returns on the same port name; an app restart or another port name has no prior guard. If another app feature keeps the link open after a person's Disconnect, its live guard still refuses writes; the guard is forgotten only when that link closes. STOP ALL leaves a guarded node port out, warns that the far board may still transmit, and continues to other boards. STOP ALL never reaches a port with no firmware named.
- A plain backup saved to a chosen file now appears only after the requested byte count and its metadata are complete. A cancelled, failed or short read leaves the chosen file and its metadata in place. If the app cannot remove a private incomplete file, the failure message names it.
- When replacing a kept download fails and the system also refuses to put the older file back, the older bytes and their record remain for recovery. The app refuses that name until it can restore the verified older file; cleanup does not remove the saved copy.
- `GET /api/downloads` still lists other kept files when one older copy cannot be restored. Its `storage_warning` field names the waiting file, says why it cannot be used, and tells you to check storage access and refresh the list. The workspace page does not show this warning yet.
- A flash using only files kept on this computer restores a verified older copy before deciding its name is missing. It does not fetch a replacement or use bytes that fail the kept record.
- A diagnostics report takes out matching text from a device's handshake banner, telemetry, latest alert, airspace snapshot and relay link, including text that a nearby device made the board print. Device-held values are looked for after capture secrets and target names. The report counts names that do not fit its limit; it does not claim that a forged line was the board's own.
- Consent for a line to an LxveNode that relays a named LxveOS board now includes what the far board last said of its arm state and the app's uncertainty about that line. Consent for a node without a named far board includes no invented arm state.
- Mission steps now use each selected port's firmware and relayed firmware to label danger. A step whose firmware is not known uses the most dangerous catalog reading and names that uncertainty; an unarmed port sends no line judged dangerous. The preview uses the same reading. The dry run says that it sent no command.
- A refused mission step no longer writes the full command to the DEBUG log. The INFO log keeps the command's first word, and the step result still carries the command for its caller.
- When a connected board has no detected firmware but its name is a registered firmware, web consent uses that name and keeps the earlier danger reading if it is stricter. Typed sends, broadcasts, macros and rules use this reading, and a partial target action's record uses it too. An unregistered name remains unknown; a line that asked before still asks.
- A release build that none of a firmware profile's matching boards accepts is refused before download or tool start, even when named as a variant. The workspace offers only builds allowed by the profile's board rules and says when none fit.
- On Windows, a tool is put into the app's job before it runs. If the app cannot hold or resume it, the tool is ended and the app says it did not start.
- ADB, Realtek and the CYD flash probe now ask the system to end the tool and its children on a whole-run timeout or cancellation. A child that keeps printing after its parent exits no longer bypasses the limit or a stop. A Realtek flash says when the app ended its tool and that the board's state is unknown; if the tree was not seen gone, it warns that the port may still be held. Closing does not cut a CYD probe write, and an unconfirmed cancel is refused while it writes.
- A whole image whose primary bootloader record crosses into the partition table, or whose table record lies outside its sector, is still listed as a whole image and is refused before any write, including a write at a place named by hand. A zero-length primary record is refused too.
- An app alone is refused when any other partition overlaps the sectors its write would erase, or the slot data it would erase. A record contained inside the app, one extending into it from before its start, and two records claiming the same factory, slot-data or OTA-slot role stop before the write. Partition names in refusals are quoted as plain escaped text.
- A routed command with a known password now shows `[removed]` from the first password onward in the activity echo, including the Qt terminal. The full command still goes to the board, and a command without a known password keeps its echo.
- With debug logging on, routed actions, AutoRouter rules, recorded macros, and refused missions now show `[removed]` from the first known password onward in command details. The full command still goes to the board or into a recorded macro step where it did before.
- The firmware card says a write may have happened and asks you to check the board before retrying when the final flash result cannot prove what was written. It says "Flashed and verified" only when success, writing and verification are all confirmed. Its desktop notice gives the same warning.
- A successful flash whose final event confirms writing but has no verification result now says "Flashed" on the card, not that the write may have happened. It does not claim verification.
- The Settings activity card keeps a warning for a full log, records not written or records it cannot read. The warning stays through view changes and failed reads until a successful read reports no gap. A chain check with unread or unchecked records says that the readable links check out but the whole trail could not be confirmed.
- After Clear, the activity card says whether the clear record was written, not written or unconfirmed. When the clear answer cannot be read, it says the result is unknown until Refresh.
- The Settings tab opens when an update has been checked and shows whether a beta, release candidate or final release is newer than the running version.
- A diagnostics report stops a signed link's query at a literal `\n` in a log or note, so the next displayed field remains visible. A signed field after that escape is removed separately. Actual LF, CRLF and CR query continuations still lose the whole signed query.
- If the activity log ends in a whole JSON line with no usable record hash, the app keeps that file and starts a new one with a record saying the chain cannot be linked across the break. The next event stays in the new file. If no older file place remains, the event is counted as not written.
- A qFlipper flash and its CLI version check run in an owned tool tree and use only the command-line program. An esptool or qFlipper flash whose tool exits but whose tree is not seen gone is not reported as successful. The app says what is on the board is unknown and, where the tool held a port, warns that the port may still be held.
- Crack tool version checks, capture conversion, hashcat, its result readback and aircrack now run in an owned process tree. Stop or app close asks the whole tree to end, including children. The app keeps their stdout and stderr apart and does not report a missing handshake, exhausted wordlist or recovered key from a tool it ended or a tree it did not see end.
- Aircrack exit 1 reports a tested wordlist only when its own progress line proves that run tried keys; a network name cannot supply that proof. If a crack tool's tree was not seen gone, the temporary hash file is left for it to finish reading, named in the result, and cleared by the app's day-later scratch cleanup.
- An unexpected error during backup, restore, erase or a flash of your own file no longer puts the system's error text, which may contain a private path, in the answer or progress event. The answer says the app cannot tell how far the work got and points to a diagnostic report; the full error stays in the local log.
- A UF2 bootloader drive is found when its top-level `INFO_UF2.TXT` file uses uppercase, lowercase or mixed-case ASCII letters. The board's Model and Board-ID come from the file that was found.
- A UF2 drive with two information files whose names differ only by case is refused before the firmware copy. The answer says to keep one information file on that drive.
- With a password and a key under the policy `both`, the encrypted vault now needs the two together. A copy of its files and the key file no longer opens it with the key alone, and the password alone no longer opens it either. A recovery code, if one is set, still does. A vault from an earlier version is changed over once a recovery code is confirmed: at the next unlock with the password and the key, or when you choose `both` again. Until then it opens as before, and the app says so. A copy of its files made before the change-over still opens with one factor.
- `--recover-gate` rebuilds the gate of a vault that needs both from the password and the key together, or from the recovery code. One of them alone rebuilds nothing, and it says why.
- A change of policy that removes a way into the encrypted vault first opens the vault with every way in the new policy relies on. A keyslot its factor cannot open stops the change, and nothing is changed.
- A refusal of a new key and the log name the key's folder by its name, not by its whole path.
- Nmap version checks and scans run in an owned process tree. Cancel and app close ask the scan and its children to end. A scan whose child keeps an output pipe open or whose tree was not seen gone is not reported as completed; the hosts and progress already read from its XML file are kept.
- Settings and RuView now warn when a change is in use but was not written to disk, and show the file problem. Settings also shows the problem on load, before the first edit.
- A firmware cache replacement briefly refused by Windows is retried for a bounded time after releasing the fetch lock, while the older bytes and record stay recoverable.
- Generator readiness, esptool availability and Defender status and help checks now end their child processes with the probe. A timed out probe or a tree the app did not see end cannot report readiness or availability. Defender's executable check still accepts a completed nonzero help exit as proof that the program started.
- A detached or clearsigned GPG check trusts a good signature from the pinned key only when GPG exits zero and its whole tree is seen to end. A cut run or a child holding output open without a bad signature status is reported as unverified; the existing SHA-256 fallback remains where the image's verification rules allow it.
- A GPG check that printed a bad signature, revoked key or expired key or signature refuses the image even if GPG was later cut off or its tree was not seen to end. The app also says how it ended the tool. An inconclusive check with no signature status remains unverified.
- Generator rejection messages remove terminal escapes and control characters before clipping the detail.
- A Marauder action that uses a network number asks for a separate yes if a scan row was incomplete or a bare, different address line appeared beside a matching board answer. It says to stop the scan before checking again when a running scan may have printed the line. The yes repeats `info -a <number>` and sends if the address still matches and the doubt has not changed. Turning questions off in Safety skips the yes. A sent result and its audit record say that the number was sent under doubt. A whole contradictory answer still refuses the action.
- If the first action write under that doubt has an unknown outcome, the route and audit say that the number may have been sent while the app could not be sure what it stands for.
- A Marauder scan row with an incomplete name stays visible under its network address, signal and channel. Its name is shown as incomplete instead of using the cut text.
- If the gate stops accepting a recovery code but its vault slot cannot be removed, the app says the removal is unfinished. The next unlock with the password or key tries to remove the slot.
- If a gate settings save raises after replacing the file, recovery-code removal, code confirmation and policy changes read the settings again while the store is locked. A change that landed is finished; a change that did not, or whose result cannot be read, is reported as such.
- A firmware profile whose `resolver_params` is a list or string has an unreadable row in the firmware list. Flash refuses it with that reason, and other profiles stay available.
- An automatic rule now judges its command by the board's name when the board's firmware is not set, as a typed command is judged. A rule that was enabled as safe no longer sends a command that the named firmware marks dangerous, such as BlueStress's START, unless it was armed. The board's terminal says the rule did not fire. To arm it, disable the rule and enable it again.
- A macro's progress message no longer shows a password in the step it sends. `join -a 0 -p <password>` is shown as `join -a 0 -p [removed]`, as the activity log records it, whether the password is in the macro or typed in when it runs, and a step that holds only the password of the step before it is shown as `[removed]`. The board still gets every step as it is. A board that repeats a command it was sent shows it in the terminal as before.
- A macro step whose write failed after it may have begun is no longer reported as a send error. The macro now stops and says that the step may have reached the board and the app cannot tell, names that step without its password, says which later steps were not sent, and asks you to check the board before you play it again. A step that was refused, or whose write took none of its bytes, is reported as before.
- An Nmap scan whose tool ends between exit checks now keeps its hosts and reports the exit code. If the code cannot be read after the tool ends, the scan fails with that uncertainty in its message.
- On the desktop, if work that started late held the window open after "Close when this work is safe to leave", choosing it again now closes the window when that work ends. Before, the wait ended and the window stayed open.
- Identify says a Flipper Zero's DTR line fell only when the port accepted high and then low. If the port refused low, the note says the app asked for low while the port's last accepted setting is high. The Identify panel shows this note beside its button.
- On Windows, access-gate files and the app's data folder lose explicit grants to other accounts when their permissions are hardened. Only the current account and SYSTEM remain.
- If the gate stops accepting a recovery code but its vault slot cannot be removed, the app says the removal is unfinished. The next unlock with the password or key tries to remove the slot.
- If a gate settings save raises after replacing the file, recovery-code removal, code confirmation and policy changes read the settings again while the store is locked. A change that landed is finished; a change that did not, or whose result cannot be read, is reported as such.
- A whole image whose primary bootloader record crosses into the partition table, or whose table record lies outside its sector, is still listed as a whole image and is refused before any write, including a write at a place named by hand. A zero-length primary record is refused too.
- An app alone is refused when any other partition overlaps the sectors its write would erase, or the slot data it would erase. A record contained inside the app, one extending into it from before its start, and two records claiming the same factory, slot-data or OTA-slot role stop before the write. Partition names in refusals are quoted as plain escaped text.
- On Windows, a tool is put into the app's job before it runs. If the app cannot hold or resume it, the tool is ended and the app says it did not start.
- ADB, Realtek and the CYD flash probe now ask the system to end the tool and its children on a whole-run timeout or cancellation. A child that keeps printing after its parent exits no longer bypasses the limit or a stop. A Realtek flash says when the app ended its tool and that the board's state is unknown; if the tree was not seen gone, it warns that the port may still be held. Closing does not cut a CYD probe write, and an unconfirmed cancel is refused while it writes.
- When replacing a kept download fails and the system also refuses to put the older file back, the older bytes and their record remain for recovery. The app refuses that name until it can restore the verified older file; cleanup does not remove the saved copy.
- `GET /api/downloads` still lists other kept files when one older copy cannot be restored. Its `storage_warning` field names the waiting file, says why it cannot be used, and tells you to check storage access and refresh the list. The workspace page does not show this warning yet.
- A flash using only files kept on this computer restores a verified older copy before deciding its name is missing. It does not fetch a replacement or use bytes that fail the kept record.
- A plain backup saved to a chosen file now appears only after the requested byte count and its metadata are complete. A cancelled, failed or short read leaves the chosen file and its metadata in place. If the app cannot remove a private incomplete file, the failure message names it.
- The firmware card says a write may have happened and asks you to check the board before retrying when the final flash result cannot prove what was written. It says "Flashed and verified" only when success, writing and verification are all confirmed. Its desktop notice gives the same warning.
- A successful flash whose final event confirms writing but has no verification result now says "Flashed" on the card, not that the write may have happened. It does not claim verification.
- A qFlipper flash and its CLI version check run in an owned tool tree and use only the command-line program. An esptool or qFlipper flash whose tool exits but whose tree is not seen gone is not reported as successful. The app says what is on the board is unknown and, where the tool held a port, warns that the port may still be held.
- Crack tool version checks, capture conversion, hashcat, its result readback and aircrack now run in an owned process tree. Stop or app close asks the whole tree to end, including children. The app keeps their stdout and stderr apart and does not report a missing handshake, exhausted wordlist or recovered key from a tool it ended or a tree it did not see end.
- Aircrack exit 1 reports a tested wordlist only when its own progress line proves that run tried keys; a network name cannot supply that proof. If a crack tool's tree was not seen gone, the temporary hash file is left for it to finish reading, named in the result, and cleared by the app's day-later scratch cleanup.
- Nmap version checks and scans run in an owned process tree. Cancel and app close ask the scan and its children to end. A scan whose child keeps an output pipe open or whose tree was not seen gone is not reported as completed; the hosts and progress already read from its XML file are kept.
- Generator readiness, esptool availability and Defender status and help checks now end their child processes with the probe. A timed out probe or a tree the app did not see end cannot report readiness or availability. Defender's executable check still accepts a completed nonzero help exit as proof that the program started.
- A detached or clearsigned GPG check trusts a good signature from the pinned key only when GPG exits zero and its whole tree is seen to end. A cut run or a child holding output open without a bad signature status is reported as unverified; the existing SHA-256 fallback remains where the image's verification rules allow it.
- A GPG check that printed a bad signature, revoked key or expired key or signature refuses the image even if GPG was later cut off or its tree was not seen to end. The app also says how it ended the tool. An inconclusive check with no signature status remains unverified.
- An unexpected error during backup, restore, erase or a flash of your own file no longer puts the system's error text, which may contain a private path, in the answer or progress event. The answer says the app cannot tell how far the work got and points to a diagnostic report; the full error stays in the local log.
- A UF2 bootloader drive is found when its top-level `INFO_UF2.TXT` file uses uppercase, lowercase or mixed-case ASCII letters. The board's Model and Board-ID come from the file that was found.
- A UF2 drive with two information files whose names differ only by case is refused before the firmware copy. The answer says to keep one information file on that drive.
- An Nmap scan whose tool ends between exit checks now keeps its hosts and reports the exit code. If the code cannot be read after the tool ends, the scan fails with that uncertainty in its message.
- In the workspace, an attack by number on a Marauder board (Deauth AP, Probe Flood, Deauth Client's AP, Evil Portal) asks for Safety confirmation before writing anything. After a yes, or at once when confirmation is off, it asks the board which network that number is, with `info -a` and the number. None of the attack is sent when the board names another network, gives no whole answer, or another line is written to that port during the wait. The run answers 409 and says what the app saw. The list of actions shows the question as `check`, and a check that went has its own activity record. A matching answer is in the sent run's note and is not taken as sure, since a device nearby can write it. The wait holds no port, so a typed line, a stop, a disarm, or another action can go through before the app decides whether to send the attack. Stop a running scan first, as its rows break the answer.
- A board that prints a Dead Man's Switch password back has it taken out of the lines shown to the app's readers for the rest of that connection, including an echo that comes after other output and a gate refusal returned by the unlock and safety-state routes. Marauder's trimmed echo is covered too. A password with four or more characters after trimming is replaced wherever it appears, so a matching word in a network name changes to `[removed]` there. A shorter password is taken out only of a command echo. If a line runs past the reader's 64 KiB limit, its fragments are passed on as `[removed]` while a password is held. The watch still reads the board's original lines, and only its returned line can change what later readers get.
- Identify counts a line that begins with a firmware's own tag for that firmware alone. A Flock-You detection whose network name contains `scanall` no longer names the board Marauder or loses its Flock-You detections. Identify also no longer renames a board whose answer names a firmware with a command line, or that is known to run one, to a firmware with none: ESP32-DIV, HaleHound, BlueJammer, Flock-You, the drone mesh, the CSI sensor or Meshtastic. A board that prints only lines of one of these and is not known to run anything else is still named by them.
- LxveNode: a gate line inside a relayed `rx` frame raises a guard on any port, including one whose record names another firmware. That named plain record still follows the plain rule: printed output can lift the guard, even if the port is really a node's. While no firmware is named, a versioned node frame latches the node guard rule. A named LxveNode port keeps its guard and erase question against later printed lines, and its unlock uses `unlock <password>`; an unnamed port at an alias prompt keeps the bare unlock form even after a node-looking frame. A short gate prompt split across frames is joined, including after an ordinary frame. An older bare-only gate may count `unlock <password>` wrong, so unlock it at the board. An automatic drop keeps a node guard in memory only while this app runs and the node returns on the same port name; an app restart or another port name has no prior guard. If another app feature keeps the link open after a person's Disconnect, its live guard still refuses writes; the guard is forgotten only when that link closes. STOP ALL leaves a guarded node port out, warns that the far board may still transmit, and continues to other boards. STOP ALL never reaches a port with no firmware named.
- A release build that none of a firmware profile's matching boards accepts is refused before download or tool start, even when named as a variant. The workspace offers only builds allowed by the profile's board rules and says when none fit.
- The coloured LxveOS console prompt now produces the same prompt event as the plain one. A prompt event changes no arm gate state, and a nearby name can still write a whole prompt line.
- Identify says a Flipper Zero's DTR line fell only when the port accepted high and then low. If the port refused low, the note says the app asked for low while the port's last accepted setting is high. The Identify panel shows this note beside its button.
- A Marauder action that uses a network number asks for a separate yes if a scan row was incomplete or a bare, different address line appeared beside a matching board answer. It says to stop the scan before checking again when a running scan may have printed the line. The yes repeats `info -a <number>` and sends if the address still matches and the doubt has not changed. Turning questions off in Safety skips the yes. A sent result and its audit record say that the number was sent under doubt. A whole contradictory answer still refuses the action.
- If the first action write under that doubt has an unknown outcome, the route and audit say that the number may have been sent while the app could not be sure what it stands for.
- A Marauder scan row with an incomplete name stays visible under its network address, signal and channel. Its name is shown as incomplete instead of using the cut text.
- A diagnostics report now hides an unquoted secret across a lone carriage return, through the next LF, CRLF or end of text. A board's separate CR-only line after a secret can be hidden too, because the report cannot tell it from the secret's continuation. A CRLF keeps the next line visible.
- A diagnostics report takes out matching text from a device's handshake banner, telemetry, latest alert, airspace snapshot and relay link, including text that a nearby device made the board print. Device-held values are looked for after capture secrets and target names. The report counts names that do not fit its limit; it does not claim that a forged line was the board's own.
- A routed command with a known password now shows `[removed]` from the first password onward in the activity echo, including the Qt terminal. The full command still goes to the board, and a command without a known password keeps its echo.
- With debug logging on, routed actions, AutoRouter rules, recorded macros, and refused missions now show `[removed]` from the first known password onward in command details. The full command still goes to the board or into a recorded macro step where it did before.
- A diagnostics report stops a signed link's query at a literal `\n` in a log or note, so the next displayed field remains visible. A signed field after that escape is removed separately. Actual LF, CRLF and CR query continuations still lose the whole signed query.
- Clearing the activity log and deleting its oldest file now need the shared lock. If another program holds it, nothing is removed. Each answer gives both what was removed and whether the operation's own record was written; a failed record is said to be absent.
- A count of activity log records that could not be written now adds this copy's pending count to the count on disk while the shared lock is held, so another copy's count is not replaced.
- A full Recon survey keeps the most recently seen sightings. It lets the least recently seen one go when another arrives, counts what went, and says so in the running and saved answers.
- A direct settings save reads the existing file before replacing it. If its contents cannot be read as settings, the original bytes are kept beside the file before the new settings are written. If the system refuses to open it, the file is left alone and the edit holds only until the app closes.
- Settings save and reset, first-run acknowledgement, Recon Nmap, and RuView configuration responses include `run_only: true` when an edit holds only until the app closes. A written edit has no `run_only` field.
- The Settings activity card keeps a warning for a full log, records not written or records it cannot read. The warning stays through view changes and failed reads until a successful read reports no gap. A chain check with unread or unchecked records says that the readable links check out but the whole trail could not be confirmed.
- After Clear, the activity card says whether the clear record was written, not written or unconfirmed. When the clear answer cannot be read, it says the result is unknown until Refresh.
- If the activity log ends in a whole JSON line with no usable record hash, the app keeps that file and starts a new one with a record saying the chain cannot be linked across the break. The next event stays in the new file. If no older file place remains, the event is counted as not written.
- An automatic rule now judges its command by the board's name when the board's firmware is not set, as a typed command is judged. A rule that was enabled as safe no longer sends a command that the named firmware marks dangerous, such as BlueStress's START, unless it was armed. The board's terminal says the rule did not fire. To arm it, disable the rule and enable it again.
- A macro's progress message no longer shows a password in the step it sends. `join -a 0 -p <password>` is shown as `join -a 0 -p [removed]`, as the activity log records it, whether the password is in the macro or typed in when it runs, and a step that holds only the password of the step before it is shown as `[removed]`. The board still gets every step as it is. A board that repeats a command it was sent shows it in the terminal as before.
- A macro step whose write failed after it may have begun is no longer reported as a send error. The macro now stops and says that the step may have reached the board and the app cannot tell, names that step without its password, says which later steps were not sent, and asks you to check the board before you play it again. A step that was refused, or whose write took none of its bytes, is reported as before.
- On the desktop, if work that started late held the window open after "Close when this work is safe to leave", choosing it again now closes the window when that work ends. Before, the wait ended and the window stayed open.
- An older build keeps a newer installed-version record, skips migration and warns before continuing against existing state. An invalid record is kept and reported as unknown.
- An update check with an invalid version or a full first release page without a newer eligible release reports an error instead of claiming the build is up to date.
- A forced `PYWEBVIEW_GUI=mshtml` choice is named when the desktop falls back to a browser, without claiming that WebView2 is missing.
- The Settings tab opens when an update has been checked and shows whether a beta, release candidate or final release is newer than the running version.
- Settings and RuView now warn when a change is in use but was not written to disk, and show the file problem. Settings also shows the problem on load, before the first edit.
- A command whose write to the board failed after it began is no longer answered as an internal error. The Console, the terminal and Broadcast now say that it may have reached the board and that the app cannot tell, Broadcast no longer counts that board as failed, and the activity log keeps the command as one the app cannot be sure of, without a password in it. An arm or disarm step in the same case already said so, and now leaves its record too.
- An unlock of a Dead Man's Switch whose write failed after it began is no longer answered as an internal error. The app now says that the password may have reached the gate and may have counted as a wrong attempt, how few wrong attempts can erase the board, and what to do before typing it again. The activity log keeps the attempt, without the password.
- The warning that an unlock of a Dead Man's Switch may have counted no longer vanishes with the gate panel when the connection fails. It stays at the top of the Selected Device card, whichever board is selected, naming the port and its connection, while the port is closed, connected again or back at its prompt, and after the page is loaded again. It goes when the board answers an unlock of that port: unlocked, refused with the attempts it has left, or asking to confirm an erase. An app restart forgets it; the activity log keeps the attempt. The words now say to connect the port again and read what the board prints before typing the password, as the failed connection shows no gate until then.
- An unlock the port took no byte of is no longer answered as an internal error. It says that no byte of the password was sent, and to check the connection and try again.
- A file of your own that is the image an ESP8266's ROM loads, at a place of 0, is no longer asked about as written as it is, and the activity log no longer says so. esptool sets the size in its header there, so it is written as a file with no place is, and nothing is asked at a place of 0 for it.
- Kali Linux ARM and RaspyJack say in the firmware list that the app has no single image of them to write. They said that writing SD card images is not available yet, which is not what stops them.
- A Flipper row of the firmware list where only qFlipper-cli is missing names qFlipper-cli and says that the qFlipper app with a window is here and can install the package by hand. It said qFlipper is not installed.
- One damaged firmware file no longer stops the firmware card. A file that is not valid JSON made the whole card fail to draw, so nothing could be flashed from it. Its row now says "The app's own file for this firmware cannot be read, so it cannot be flashed.", and every other firmware can still be flashed.
- `/api/flash` refuses a firmware the firmware list does not offer because nothing can work there, with 409, the list's own sentence as `error`, the kind of the reason as `why` and the key of the profile as `key`: no file or image to write, an SD card image, RayHunter, which installs from the Orbic card, a file of your own, a tool the app does not know or that is not on this computer, and a profile file that cannot be read. Nothing is started, no connection is closed and nothing is recorded. Such a firmware could be posted from the older flash page or by a script, and it closed the connection on the port and went on to a path that could not flash it, for RayHunter the older install over adb. Six firmwares whose tool no board has shown working yet (CatSniffer, Sniffle and Z-Stack with cc2538-bsl, PortaPack Mayhem with hackrf_spiflash, WHAD ButteRFly and RNode on the nRF52 with adafruit-nrfutil) now need their tool on this computer and `"unproven": true` in the request. Where the tool is not found, the answer is 409 with the missing tool as the reason, for example "Needs cc2538-bsl, which was not found on this computer.", with the word or without it. Where the tool is found, without the word the answer is 409 with `"confirm_required": true` and nothing starts, and with it the flash goes on as before and its record in the activity log says `unproven`. The three Flipper firmwares follow `CC_QFLIPPER_AUTOFETCH` on Windows, the one system the app fetches qFlipper on: there, set to fetch qFlipper, they flash, and the firmware list gives their `tool_found` as "fetch". On another system they say that qFlipper is missing and are refused. The firmware is now checked before the port, so a request that is refused is no longer told that a port is required or unknown.
- A password typed straight after its flag with an equals sign, as in `join -a 0 -p=<password>`, is now left out of the activity log, the audit records, the log file and a survey's output, as `join -a 0 -p=[removed]`. Every word that was left out with a password is now also left out wherever the same word stands in that command or in another line of the same run, in any case and with or without quotes or spaces around it: a network name used as its own password, each word of a password that has a space in it, and a second password later in the same command. Such a word is shown as `[removed]` also where it was only an index, a name or a word of another command. The name of a command the app knows to take a password is kept. While a macro is recorded, a password typed in one step is also left out of the log record of a later step. A record that is written one line at a time, such as the record of a typed command, the echo and log line of a routed one, and a survey's output, is still cleaned by that line alone, so a network name typed in one command is shown even when it was the password of another. A password joined to its flag with a colon, and a password inside a longer word, are still shown. A diagnostics report already left out the first and still shows a word that is the same as the password. The board gets every command as typed.
- The Console, terminal and Broadcast now tell you when a failed write sent no bytes. If the board may have received the command, check the Terminal before sending it again.
- The Targets confirmation window now shows the commands it will send when the board has not been asked to check a target number.

## [2.0.1] — 2026-09-04

A patch release on top of 2.0.0: a batch of connection and validation fixes, plus the additions below.
Nothing was removed.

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
- When a started flashing tool ends with an error, the workspace says so and says that what is on the board is not known. A tool the app cancelled keeps its previous outcome and words.
- A temporary refusal to move an unreadable settings file no longer leaves later changes held only until the app closes. Once the file can be moved or read, the next save writes those changes and keeps settings already saved in a readable file.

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

## [2.0.0] — 2026-09-02

The 2.0 line graduates from beta. This is the first stable cut of the reformed single-window GUI, and the
first release the in-app updater offers to everyone on 1.8.0. See `[2.0.0-beta]` below for the reform's full
scope; the items here are what landed on top of it.

### Fixed — 2026-09-03 re-cut (binaries rebuilt)
A live-hardware session plus two deep red-team passes (whole-project, then firmware-by-firmware and
feature-by-feature) turned up and fixed a batch of real issues; the 2.0.0 binaries were rebuilt to include them.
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
- **GUI palette — "Ace Purple".** The reformed GUI's color system is retuned so **purple is the primary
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

## [2.0.0-beta] — 2026-08-08

### Fixed
- **The packaged app now launches the reformed GUI.** The launcher offered only the legacy qt/tk/tui/web
  interfaces (with the old PyQt UI labeled "Full GUI"), and the frozen build bundled no QtWebEngine/Flask — so
  every release opened the un-reformed GUI and `--ui qtweb` could not run packaged at all. The build now bundles
  QtWebEngine (the Chromium runtime) plus the Flask/SocketIO stack, and the reform (`qtweb`) is the default Full GUI.
- **Launcher offers exactly three interfaces** — Full GUI (the reform, default), Classic (PyQt), and Web Remote.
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
- **Wi-Fi CSI sensing — P0 pure core (`src/core/sensing.py`), no hardware.** The honesty spine of the
  planned "Sense" (occupancy/motion) feature: a `SENSING_TIERS` table that fixes what commodity Wi-Fi CSI
  can (PROVEN: presence/motion), might in-domain (EXPERIMENTAL: zone/breathing/people-count/gesture), and
  physically **cannot** (NOT_SUPPORTED: imaging/pose/through-wall/gait-ID/metric-tracking) do — so the UI can
  label every capability truthfully and hard-refuse the impossible ones (`is_supported` fails closed on an
  unknown key). Plus the compact node-verdict schema + tolerant parser (`csi presence=1 motion=0.42 conf=…`)
  and the `verdict_fits_nodelink` ≤219 B assertion (a node emits only the verdict, never raw CSI — it can't
  ride the sealed NodeLink frame). Pure + Qt-free, 12 tests; not wired into any UI yet. Occupancy/motion
  SENSING, **not a camera** — no pixels, no images of people. Design: `WIFI-CAMERA-DESIGN-BRIEF-2026-07-29.md`.

### Changed
- **Version → 2.0.0-beta** — the 2.0 feature beta. (2.0 was reserved for the features + GUI overhaul; the
  reform SPA + CRACK Lab + the wired surfaces above are those features. `beta` = work continues toward 2.0 final.)
- **Settings** now reads the live access-gate status and writes operator settings back to the real store
  (was a read-only/placeholder surface).

### Removed
- **WS5 debloat — the per-firmware GUI pop-outs (Device View skins + Cardputer Remote).** Removed the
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

## [1.9.0] — 2026-08-01

The 1.9 stable release. Consolidates the work previously staged under the `2.0.0-beta` prerelease — that
2.0 label was cut early; **2.0 is now reserved for the full feature set + the GUI overhaul** (built and
integrated first, overhaul last). Backend/serial control only: CC issues firmware CLI commands and never
authors radio frames.

### Added
- **Spade v2 P2b — `OpPanel` (`src/ui/qt/op_panel.py`): the OperationDetail-backed op atom wired to the
  guarded send.** Given a firmware command + a `(cmd, ci)` send callable (operate_tab's guarded `_send`) +
  a readiness provider, it renders `biscuit.OperationDetail` (Start/Stop + Help + Modes from `op_spec`) and
  routes Start through the SAME guarded send — never reimplementing `safety.classify`/`tx_hard_block`, never
  one-tapping an offensive op (a not-ready `set_ready` disables Start with the arm-staircase reason). Tested in
  isolation with a fake send; not yet swapped into Operate-Home (that + the dead-scaffold deletions are P2c).
- **Spade v2 P2a — pure op-spec seam (`src/core/op_spec.py`).** Derives the Biscuit `OperationDetail`'s
  inputs from a firmware `CommandInfo`: `op_help_spec` (title/description/args + the authoritative
  `safety.classify` danger label), `op_modes` (Run vs Manual), and `op_command` (bare verb or `verb <arg>`,
  never doubled). Qt-free + tested, so the P2 OperationDetail wiring reads one clean seam instead of
  re-deriving arg/help logic in the widget. Sends nothing — the guarded send stays in `operate_tab._send`.
- **Spade v2 P0 — pure navigation model (`src/core/nav_model.py`) + a nav-chrome axis on `LayoutProfile`.**
  The GUI overhaul's IA is now one Qt-free `NavNode` tree (5 verb job-surfaces RIG/HUNT/OPERATE/CRACK/MAP +
  a pinned Settings + a capability-gated Sense slot), with `nav_spec()` JSON round-trip and a `visible_nav()`
  that drops any node lacking a real provider (honest-functionality made structural — no "coming soon" render
  path). `LayoutProfile` gains `nav_mode`/`rail_px`/`terminal_docked` derived from form-factor AND density, so a
  7" touch deck (~800x480, "regular" width) now collapses to an icon rail instead of getting desktop chrome.
  Substrate only — not wired into the running UI yet (headless-tested).
- **Whole-app launch-render/resize coherence smoke (`test_app_launch_render_smoke`).** Assembles the real
  `CyberControllerWindow` and renders all 18 leaf screens at three size classes (compact / regular / expanded),
  firing each screen's `resizeEvent` -> `_relayout_*`. After Wave-3 + the Grand-Overhaul touched every screen's
  reflow, the shared terminal, and the timers, this proves they cohere assembled — a layout crash or null render
  on any screen fails the suite, not just a per-screen unit test.
- **Force-firmware now leaves an honest terminal trace (Grand-Overhaul).** Forcing (or clearing) a device's
  firmware on the Operate console — a manual override that changes which commands the device accepts — emits a
  line to the app terminal (`operate` source; the force line at `warn` level, flagged "may not match the
  hardware"), so the action no longer happens silently. The force path itself was verified fully built + honest.
- **Flock Map honest WIP banner (Grand-Overhaul).** The heatmap now shows an amber "Work in progress" notice
  naming the missing piece — the offline known-camera catalog (F3) — so the screen no longer implies it maps a
  full camera database when it only plots live-scan / loaded / OSM-imported detections.
- **App terminal reflects all activity, not just serial RX (Grand-Overhaul).** Node, target, and network-tool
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
- **Firmware command-completeness (Wave-2) — every real command CC was missing, grounded to source.** Each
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
- **Spade v2 D6c-2 — Operate-Home is a pure LAUNCHER; the read-only domain-browser scaffold is deleted (D6 +
  all D-items complete).** OperateHome no longer builds any in-place `DomainDetailView` screen: every domain tile
  navigates to its real surface (`navigate_requested` — Wi-Fi/BLE → the analyzer, Tools → Crack Lab, Settings →
  the Settings tab) or is a greyed P4 roadmap tile (gps/subghz). Removed the per-domain `QStackedWidget`, the
  placeholder/back-button machinery, and the `home_shown` signal; `current_domain()`/`domain_view()` remain as
  honest accessors (a launcher has no in-place view, so they return None). DELETED the retired scaffold wholesale —
  `domain_view.py` (`DomainDetailView`) + `wifi_domain.py`/`ble_domain.py`/`gps_domain.py`/`subghz_domain.py` (the
  four `*DomainView` classes + their DetailPanels) + their four test files — after verifying no production consumer
  remained (identicon coverage lives in `test_identicon.py`, not the deleted `test_wifi_domain.py`). This closes D6
  and the entire P2 Phase-0 wire-or-delete overhaul (D1–D8). safety.py + operate_tab.py untouched.
- **Spade v2 D6c-1 — gps/subghz are honest greyed "P4 · opens in MAP" roadmap tiles; their in-place browser is
  gone.** The Operate-Home domain grid no longer builds a `DomainDetailView` browser for GPS-Wardrive or RF/Sub-GHz
  (their real screen lands in MAP at P4). Each is now a greyed, non-activating `OperationCard` labelled "P4 · opens
  in MAP" — Qt blocks input to a disabled widget, so it can't emit `domain_selected`; an honest roadmap marker, not
  a navigate-to-nothing or a browser wearing an action name (kept as placeholders for planned P4 capabilities). `DomainGrid` gains `roadmap_keys()`; OperateHome skips roadmap
  domains when building screens. The `DomainDetailView` scaffold + the four `*DomainView` classes are now unused by
  production (only a bare OperateHome still builds Wi-Fi/BLE) — wholesale deletion is D6c-2.
- **Spade v2 D6b — the Operate console's per-command atom is now `OpPanel` on the REAL guarded send.** Clicking a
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
- **Spade v2 P2c2c — made the shell posture toggle display-only + deleted the dead escalation path (D3/D4).**
  The `PageLayout` header "Recon/Defense ↔ Offense" control was a *checkable* button whose click emitted a
  `posture_escalation_requested` that `PageLayoutBinder` gated behind a host `authorize_offense` — but production
  never wired an authorizer, so the request was **ALWAYS DENIED**: Offense was unreachable, the click armed
  nothing, and the toggle implied a safety boundary that does not exist. It is now a plain `QLabel` indicator
  (D3), and the escalation machinery is gone (D4): removed `PageLayout.posture_escalation_requested` +
  `_on_posture_clicked`, and the binder's `authorize_offense` param + `_on_escalation_requested`. Posture stays a
  pure **display mirror** (`set_posture`/`posture_changed` → `src.core.posture`, which itself gates nothing). The
  REAL consent floor (`safety.classify` + the OPERATE two-factor arm in `operate_tab._send`) is untouched.
- **Spade v2 P2c2b — dropped the placeholder radio tiles (D8) + the dead `domain_shown` signal (D5).** The
  Operate-Home domain grid no longer carries the `nrf` ("2.4 GHz") and `nfc` tiles — both only ever rendered a
  "coming soon" placeholder for a screen that does not exist, so the grid now shows only domains that genuinely
  land somewhere (Wi-Fi / BLE / RF-Sub-GHz / GPS-Wardrive / Tools / Settings). Also removed `OperateHome.domain_shown`,
  a signal emitted on every in-place domain open but consumed by nothing in production (only a test listened) — a
  dead wire, gone with no behavior change. `_placeholder` stays (a bare `OperateHome` still uses it for
  Tools/Settings). safety.py untouched; no send path involved.
- **Spade v2 P2c2a — deleted the Operate-Home 'Passive/Active' posture theater (D1/D2).** `DomainDetailView`'s
  left posture panel + `active_authorization_requested` / `request_active` / `confirm_active` / `set_passive` are
  gone: the 'Active · Attack' button never actually flipped posture, its signal was wired nowhere in production,
  and it implied a safety boundary that does not exist (the audit's high-severity honesty finding). The domain
  view is now an honest center+detail master/detail; the REAL consent floor (`safety.classify` + the OPERATE
  two-factor arm in `operate_tab._send`) is untouched.
- **Spade v2 P2c1 — Operate Home drops the duplicate Wi-Fi/BLE analyzers (D7).** The wifi/ble tiles are now
  EXTERNAL domains that navigate to the ONE real analyzer (in the Analyze surface), instead of embedding a
  fresh `WifiAnalyzerTab`/`BleAnalyzerTab` clone double-fed from the event taps. Removes the transmit-nothing
  duplicates AND their orphan event-tap connections (a real crash risk: signals into destroyed widgets on
  teardown). `build_operate_home` returns just the OperateHome; `_on_home_navigate` routes wifi→Wi-Fi Analyzer,
  ble→BLE Analyzer. safety.py untouched; the guarded send is unaffected.
- **Spade v2 P1c — floating primary action + touch-density pass (P1 now code-complete).**
  `PageLayout.set_primary_action(widget)` docks a surface's Start/Stop bottom-RIGHT (the right-thumb arc),
  shown only on the rail/bottombar deck (inline in the surface on a full sidebar). `set_touch_density(pt)`
  applies a reversible `min-height` floor (`layout_profile.min_target_qss`) so a touch deck's controls are
  >=44px, driven from `_apply_shell_layout` off `profile.min_target_pt`. Apply-tested. P1 (deck chrome) is
  code-complete; final sign-off waits on a hardware walkthrough on the real 800x480 deck.
- **Spade v2 P1b — a real icon-over-label rail render (`PageLayout.set_nav_mode`).** The shell now renders the
  surface nav three ways from the P0 profile axis: the full labeled `sidebar`, a 64px icon-OVER-label `rail`
  (the 7" touch deck — a legible cell that keeps the label under the icon, replacing the old icon-only 44px
  collapse), and `bottombar` (phone, interim rail-rendered). `main_window._apply_shell_layout` drives it off
  `profile.nav_mode`; `set_collapsed` stays as a back-compat shim. Apply-tested across all three modes.
- **Spade v2 P1a — the app shell drives off `nav_mode`, not `is_compact`.** `main_window._apply_shell_layout`
  now collapses the sidebar to an icon rail whenever the nav chrome isn't a full sidebar and docks the terminal
  per `terminal_docked` — so a 7" touch deck (~800x480, which classifies as "regular") finally gets deck chrome
  instead of a desktop sidebar (the old `is_compact`-only gate missed it). Relayout debounces on `nav_mode`.
- **Whole-app timer perf verified complete + the regression lock broadened (Grand-Overhaul).** Audited all 19
  `QTimer`s in `ui/qt`: every always-on repeating refresh/poll timer already starts in `showEvent` and stops in
  `hideEvent` (lazy-armed, no hidden-tab firing), and the remaining timers are single-shot event-driven debouncers
  (cross_comm/network/targets) or scan-lifecycle-gated (wardrive-multi) — correct by design, not leaks. Extended
  `test_timer_visibility_gating` from 3 to 6 tabs (adds Operate/Nodes/Health) to lock the invariant against a
  future re-arm-in-`__init__` regression.
- **Software-OS tab reflows on a compact canvas — the last Wave-3 screen (GUI rebuild Wave-3, bespoke screens
  COMPLETE).** The OS-picker, target-USB, and action columns stacked three cards across a narrow deck; they now
  stack vertically on a compact window (horizontal otherwise). The destructive whole-disk OS write is
  unchanged — it stays gated by its existing pre-execution "Erase and flash?" confirm (default No), matching
  the owner's usable-by-default safety model (a pre-execution confirm, not a posture gate); a regression test
  now locks that the write cannot start unless the confirm is accepted. **With this, every one of the app's
  screens reflows to its window.**
- **Flock heatmap control rows stack on a compact canvas (GUI rebuild Wave-3, bespoke screens).** The three
  control strips — file (Load/Folder/Export/Import-OSM), live-scan (GPS/device/scan), and the eight map
  checkboxes/buttons (Reset view, street/world/online basemap, My location, Follow, Center, Unload) — packed
  into fixed horizontal rows that overflow a narrow deck; they now flip to a vertical stack on a compact window
  (horizontal otherwise). Size-driven and debounced; the map view, tile cache, and scan workers are untouched.
- **Wardrive tab's config cards go 2-up on a roomy window (GUI rebuild Wave-3, bespoke screens).** The Serial-
  ports and Output (WiGLE CSV) cards were stacked vertically; they now sit side-by-side (2-up) when there's
  width and stack on a compact deck, with the Start/Stop controls and the log staying full-width below.
  Size-driven and debounced; the capture worker, GPS routing, and CSV output are untouched.
- **Wi-Fi + BLE analyzer stat grids wrap on a compact canvas (GUI rebuild Wave-3, bespoke screens).** The shared
  Biscuit `StatGrid` built a fixed N-wide tile row that overflows a narrow deck; it now exposes `set_columns()`,
  and both analyzer tabs drive it from their layout profile (one shared fix, reused twice): the 6-wide Wi-Fi
  stat row and the 5-wide BLE row wrap to 3 columns on a regular window and 2 on a compact deck, full width when
  expanded. Size-driven and debounced; the analyzer models, graphs, and tables are untouched.
- **Cross-Comm tab's Event-Stream / Auto-Rules row stacks on a compact canvas (GUI rebuild Wave-3, bespoke
  screens).** The Live Event Stream and Auto-Routing Rules cards sat side-by-side in a fixed horizontal row that
  cramps on a narrow deck; they now flip to a vertical stack on a compact window (horizontal otherwise).
  Size-driven and debounced; the target pool, auto-router, and event/action wiring are untouched.
- **Health tab's gauge + detail rows stack on a compact canvas (GUI rebuild Wave-3, bespoke screens).** The four
  arc gauges (CPU/RAM/Disk/Battery) and their detail labels sat in fixed horizontal rows that cram four-across on
  a narrow deck; they now flip to a vertical stack on a compact window (horizontal otherwise). Size-driven and
  debounced; the health monitor, gauge painting, and device table are untouched.
- **Broadcast bar's button grid reflows with the window (GUI rebuild Wave-3, bespoke screens).** The Universal-
  broadcast grid used a magic `cols = 4` and fixed 64/48px button heights; it now flows into a `profile.columns`-
  wide grid (1 on a compact deck, 2/3 as it widens) and sizes every action button — and STOP ALL — from the
  hit-target floor, shrinking the base on a compact canvas but never below the touch target. Size-driven and
  debounced; the broadcast engine and per-device fan-out are untouched.
- **Touch mode drives the responsive layout — the touch paths are no longer dead code (GUI rebuild Wave-3).**
  Every tab's relayout hard-coded `touch=False`, so all the touch responsiveness Batch C built (bigger hit
  targets, the Nodes action row's 1-wide stack, the Crack panel stacking) never activated — even on a real
  touchscreen. A new shared `touch_mode.touch_active()` now drives it: a user override (a **Touch mode** setting,
  Auto / On / Off, in Settings ▸ Interface) layered over runtime detection (`QTouchDevice`). "Auto" detects a
  touch device; "On"/"Off" force it for a touchscreen deck where detection is unreliable. The override is applied
  at startup and persisted, and all ten `_relayout_*` sites plus the app shell read it. (Auto-detection is not
  yet validated on real touch hardware — "On" is the reliable manual path meanwhile.)
- **Status consolidated into the one shell — transient toasts + folded-in chrome, no second bottom bar (GUI
  rebuild Wave-3).** `PageLayout.toast(message, level, timeout)` is now the single home for the fleeting
  "action ran / failed" notices that used to scatter onto a duplicate `QMainWindow.statusBar()` — a transient
  slot distinct from the persistent device-truth slots (`set_status`) and count badges (`set_badge`), auto-
  clearing after a timeout and tinted by level (info/success/warning/error). The four `statusBar().showMessage`
  call sites (Targets + Network tabs) route through a new `MainWindow.toast()`, and the system-health line +
  Simple/Pro mode badge fold into the shell's top bar via `add_status_widget`, retiring the duplicate bottom
  status bar entirely.
- **Network graph rescales its node geometry with the window (GUI rebuild Wave-3, Batch C — screen 7/7; Batch
  C COMPLETE).** The network graph's node boxes and their text now scale by size class via the pure
  `network_layout` resolver (the one decider with screen-specific fields): node width 132/150/176, height floored
  to the touch target, and title/subtitle truncation tightening to 18/22/26 as the canvas shrinks — replacing the
  hard-coded `_NODE_W/_NODE_H` and `label[:22]`/`sub[:26]`. Auto-arrange now caps the target fan by the column
  count and drops targets below the device column on a compact canvas, and dense chrome demotes the toolbar hint.
  Size-driven and debounced; a size-class change repaints the graph (dragged positions preserved). **This wires
  the last of the seven Batch C screens — every tab now reflows to its window.**
- **Nodes action row reflows by density (GUI rebuild Wave-3, Batch C — screen 6/7).** The six-button node
  action row (Provision / Rotate / Deprovision / Attach / Detach / Refresh) now flows through a grid whose
  column count is density-driven via the pure `nodes_layout` resolver: 6-wide when roomy, but on a compact
  canvas it splits by input type — a 1-wide stack for touch, a 3×2 grid for pointer — and each button gains a
  real touch-target min-height. Size-driven and debounced; the node provisioning/attach/detach logic and the
  access-gate handling are untouched.
- **Crack Lab reflows into a controls / captures-and-log split on a desktop (GUI rebuild Wave-3, Batch C —
  screen 5/7).** The Crack Lab, previously one long vertical stack, now splits into a controls column (engine,
  capture/wordlist/BSSID pickers, run/stop) beside a captures-and-log column via a `QSplitter` — but ONLY on a
  true desktop: per the pure `crack_layout` resolver it keys off `is_expanded` (the 1024 breakpoint), so it stays
  a single vertical stack on both compact AND regular windows (a 1023px window stacks, 1024px splits) because the
  side-by-side panels need the width. Dense chrome caps the captures table so the controls stay reachable on a
  small deck, and the run/stop buttons get a real touch-target min-height. Size-driven and debounced; the crack
  pipeline, tool detection, and capture wiring are untouched.
- **Operate console reflows with the window size (GUI rebuild Wave-3, Batch C — screen 4/7).** The command
  grid's column count now tracks the window's size class via the pure `operate_layout` resolver (1/2/3 columns),
  replacing the hard-coded `grid.addWidget(btn, i // 3, i % 3)`; the device/firmware header stacks vertically on
  a compact canvas, dense chrome shrinks the activity log, and the grid + arm buttons finally get a real
  touch-target min-height (they had none). Size-driven and debounced on the size class; a built grid re-flows its
  columns in place when the class changes. Command classification, the offensive-TX arm gate, and send-path
  safety are untouched.
- **Settings tab cards reflow into a responsive 1/2/3-column grid (GUI rebuild Wave-3, Batch C — screen 3/7).**
  The nine settings cards, previously a single vertical stack, now flow into a one-, two-, or three-column grid
  keyed off the window's size class (compact/regular/expanded) via the pure `settings_layout` resolver; dense
  chrome (compact) tightens the grid spacing and demotes the long helper-text descriptions (never a functional
  control). Size-driven and debounced; the Simple/Pro depth toggle still hides the advanced cards, and the grid
  now re-flows to compact around them rather than leaving gaps. This introduces the multi-column grid path the
  later screens build on.
- **Macro tab reflows on a compact canvas (GUI rebuild Wave-3, Batch C — screen 2/7).** The left/right splitter
  (saved-macros list vs the editor) flips to a vertical stack on a cramped window, and the macro-list button row +
  the variable-substitution field row wrap so nothing clips off a narrow deck panel — via the pure `macro_layout`.
  Size-driven only, debounced; the recorder/playback logic is untouched.
- **Multi-Wardrive tab reflows on a compact canvas (GUI rebuild Wave-3, Batch C — first screen wired).** The Boards
  row and the GPS/output row (which carries the two 80px baud fields) now stack vertically on a cramped window and
  sit side-by-side when there's room, via the pure `wardrive_multi_layout`. Size-driven only, debounced on the size
  class; the capture logic in `MultiWardriveController` is untouched.
- **Seven more adaptive-layout deciders landed, pure + headless-tested (GUI rebuild Wave-3, Batch C groundwork).**
  Added `operate_layout`, `crack_layout`, `settings_layout`, `macro_layout`, `network_layout`, `nodes_layout`, and
  `wardrive_multi_layout` to the pure resolver — each a frozen dataclass drawing from one vocabulary (columns / stack /
  collapse_chrome / hit-target edge), so every operator screen becomes unit-testable against a window profile the same
  way Flash and Devices already are. Two deliberate quirks are pinned by tests: Crack Lab splits at the desktop width
  (1024), not the compact one (600), and the Nodes action row is density-driven (6 across when roomy, 1 on a compact
  touch panel, 2 on compact pointer). No widget is wired yet — these lock the contract before the per-screen changes.
- **Devices tab trims supplementary detail on a compact canvas (GUI rebuild Wave-3, Batch B).** The tab already
  reflowed its list/detail split; now it also honors the dense-chrome flag it was computing but ignoring — on a
  cramped window it hides the informational detail labels (capabilities, telemetry, airspace snapshot) to reclaim
  vertical room, while ALWAYS keeping the safety-critical arm/SAFE lamp, the detector-alert line, and the
  connection-health line. Size-driven only; independent of the Simple/Pro depth toggle, so the two never fight.
- **Flash tab stacks its whole body on a compact canvas, not just the top row (GUI rebuild Wave-3, Batch B).**
  The port/profile/actions row already reflowed to vertical on a cramped window; now the Log+Queue row and the
  Firmware-Vault row (status + its buttons) stack the same way, so nothing gets squeezed off a narrow deck panel.
  All three key off the same `layout_profile` size class; size-driven only, never the Simple/Pro depth choice.
- **Main window is now responsive (GUI rebuild Wave-3, Batch A).** The app-shell was wired but never
  reacted to the window size. It now folds the sidebar to an icon rail and hides the bottom terminal on a
  cramped canvas (a 35%-tall terminal wastes a tiny deck-panel window), restoring both when there's room.
  The breakpoint decision is the pure `layout_profile` size class (headless-unit-tested); the window only
  maps it to the shell collapse + terminal visibility. Size-driven only — it never touches the user's
  Simple/Pro depth choice, and it's debounced on the size class so it can't fight a manual sidebar toggle.
- **Safety over-gating precision — two more proven-passive ceases un-gated.** A self-audit found the Wave-2
  precision pass missed two verbs of the exact class it targeted: `stopsaeflood` (its name embeds "flood" →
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
  most of a large firmware's surface — with the Wave-2 additions a device like ghost_esp exposes ~135 no-arg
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
- **Vampire Deauther is now detected (CC-DEAUTHER-UNDETECTED-0724).** The AmebaD/BW16 (RTL8720DN) Vampire
  Deauther firmware — which CC flashes via the rtl8720 backend's "Vampire Deauther AmebaD bundle" — was
  unidentified on connect: its runtime banner `[Vampire Deauther Ready]` carries no Realtek/RTL marker, so
  neither the generic `bw16` signature nor any other matched it. Added a dedicated `vampire-deauther` firmware
  signature, HIL-grounded on the real banner (machine `extra`, COM38, 2026-07-28), checked before the generic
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
- **The app-shell status bar's device count + ARMED no longer go stale (GUI rebuild, Wave-10 Phase C).** The shell's
  device-truth status (link count + ARMED) was pushed only once, at binder construction — its target/capture badges
  are live via bus events, but nothing re-ran the device push when a board connected or disconnected, so the
  always-visible chrome kept showing the startup state. Added `PageLayoutBinder.refresh_devices()` (re-runs the device
  push) and call it from `_refresh_sidebar_devices()` — the app's existing device-change refresh point (poll +
  connect/disconnect), right next to the slice-E landing-summary refresh. 2 parity tests (refresh_devices re-pushes
  status; the device refresh point invokes it). Found while wiring slice E's landing summary; flagged, then fixed.

### Added
- **The Operate Home landing strip now shows the most recent capture (GUI rebuild, Wave-10 Phase C, slice E+).**
  Added a "Last capture: SSID (type)" readout sourced from the real
  capture store (`hub.captures.all()[-1]` — insertion order, so the most recent; SSID falls back to the BSSID when a
  beacon hasn't resolved the ESSID yet). It stays empty until a capture is logged (invents nothing), refreshes on the
  same bus/poll path as the rest of the strip, and is optional (`set_summary(..., last_capture="")`). Verified other
  grounded ideas were NOT added because they lack a real source: there is no active-task/operation state and no stored
  session start-time in the hub, so "active task" and "session duration" would be fabricated. 2 added parity tests
  (a real `CaptureRecord` added to the store surfaces on the strip; the label is empty by default). nrf/nfc domains
  remain honest "coming soon" placeholders — verified they have no grounded 2.4GHz/NFC object model yet (an nRF event
  stream exists but does not ingest to targets; NFC is action-mapped only), so no screen was manufactured.
- **The Operate Home landing gained a session state-line + metric strip (GUI rebuild, Wave-10 Phase C, slice E).**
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
- **The app-shell omnibar is fused with the command palette (GUI rebuild, Wave-10 Phase C, Phase D polish).** The
  design brief's omnibar was "command input fused with fuzzy search", but its `omnibar_submitted` signal wasn't wired
  to anything. Now submitting the omnibar opens the command palette pre-filtered to the typed text (top fuzzy match
  selected); the operator confirms with Enter. It deliberately does NOT auto-run the top match — some palette commands
  are consequential (Quit, Dead Man's Switch), so a stray keystroke can never fire one straight from the omnibar; the
  palette's confirmation step stays. New `CommandPalette.prime_query(query)` (pure: pre-fill + fuzzy-filter + select
  top, returns the match count) and `open_palette_with(query)` (prime + show). Parity-tested (omnibar submit routes the
  exact text into the palette; prime_query filters "connect" → "Connect to Device", empty shows all, no-match selects
  nothing runnable) without ever blocking on the modal dialog.
- **The flat tab strip is hidden — the app-shell sidebar is the sole nav (GUI rebuild, Wave-10 Phase C, slice C).**
  The visible template-break payoff: `_tabs.tabBar().hide()` removes the last piece of the old flat-tab veneer, so
  the collapsible app-shell sidebar (surfaces) + OperateHome's domain grid (radios) are now the navigation. The tabs
  still exist — the sidebar and command palette drive them via `setCurrentWidget`, and a loadout/mode change keeps the
  bar hidden (Qt persists a manual hide with `tabBarAutoHide` off; parity-tested across an `apply_loadout` round-trip).
  Detach loses its tab-bar affordances (double-click / context menu), so it stays reachable via the existing
  `Ctrl+Shift+D` shortcut, the `detach_current()` API, and a NEW "Detach Current Tab" command in the palette. Lands on
  the clean single-sidebar + single-chrome state slices B/D produced. The sidebar was folded and reconciled before hiding the tab bar.
- **The Operate Home tab holds OperateHome directly — nested frame reconciled (GUI rebuild, Wave-10 Phase C,
  slice D).** Slices 1–2 wrapped OperateHome in a per-tab `PageLayout` (`_home_frame`) to prove the frame + chrome
  worked in the app; slice A then made the single app-shell wrap the whole top area, so that per-tab frame's global
  chrome (status bar / posture / omnibar) + its duplicate domain-nav rail became redundant. Slice D removes the
  wrapper: the tab now holds the real `OperateHome`, and OperateHome's OWN domain grid (⇄ its domain-screen stack +
  the "← Domains" back button) stays as the Operate content nav — the radio axis of the two-level IA (shell sidebar =
  surfaces; grid = radios). Dropped `_home_frame` + `_home_binder` + the now-orphan `_on_home_nav`; repointed the
  loadout tuple, the default-landing view, and the tab-structure references to `_operate_home`. Parity-tested (the
  Operate Home tab IS OperateHome, no stray frame/binder, global chrome lives once on the app-shell, the domain grid
  still navigates). The tab bar is hidden after consolidating the sidebar and shared window controls.
- **The device-sidebar folded into the one app-shell sidebar (GUI rebuild, Wave-10 Phase C, slice B).** The top
  area previously had two left columns — the app-shell's nav sidebar AND the old device-sidebar (device list + scan)
  beside the tabs. The device-sidebar is now a child of the single app-shell sidebar (below the nav destinations), so
  there's one sidebar, not two — the clean single-sidebar state the tab-bar-hide slice needs to land on. Additive: the
  device list, its refresh, and its selection→Devices-tab wiring are unchanged (only the frame's parent moved); new
  `PageLayout.add_sidebar_widget`. Parity-tested (the device-sidebar is inside the app-shell, the device list still
  works). The sidebar holds the main views; radio controls stay inside Operate.
- **The app-shell sidebar now tracks the mode system + the current tab (GUI rebuild, Wave-10 Phase C, slice B').**
  The shell's top-level nav sidebar previously listed all seven surfaces regardless of the interface mode; now it
  mirrors the tab strip — a destination is shown only when its surface is actually present (the pro/simple loadout
  hides some), and the destination for the current tab is highlighted (wired to `_tabs.currentChanged` + refreshed
  after every `apply_loadout`). So the sidebar never offers a mode-hidden tool, and switching via the tab-bar keeps
  the sidebar in sync — a prerequisite for hiding the tab-bar (making the sidebar the sole nav) in the next slice.
  New `PageLayout.highlight_destination` (check without emitting) / `set_destination_visible`. Parity-tested.
- **The app now opens inside the shared shell (GUI rebuild, Wave-10 Phase C, slice A) — the real template-break
  begins.** A top-level `PageLayout` app-shell now wraps the whole top area (device-sidebar + tab widget) in the main
  window's splitter, so the global chrome — the persistent status bar (live device count + `ARMED`/`ARMING`), the
  gated posture toggle, and the omnibar — and a top-level nav **sidebar** frame the entire app, not just one tab. The
  sidebar carries a destination per surface (Flash / Connect / Operate / Operate Home / Survey / Analyze / Settings)
  wired to select that surface in the tabs; a `PageLayoutBinder` feeds the status bar + badges. Deliberately additive
  and dual-nav: the `_tabs` widget and every tool are untouched **inside** the shell, and the tab-bar stays visible
  this slice (hiding it — so the sidebar is the sole nav — is a later slice). Parity-tested (the shell is the splitter
  top, all 7 tabs present + reachable via both the tab-bar AND the shell sidebar). Full suite green; the mode system,
  tab detach, and splitter save/restore are unaffected.
- **The framed home gained a persistent domain-nav sidebar (GUI rebuild, Wave-10 Phase C, slice 2).** The shared
  shell's sidebar around the Operate Home surface now carries a Home destination plus one per radio/domain (Wi-Fi,
  BLE, Sub-GHz, 2.4 GHz, NFC, GPS, …), wired to the inner `OperateHome` — so the domains are reachable from a
  persistent rail that stays visible inside a domain screen, not only from the grid you have to return to. Additive:
  only the framed home's construction changes; the grid, every tab, and the mode system are untouched. Parity-tested
  (the nav rail drives `show_domain`/`show_home`).
- **The primary dual-axis home now lives inside the shared shell (GUI rebuild, Wave-10 Phase C, slice 1).** The
  Operate Home tab — the dual-axis domain instrument — is now wrapped in the `PageLayout` frame with a live
  `PageLayoutBinder`, so it carries the global chrome the whole rebuild rides on: the persistent status bar (live
  device count + `ARMED`/`ARMING` truth), the gated posture toggle, and the omnibar. Deliberately additive and
  minimal: only the Operate Home tab's backing widget changes (from the bare `OperateHome` to `PageLayout(OperateHome)`)
  — every other tab, the pro/simple mode system, tab detach, and the command palette are untouched. A parity test
  asserts all seven top-level tabs still construct, the tab is now a `PageLayout`, the inner `OperateHome` is
  preserved inside it, and main_window's tab-index references still resolve. Full re-parenting of the remaining tabs
  into the frame's sidebar is the next Phase-C slices.
- **PageLayout frame is now wired to live data (GUI rebuild, Wave-10 Phase B2/B3).** New `ui/qt/page_layout_binder.py`
  (`PageLayoutBinder`) is a thin additive adapter over the existing CrossCommHub: it subscribes to the bus's
  `target.*` / `capture.*` events and pushes live counts into the frame's sidebar count-badges, reflects connected-
  device truth into the status bar (device count + an `ARMED`/`ARMING` indicator from a device's offensive-TX
  arm_state), and completes the B1 posture boundary — a `posture_escalation_requested` from the frame is routed to a
  host-supplied authorizer that **defaults to DENY**, so the shell can never arm global Offense unless the host
  explicitly grants it. Reads the hub only, never mutates it; the frame stays app-agnostic and main_window is still
  untouched (Phase C wires it in). Offscreen-tested with a fake hub (badges update on bus events, ARMED status,
  deny-by-default + authorized-grant escalation, no-bus degradation).
- **Shared PageLayout frame (GUI rebuild, Wave-10 Phase B1) — the one shell every screen inherits.** The design
  brief's biggest anti-template move: every view structurally identical, only the content differs. New reusable
  `ui/qt/page_layout.py` provides that frame — a collapsible left icon sidebar (destinations with live count-badge
  slots), a persistent top status bar (device-truth slots: link/battery/SD/GPS/task/ARMED), a header posture
  toggle (Recon-Defense ↔ gated Offense — escalating to Offense is a real boundary: the click emits a
  `posture_escalation_requested` signal and does NOT flip; only the host's post-auth `set_posture` applies it, so one
  click can never silently arm Offense; de-escalating to Recon applies directly), an omnibar slot
  (command + fuzzy search), and a central content area. Signals (`destination_selected` / `posture_changed` /
  `omnibar_submitted`) let a host observe navigation without the frame knowing the app. Additive + standalone —
  main_window is untouched; wiring the badges/status/posture to the live hub is Phase B2/B3 and re-parenting the
  app into it (parity-tested) is Phase C. 9 offscreen-Qt structural tests.
- **Card identity (GUI rebuild, Wave-10 Phase A): a deterministic per-device identicon.** The rebuild's design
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
  The public display name + a Tracker & Drone Watch tab are held for slice 2 (advertised parser count unchanged).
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
- **Responsive tile grid + OPERATE HOME domain grid (adaptive GUI rebuild).** New `ResponsiveTileGrid`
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
- **Adaptive GUI rebuild (Wave 3) — the Devices tab now reflows with the window.** The device
  list / detail split (a horizontal `QSplitter`) turns vertical on a cramped canvas (phone-sized or
  a tiny floating window) and stays side-by-side on a roomy one, so the cyberdeck UI adapts from a
  ~480p touch panel to a 4K desktop. The decision is the pure, Qt-free `device_layout(profile)`
  resolver (unit-tested headless); the widget only maps it to `QSplitter.setOrientation`. Size-driven
  only — it never touches the user's Simple/Pro depth choice. Mirrors the Flash tab's Wave-3 wiring.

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

## [1.9.0-beta] — 2026-07-21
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
- **Fixed: the network graph's zoom and panning.** The Graph view no longer zooms into the void (its wheel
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
- **New: +8 LxveOS passive detectors in the CC command catalog.** Synced the CC bridge with LxveOS
  Phase-2's new CLI verbs — `blewardrive`, `pwnwatch`, `flipper`, `meta`, `skimmer`, `flock`, `surveil`,
  and `watch` — so the palette, `features` surface, and Operate command grid mirror the real device. All
  eight are passive detectors (no emitter), marked danger-free.
- **Fixed: LxveOS BLE adverts now reach the target pool / AutoRouter.** The `ble_found` routing branch
  read only `mac`; LxveOS keys its BLE address as `addr`, so those detections never became pool targets.
  It now accepts `mac` or `addr`, matching the analyzer's firmware-agnostic key handling.
- **Fixed: 'Detect board' no longer switches you off a firmware that already supports the panel.** Running
  CYD detection while a display-capable profile is selected (e.g. LxveOS, which supports the 3.5" and 2.8"
  CYDs) now keeps that profile and points you at the matching board, instead of silently jumping to Marauder
  and dropping your panel choice. Detection still steers to Marauder from a profile that can't flash a display.
- **Fixed: the firmware download cache is now keyed on the URL, not just the asset name.** Two releases that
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
- **Changed: the Devices tab's colors come from the shared theme palette.** The ~19 hardcoded hex colors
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

## [1.8.0] — 2026-07-15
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

## [1.7.2] — 2026-07-12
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

## [1.7.1] — 2026-07-12
Patch release: two fixes for regressions found during live 1.7.0 QA. No feature changes.
- **Fixed: the Devices-tab Connect/Disconnect buttons did nothing.** The buttons act on the selected device,
  but the list never auto-selected a row after a scan — so the active port stayed empty and clicking
  Connect/Disconnect silently no-opped. The list now auto-selects the first device when nothing is active,
  so the buttons work immediately after a scan (a device you've explicitly picked is still respected).
- **Fixed: the Network graph went stale after reflashing a board.** The graph only refreshed on target
  (scan-result) events and never on device changes, so a reflash (disconnect → reconnect, often re-detected
  with new firmware) left it frozen. It now also refreshes when the connected-device set changes, so it
  self-heals across a reflash — while still preserving any layout you dragged.

## [1.7.0] — 2026-07-11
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

### Not everything in 1.7 is 100% yet — and that's on purpose
The core is solid and the suite is green (2107 passing), so 1.7.0 ships now. A few things are still being sharpened and
land in follow-up releases — we'd rather ship the working core and keep rolling out improvements than sit on it:
- **The Flock offline map** rides along behind a "work in progress" banner. The scanning → Targets → network-graph flow
  is done; the map's polish is what's next.
- **Native cracking covers WPA/WPA2-PSK.** WPA3/SAE (and the AES-CMAC handshakes) route to hashcat for now — native
  support arrives once the test vectors are locked down. Nothing is silently mis-verified: an unsupported handshake says so.
- **Stopping a bundled external tool** (aircrack-ng / hashcat) ends the run but can let the tool finish its current chunk;
  the native engine — the default — stops instantly. Tightening the external-tool stop is on the list.
- **The one-click bundled-aircrack install** is checksum-verified but hasn't had a fresh-machine end-to-end pass yet. You
  never need it — native cracking is built in — and that path gets its real-machine pass next.

More lands as it's ready.

## [1.7.0-beta] — 2026-07-09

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

## [1.6.9] — 2026-07-08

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

## [1.6.8] — 2026-07-08

A reliability patch for the one-click in-app updater. "Download & install" verified the new build but often came back on
the old version because the app didn't fully exit for the swap helper; it now installs and relaunches as intended.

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

## [1.6.7] — 2026-07-08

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

## [1.6.6] — 2026-07-08

A performance + quality patch driven by hands-on use of the v1.6.5 Flock map. With a large camera set the map now
stays smooth, frees its memory when you leave the tab, and scroll-to-zoom works again — plus a command-line check for
firmware updates. (The one-click in-app updater — download & install a new release in place, keeping your data — is
already built; this is the first release you can update *to* with it.)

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

## [1.6.5] — 2026-07-08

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
- **You're no longer trapped on the Connect ▸ Devices tab.** With a device selected, the 3-second sidebar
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

## [1.6.4] — 2026-07-07

A ten-round exhaustive adversarial debug and hardening pass on top of the 1.6.1–1.6.3 security reviews. Where
those reviews swept the security surface, these rounds went over the whole tool one failure class at a time —
round 1 correctness, round 2 silent failures, round 3 concurrency and resource handling, round 4 security,
round 5 integration wiring, round 6 the flash/serial path, round 7 edge cases and junk input, round 8
state-persistence durability, round 9 honest functionality (every advertised control actually does something),
and round 10 test quality — and folded in a hardware-validated CYD connect fix and a single canonical Flock data
folder. Every fix is guarded by a test. No firmware changes; no breaking changes to profiles or the CLI.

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

## [1.6.3] — 2026-07-06

Four more adversarial review passes after 1.6.2 (six in total), each verifying the last. They closed a few
more security/safety gaps — including two that *completed* fixes shipped in 1.6.2 and one regression the
convergence checks caught before it could ship. No firmware changes; no breaking changes.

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

## [1.6.2] — 2026-07-06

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

## [1.6.1] — 2026-07-06

A stability, correctness, and privacy release. Real flashing bugs surfaced by hardware testing and a full
adversarial code review of the app, plus two PII fixes in the bug reporter.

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

## [1.6.0] — 2026-07-05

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

## [1.6.0-beta.1] — 2026-07-05

First public preview of the 1.6.0 line. More is landing before the full 1.6.0 — a live Flock driving
map, multi-device wardriving, recommended-hardware guidance, and the wireless relay/node firmware. This
beta ships the pieces that are done and tested.

### Added
- **Parrot OS** in the Software-OS flasher — the version is auto-resolved from the official ISO index with
  SHA-256 + OpenPGP verification and a pinned offline fallback. The OS flasher now covers Kali, Tails, Parrot, and Arch.
- **Supported-boards tooltip** on the Firmware tab — hover a firmware to see the boards and chips it targets.
- **Board-compatibility hint** — a firmware is tinted green or red against the connected board's chip. It's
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

## [1.5.1] — 2026-07-03

Ships the accumulated work since 1.5.0.

### Security
- Web remote is covered by the persistent brute-force lockout (SEC-A1); the access-gate failure counter is a lost-update-safe read-modify-write (SEC-A2).
- The access gate fails CLOSED on a corrupt config instead of open (SEC-C2); an enabled secure container is never silently downgraded to plaintext (SEC-B1); its key is minted once, not re-minted on status/read (SEC-B2).
- The ACL is granted by the process token SID, not a spoofable env name (SEC-D1); a generated web password is kept out of logs, a tampered vault fails cleanly, and ACL-harden failures are loud. Corrected an audit-trail tamper-evidence over-claim (SEC-C1).

### Added
- **In-app auto-updater** — a silent startup check against GitHub Releases, prompt-to-update with a "don't show again" option (re-prompting when two or more versions behind), graceful offline handling, and a Help-menu / command-palette "Check for Updates".
- **Three firmware profiles** (29 total): ESP8266 as a first-class chip + `esp8266_deauther`, M5Stick NEMO, and RogueMaster Flipper CFW.
- **`nrf_dfu`** flash backend (Nordic nRF52 DFU `.zip`).
- Per-device capability map, a connect-time firmware health probe (CC-7), and firmware autodetect from the handshake reply.

### Changed
- **Grouped tab UI:** the tab strip folds into six top-level surfaces — Flash (Firmware + Software-OS), Connect (Devices + Health), Operate (Targets + Broadcast + Macros + Wardrive), Network (graph + Cross-Comm), Settings — and How-To moves into the Help menu (CC-6).
- Cross-comm hardening: a `CrossCommHub` spine with driver-type dispatch, a Meshtastic Stream-API frame codec, and a binary serial write path.
- Release CI publishes one consolidated `SHA256SUMS.txt` and runs a VirusTotal scan on every release.

### Fixed
- Flash/serial robustness: kill the flash child on Ctrl-C and don't reuse a corrupt cached zip; serialize per-port connection builds (no concurrent-open leak); frame serial lines on CR/CRLF/LF (CR-only firmware was never framed); a loud error on an undetected flash size instead of a silent 4 MB truncation; fail loud instead of flashing a dead board or claiming an unrun verify; hardened the Windows raw-disk write path; robust reconnect + firmware probe; honor a pinned firmware version.
- The esptool version guard now flags 4.0–4.6 (the pin is >=4.7); benign RTL8720 "sync" chatter no longer reads as a flash failure.

## [1.5.0] — 2026-07-01

### Fixed
- **Access gate (data-loss).** A key-only gate under the default policy no longer burns every unlock attempt instantly (which tripped the lockout and any opt-in duress vault-wipe on a normal boot); and an exclusive policy whose factor isn’t configured is now rejected (no self-lockout).
- **Flashing.** Flipper (Momentum/Unleashed) flashes the real downloaded package instead of launching a bare qFlipper and reporting false success; backup detects the real flash size instead of truncating >4 MB boards; the batch flasher enforces the SHA-256 pin; the ESP32-C5 2nd-stage bootloader offset is 0x2000 via an esptool-faithful SSOT helper.
- **Safety.** Network-tab device-node commands are gated + no longer send unfilled `<…>` templates raw; BlueJammer control-map loader defaults `validated=False` (an unmarked map can’t send frames); RF-transmit commands (Tesla opener, SubGHz tx) now hit the lab-only confirmation.
- **Cross-device.** MAC-keyed target scan index is refreshed on re-observation (index actions stop firing at the wrong AP); the AutoRouter cooldown is atomic + bounded; the Dead-Man-Switch auto-auth reply goes to the device that emitted the prompt; per-device line terminator is re-stamped on send; on_line/ingest callbacks no longer stack on reconnect (both serial UIs); `TargetIngestor.attach` is idempotent; a device serial ERROR now reflects into `Device.connected`; targets-tab actions resolve against the pooled target.
- **Integrity.** Settings Save no longer wipes interface mode + loadout; the audit trail survives a torn JSONL line instead of disabling all persistence; Flipper SubGHz captures keep their protocol + key; the Dead-Man-Switch provisioner fails loud on an unknown flash_size instead of silently baking the 4 MB layout; the app version is single-sourced (`src/__init__` re-exports `src/version`).

### Changed
- **LxveAce violet identity theme.** The interactive/brand accent is now LxveAce violet (`#a371f7`), retiring the generic acid-green across all four front-ends (Qt/Tk/TUI/Web); functional green is kept for connected/online status and live serial output. Guarded by `test_no_acid_green`.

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
  Flipper's RPC can be a true mirror (a later phase). `src/ui/qt/device_view.py`; +12 tests. (Plan P2/P3.)
- **Detachable / pop-out tabs.** Any tab can pop out into its own resizable, top-level window — drag it to a
  second monitor, resize it freely — and re-dock seamlessly back onto the tab strip. Detach via the tab-strip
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
- **Published checksums.** The release workflow now emits a `.sha256` next to each binary (Windows/Linux/macOS)
  so downloads are verifiable.
- **Trust guide.** New `docs/WINDOWS-SECURITY.md` explains the SmartScreen "unrecognized app" prompt (and how
  to *More info → Run anyway*), why an unsigned PyInstaller build draws AV false positives, and three ways to
  verify the download yourself (SHA-256, VirusTotal, build from source). Code-signing remains the cert-gated
  follow-up that retires the prompt for good.

## [1.4.0] — 2026-06-29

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

## [1.3.3] — 2026-06-29

### Added
- **Animated startup for the PyQt5 desktop.** A frameless animated loading screen (logo + indeterminate
  progress sweep + status text) now appears while the dashboard builds, then cross-fades to the main
  window. Motion follows the project's motion-design tokens (fade-in OutQuart ~320ms, linear looping
  progress, fade-out OutCubic ~260ms). Honors reduced-motion (`interface.reduced_motion` /
  `CC_REDUCED_MOTION`). Reserved for the full GUI only — the lightweight Tk/TUI/web UIs are unanimated.

## [1.3.2] — 2026-06-29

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

## [1.3.1] — 2026-06-29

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

## [1.3.0] — 2026-06-29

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

## [1.2.1] — 2026-06-27

### Added
- **In-app access-gate setup.** The admin password / physical USB key / unlock policy can now be
  configured from the GUI — **Settings → "Access Gate (Security)" → "Set up access gate…"** — not just
  the CLI. Backed by the same salted-scrypt verifiers + gate-keyed encrypted vault; changes apply on
  the next launch. Verified end-to-end (set/clear password, policy change, vault provisioned and
  ciphertext-at-rest, wrong password rejected).

## [1.2.0] — 2026-06-27

Major feature + reliability release.

### Fixed
- **Windows one-click `.exe` launched to a silent crash.** CI never bundled the Qt QSS theme and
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
- **How-To tab** — an in-app guide covering every tab/feature; tooltips across the new UI.
- A weekly CI job that refreshes the bundled OS catalog versions/checksums.

### Internal
- New test suites for the OS catalog (14), wardriving (8), and the new Qt tabs; full suite green.

## [1.1.0] — 2026-06-12

A large feature + hardening release. Every change below was validated against the test suite
(green) and, where noted, on real hardware. New capabilities are backward-compatible.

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

### Security (full audit — all 10 findings closed)
- **H-1** Pin + verify the SHA-256 of the BW16/RTL8720 firmware bundle before flashing.
- **H-2** Never silently serve LAN traffic on the Werkzeug dev server — require a reverse proxy or
  an explicit `CC_WEB_ALLOW_DEV_SERVER=1` opt-in for a non-local bind.
- **M-1** `subscribe_serial` is idempotent + rate-limited and `remove_line_callback` was added,
  killing a callback-leak / serial-emit amplification DoS.
- **M-2** The firmware vault's GitHub *API* GETs now go through the same SSRF allowlist (manual
  redirect re-validation) as the binary download path.
- **M-3** Session + CSRF token are rotated on successful login (session-fixation defense).
- **M-4** `install_rayhunter` validates `admin_ip` as a literal IP before it reaches argv / a URL.
- **L-1** Explicit owner+SYSTEM **NTFS ACLs** on `~/.cyber-controller` and the web secret key /
  encrypted vault / settings (POSIX `0600` is a no-op on Windows).
- **L-2** The hash-chained **audit trail is now durable** — append-only, owner-only, loaded and
  verified on startup; the web remote warns if it has no audit sink.
- **L-3** Removed the misleading no-op password "zeroization" in the dead-man auth relay.
- **L-4** Strict **CSP nonce** for `script-src` (dropped `'unsafe-inline'`); all inline scripts are
  nonce-tagged and former inline `on*=` handlers moved to `addEventListener`.

### Changed / Performance
- UI perf (no visual or behavior change): HealthTab reads the cached system-health snapshot instead
  of a 100 ms GUI-thread `psutil` block; per-class memoization of protocol command lists; bounded
  terminal/log memory via `maximumBlockCount`.
- Bruce firmware repo updated to the canonical **BruceDevices/firmware** (formerly `pr3y/Bruce`).
- Firmware profile count corrected to the verified **19**.

## [1.0.0] — 2026-06-11

First official release: flash-core overhaul, web remote + security baseline, and the initial
firmware/profile set.

[Unreleased]: https://github.com/LxveAce/cyber-controller/compare/v2.0.0-beta...HEAD
[2.0.0-beta]: https://github.com/LxveAce/cyber-controller/releases/tag/v2.0.0-beta
[1.1.0]: https://github.com/LxveAce/cyber-controller/releases/tag/v1.1.0
[1.0.0]: https://github.com/LxveAce/cyber-controller/releases/tag/v1.0.0
