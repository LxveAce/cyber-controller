# Cyber Controller — How-To

Cyber Controller is an all-in-one controller, flasher, logger, and pentest GUI for ESP32 security
gear and cyberdecks. No account is required. Firmware and OS downloads need internet; the bundled
catalogs contain definitions and download links, not an image library. Offline OS flashing needs a
compatible local image and any verification files needed for it. **Lawful, owner-authorized use only.**

Hover any button or field to see a tooltip explaining what it does. The tabs across the top are:

## Flash (firmware)
Write firmware to a connected board (ESP32 Marauder, GhostESP, Bruce, etc.).
1. Plug in the board; pick its **Port** (Refresh re-scans).
2. Pick a **Firmware Profile**, and the build for your board where the firmware has more than one.
   A board with a screen (CYD/M5/…) needs the build made for that screen. If you pick none, the app
   reads the chip from the board and takes the only build there is for it. Where there are several
   it stops before it writes anything and asks you to choose.
3. **Flash**. The current dashboard resolves the configured upstream source and downloads the image.
   The last line reads **Flashed and verified** when esptool confirmed everything it wrote.
4. Optional **Dead Man's Switch**: enable it to weave the anti-forensic wipe into the flash (a setup
   dialog opens first).

**Offline Vault:** the download/cache controls are not connected to the current single-window
interface yet. The legacy Vault supports selected merged images; it cannot cache firmware that needs
separate bootloader, partition and application files. Setting a Vault directory does not enable
offline flashing in the dashboard.

## Software OS (flash an OS to USB)
Write a bootable operating system to a **USB stick** (separate from board firmware) using the CLI.

1. Run `cyber-controller --list-os` to see the catalog, then choose an ID for `--flash-os <id>` —
   **Tails**, **Kali**, **Parrot** or **Arch**, for example.
2. By default, the app tries to resolve the current version online. `--offline` uses the saved
   catalog version instead; it **does not disable image downloads**. The old Software tab calls this
   “Use bundled version (offline),” but only the version metadata is bundled.
3. For a local image, pass `--os-image <path>` and, where applicable, `--os-sig <path>` for its detached
   signature. The image must match the selected catalog entry/version. Without a local image, the
   app still needs to download it.
4. Pick the **target USB** when prompted (only removable drives are listed). Confirm the target
   carefully: the whole drive is erased.
5. Review the verification output. Depending on the available files and keys, the app may verify a
   signature, verify only a checksum, or report the image as unverified. Check the image against its
   official source before starting; a checksum match alone is not signature verification.

## Devices
Connect to and control attached radios/boards: open a serial console, send commands, and watch live
output. Targets discovered here are shared across the app via the Target Pool.

## BlueJammer-V2 (lab-only — illegal to operate)
When a **BlueJammer-V2** is the active firmware, the Devices tab shows a dedicated control/STOP panel.
**Operating an RF jammer is illegal** outside an authorized RF-shielded enclosure (47 U.S.C. §333) — Cyber
Controller's job is **flash + STOP/containment**, and it ships **no jammer control frames**.
- **STOP (set Idle)** — always available, ungated. You can also stop by cutting power or via the device's web UI.
- **Arming** (Bluetooth / BLE / WiFi / RC-Drone) is **inert scaffolding**: gated behind an RF-shielded-enclosure
  attestation and disabled until you **Load control map…** — a control map captured from your *own* device. The
  app supplies none and refuses to transmit without one (fail-safe).
- **Open control web UI** launches the device's own UI at `http://192.168.1.1` (its real control surface).
Full how-it-works/setup and the defensive **jammer-detection** guide are in the Cyber Controller hardware guides.

## Wardrive (lawful, owner-authorized)
GPS-tagged Wi-Fi survey exported as **WiGLE CSV** (upload at wigle.net). It passively logs broadcast
beacon metadata + your GPS position — it does **not** deauth or capture traffic.
1. Pick the **ESP32 (Marauder)** serial port and, if you have one, the **GPS (NMEA)** port.
2. Choose the output **WiGLE CSV** path.
3. **Start wardrive**. Rows are written only while there is a valid GPS fix (status shows the fix +
   AP count). **Stop** when done.

## Recon (networks you own or are authorized to test)
Scans of hosts and ports, and what a board hears over the air. Each one is kept until you delete it.
- **Scan**: enter the targets (an address, a range such as `192.168.1.0/24`, or a name) and pick the
  engine. With Nmap installed, the engine is your own Nmap with the options you type. Without it, a
  built-in scanner does TCP connect scans and service detection. A scan that is labelled intrusive or
  disruptive asks before it runs. Cyber Controller does not include Nmap.
- **Listen**: a connected board that runs ESP32 Marauder is offered as an engine. Pick it, choose
  Wi-Fi or Bluetooth, and press **Listen**. It runs until you press **Stop listening**, or for the
  number of seconds you set. The Wi-Fi survey only receives. The Bluetooth scan on this firmware
  sends scan requests to the devices it hears, and the page says so before it starts. A Marauder
  build with no screen prints its Bluetooth rows only when the scan stops, so they all appear then.
- **Scan with the board**: a board that has joined a network (`join -a <number> -p <password>` in
  the Console) can scan that network. Pick the board, then the job: a ping sweep, an ARP sweep, one
  service's port on every address, or every port of one address the board has found. What answers
  is listed as hosts and open ports. A board says what answered and nothing else: an address or a
  port that is not listed was not found, which is not the same as down or closed. The board does
  not say when a sweep is finished. A sweep runs until you press **Stop sweep** or for the seconds
  you set. An ARP sweep with no length is the one the app stops by itself, after twice the time the
  firmware's own waits take for the subnet. Every port of one address can take hours and shows how
  far the board is.
- **Results**: a scan has Hosts, Services, Host, Output and Compare. A survey has Sightings and
  Output. Export as JSON or CSV, and an Nmap scan also as its XML. **Import Nmap XML** keeps a file
  from another machine beside your own scans.
- **Inventory**: the hosts of every kept scan and what every survey heard, in one view. A host and a
  sighting with the same hardware address are shown as linked. The link is marked as inferred: an
  address can be random, shared or copied.
- **More**: the Recon guide (`docs/RECON.md` in the repository) goes through each engine, says how
  to read what a board reports, and has a table of what each engine does beside Nmap.

## Targets / Broadcast / Cross-Comm
- **Targets**: the shared, de-duplicated list of everything discovered; run actions against a target.
- **Broadcast**: fire one action across every connected radio at once.
- **Cross-Comm**: the event bus + auto-routing rules tying devices and tabs together.

## Health / Macros / Settings
- **Health**: resource + connection monitoring.
- **Macros** (Operate, Macros): write, record, edit and replay command sequences. A step can wait before it is sent and can check the board's reply. Write `{{NAME}}` in a command to be asked for a value each time the macro runs.
- **Settings**: persisted preferences.

## Activity log
The app keeps a log of what was done with it: sign-ins, connections, flashes, the commands sent to
boards, and changes to the settings and the access gate. Settings, Activity Log shows where the file
is, how large it is and its last 200 records, newest first. A password in a command is left out of it.
A log that an earlier version wrote still holds what that version recorded, and the card says so.
The log is not encrypted. Check the chain says whether a record was damaged or removed. Clear the log
empties it and leaves one record that says so. Clearing works only at this computer, and a gate that
is set asks for its password, its key or its recovery code first.

## Access gate & encrypted vault
If you set an admin password and/or a physical USB key, Cyber Controller is gated at launch: it stays
locked (and its vault data stays encrypted at rest) until the password and/or key is provided. There is
no "boot sequence" path around the gate — the app refuses to proceed unless the factor(s) are present.
Manage it in Settings, Access Gate, at this computer. The same from the command line:
`--gate-status`, `--set-admin-password`, `--create-physical-key --key-drive <dev>`,
`--gate-policy {both|either|password|key}`, `--clear-gate`.

A key goes in the top folder of a removable drive. On Windows it can also go on a drive that reports
as fixed, which an external SSD and many large sticks do, as long as it is not the drive that Windows
or the app's data is on. The lists mark such a drive as "reports as built in". On a drive that stays
in the computer the key is always there and proves nothing, so use one that you take with you.

Make a recovery code with `--new-recovery-code` and write it down. Typed where the password is asked
for, it opens the app when the password is forgotten or the key is lost. `--remove-recovery-code` takes
it away again. If the gate's settings file is damaged, `--recover-gate` rebuilds it from the password,
the key or the recovery code.

With both a password and a key, the policy `both` means the two together open the app and the
encrypted vault, and a recovery code, if you made one, is the one other way in. Without a recovery
code, losing either the password or the key loses everything in the vault for good. So the app tells
you that, and makes the vault need both only once a recovery code has been made, typed back and
seen to open it. No yes stands in for the code: make one first. A vault from an earlier version
still opens with either factor alone until it is changed over: at the next unlock with the password
and the key once a recovery code is confirmed, or when you choose `both` again (`--gate-policy both`,
or Apply in Settings) after that. `--gate-status`, the Settings card and the unlock prompt say which
it is, and an unlock at a console asks for the code at every start until it is done. A copy of the
vault's files made before then still opens with one factor. A recovery code counts as the way out
only once it has opened this vault: confirm it when you make it, or unlock with it once. A policy
that asks for the password alone or the key alone keeps the other factor's way into the vault until
you have such a code, or are told what removing it costs and answer yes. A new password then needs the key in its drive, and a new key needs the
current password. If the password is forgotten and the key is lost, unlock with the recovery code and
run `--set-admin-password`, or use Set it as the only thing asked in Settings: the new password
becomes the one thing the app asks for. For a
damaged settings file, `--recover-gate` needs the password and the key together, or the code.

`--clear-gate` removes the gate and keeps what the vault holds. The app then starts without asking, and
the vault's data is protected only by the file permissions of your account until you set a password or
make a key again.

### Duress wipe
In Settings, Access Gate you can set a number of wrong secrets in a row after which the app destroys
its own keys: the encrypted vault, the gate's settings and the secure container. It is off unless you
turn it on, the number is 3 or more, and you type it twice. The card lists what goes and what stays.
Only a wrong password, a wrong recovery code or another gate's key counts. A stick that is not in
does not.

After a wipe the app does not start. It says what happened, and `--reset-after-wipe` starts it fresh
with no gate and no vault. The packaged app asks the same in a box. Nothing that was protected can be
recovered, so keep a backup of the data folder somewhere else if you turn this on.

## Command-line quick reference
- `--list-os` / `--flash-os <id>` — list/flash OSes to USB (`--os-image`, `--os-sig`, `--target`, `--offline`, `--yes`).
- `--flash-tails` — flash Tails specifically (`--tails-image`, `--tails-sha256`, `--tails-sig`).
- `--deadman-setup` — Dead Man's Switch setup.
- Gate flags above.

## Staying current + offline
Profiles that track upstream releases and the OS resolver can check versions online. Pinned firmware
profiles stay on their configured build until the profile changes. A weekly repository job proposes
updated **OS catalog metadata** on a separate branch; it still needs to be merged and shipped in an
app update before installed copies receive it.

A version check does not download an offline image library. Firmware Vault update checks cover
profiles already cached, not the whole catalog. Prepare compatible local images and verification
files before going offline, and check that the interface you use supports that local-image path.
