# Security policy

Cyber Controller drives real RF-attack, flashing, and anti-forensic hardware. It is built for
authorized security testing, education, and CTF use only (see the
[disclaimer](https://esp32marauder.com/disclaimer.html)). See also the [project disclaimer](DISCLAIMER.md).

## Reporting a vulnerability

Email **lxveace@proton.me** with the details and steps to reproduce the problem.
I'll confirm that I received your report. Keep security issues private and coordinate disclosure with me.

## Hardening summary

### Browser access

The web server binds to `127.0.0.1` by default. Direct LAN access requires both `CC_WEB_ALLOW_LAN=1` and `CC_WEB_ALLOW_DEV_SERVER=1`. The built-in server can run without encryption. Use HTTPS on trusted networks only. See [mobile access](docs/MOBILE-REMOTE.md) for certificate settings and the limits of a proxy.

- The app verifies a salted scrypt password hash with a constant-time comparison. The saved login takes precedence over environment credentials. Otherwise the app generates a password for the run if `CC_WEB_PASS` is absent. A generated password can appear in the console. Remote Access reveals it only to an authenticated local request on a loopback-only server.
- A password change or reset at `/api/web-password` requires a local request and the current password. A wrong password counts toward the web lockout. Successful changes invalidate other sessions and disconnect open sockets. The acting browser keeps its session. Reset clears the saved login for the next start.
- Signing out ends that sign-in in every tab and for any copy of its cookie, and closes its sockets. A request that is already running finishes, and so does work it started. The window the app opens itself has no sign-out: close the app.
- The local browser sign-in link works once, expires 60 seconds after issue and may be visible to anyone who can read the browser opener’s command arguments.
- The web app uses a signed session cookie with `HttpOnly` and `SameSite=Strict`. The server checks CSRF tokens on protected writes and at socket connection. Serial subscriptions and commands recheck the session and target device. Sign-in, command and flash requests have rate limits.
- The server limits request sizes, sets a Content Security Policy and uses an origin list. Do not configure wildcard origins. Set `CC_WEB_COOKIE_SECURE=1` behind a TLS terminator. Treat network names, device output and imported files as untrusted text. Even a correctly displayed name can look like an instruction or a board reply.
- A signed-in network session can operate equipment and read sensitive records. Use this computer for backup and restore, SD and OS writes, UF2 drive selection, local firmware uploads, custom Recon commands, original XML exports and viewing recovered keys. The optional host shell runs general commands on this computer. It is off by default.
- Upload keys, account checks, file previews and new queue entries require a local-only server and a local request. This restriction does not cover every way to send data. An authenticated network client can request a retry or submit a qualifying WiGLE CSV via `/api/wardrive/upload`. Inspect locations and identifiers before sharing.
- The home-screen service worker caches selected public files only. The application supplies its own Socket.IO script. A connection to the running server is still required.

### Firmware and updates

The firmware downloader restricts GitHub hosts and redirects, checks paths and limits download sizes. It rejects a mismatch when a profile supplies a SHA-256 pin. Some releases have no pin. A matching image header cannot authenticate the publisher. The bundle writer checks each required hash, stages files privately and checks the copies before writing. A single tool invocation can still leave a partial write.

The Windows single-file app can download an offered stable update at your request. It checks the executable and release SHA-256 before a separate restart confirmation. Only its own window offers installation and return to one identified previous program. Check the version after restart. Going back does not restore data files. An older program may not read a newer vault.

A flash, restore, erase or panel detection probe can destroy data. Check the board if a result is uncertain. STOP ALL cannot guarantee that a transmitter stopped. A disconnected, locked or unidentified device may receive no command. Check the equipment directly.

### Encryption and secrets (`src/security/`)
- Secure storage requires `cryptography` and uses AES-256-GCM. Password-based protection uses scrypt. There is no unauthenticated XOR fallback.
- The app restricts gate files to the account on Unix and the account and SYSTEM on Windows. Protect copies and exports separately.

### Access gate and stored data (`src/security/access_gate.py`, `vault.py`, `secure_store.py`)
- The optional access gate checks a password, a physical USB key or both before starting devices
  in an interactive session. Denial or cancellation stops startup. A vault without its gate settings
  also prevents startup. Removing the settings cannot unlock the data.
- Before changing a configured gate, you must pass the existing gate. The vault keeps its data
  encrypted on disk. An unlock opens the vault for the session.
- Changing the gate from inside the app: the routes under `/api/gate/` are refused unless the
  app is open to this computer alone and the request was made here: from this computer's loopback
  address, with a Host header of its own that is `localhost` or a loopback address, and with none of
  `X-Forwarded-For`, `X-Forwarded-Host`, `X-Real-IP` or `Forwarded`. A Host that names anything
  else, a missing or empty Host, and any of those headers, even empty, are refused. While a trusted
  proxy is set (`CC_WEB_TRUSTED_PROXIES`), every route kept for this computer refuses every request,
  at this computer too. Two cases cannot be told from a request made here: a relay on this computer
  that writes a loopback name as the Host and adds no forwarded header, and a browser on another
  computer that reaches its own `localhost` through a forwarded port, such as an SSH tunnel. A
  program that is not a browser can write any Host. Of the routes that read, set, change or remove
  the gate, a signed-in device on the network whose request reaches the app under that device's own
  address, or under a name that is not `localhost` or a loopback address, reads the gate's state and
  nothing more: a request that would set, change or remove the gate is refused before any proof is
  asked and before any count of failures changes. The activity log, which a signed-in device can
  read, records each failed proof at the gate with its count of failures.
  A gate that is set is asked again before a change: the password, the key in its drive or the recovery
  code. A wrong answer there counts toward the lockout and not toward the duress wipe, because the
  session is already open.
- Where a key is looked for: in the top folder of every removable drive. On Windows also of
  every drive that reports as fixed and is not on the same volume as Windows, the gate's settings or
  the vault. An external SSD reports as fixed, and so do many large sticks, so the app cannot tell
  such a drive from one that stays in the computer. A key on a drive that stays in is always
  present: under the policies `key` and `either` the app then opens for whoever starts it, and under
  `both` the password is all that is asked. Every list of drives marks a drive that reports as
  fixed, and `--gate-status` says where the present key is. Nothing is remembered about where a key
  was made, so a drive that comes back under another letter is still found. The key file is read by
  its fixed name and checked against the gate's verifier, so a file that someone else puts on a
  drive is not a key. Nothing else on a drive is read.
- Brute-force hardening: failed unlocks increment a counter persisted in the ACL'd gate state
  (survives restart) with an exponential-backoff lockout window. Password comparison is constant-time.
  The web sign-in keeps a count of its own in a file beside it, with the same back-off, so failed web
  sign-ins from the network do not lock the unlock at the machine, and the other way round.
  While that window runs, a signed-in session of a running app starts nothing and is shown nothing on
  the older pages and their addresses, from this computer or another one: the answer is HTTP 423 with
  the time left. A gate file that is damaged or cannot be read does the same, until it can be read or
  the gate is recovered when the app starts. The workspace allows what it allows a viewer. Whatever stops, disconnects or closes
  still works and is asked for no password. A drive that is stopped then keeps its files: a discard
  removes none, and none is sent. What was running goes on. No page is told of a new target. An open
  page keeps getting the lines of a board it follows, and every signed-in page is still told of a
  board that came or went, a mesh message, and a crack or a macro that ended.
- Recovery code (optional): a code made on request and shown once, for a forgotten password or a
  lost key. Typed at the unlock prompt it passes the gate whatever the policy, and it opens the vault.
  It is 130 random bits. The app keeps a salted scrypt verifier of it and a vault keyslot wrapped by it,
  so it cannot be read back from the disk. It is a third way into the vault: whoever has the code and
  the disk has the data, with no password and no key, so it belongs on paper away from the computer.
  A wrong code is a failed unlock. A code with a typing slip, caught by its check characters, counts
  toward the lockout and not toward the duress wipe. A new code works beside the one before it until it
  is confirmed or used, and then the earlier one stops working.
- The policy `both` holds in the vault too. With a password and a key under `both`, the vault
  has one keyslot wrapped by the two together, and none for either alone: a copy of the vault's
  files and the key file does not open without the password, and the password does not open it
  without the key file. A recovery code, if one is set, is the one other way in. The price: with no
  recovery code, losing either the password or the key loses everything in the vault for good, and
  no reset or other factor gets it back. So the app says that, and makes a vault need both only
  once a recovery code has been made, typed back and seen to open the vault. No answer stands in
  for the code. It says the same before the code of such a vault is removed, and asks first. A
  code counts only when it opened this vault's key: when it is confirmed or used with the vault
  open, the header gets a check made with the vault's key of its keyslot's bytes and of the
  gate's verifier of that code, which a later unlock verifies without the code. A keyslot edited
  or swapped since, or a gate that takes another code, does not match. Nothing of the code itself
  is kept. A rollback of the gate's settings file and the header together to an older pair cannot
  be told from the present by anything stored in those two files.
  A vault made before this version has a keyslot for each factor. It is changed over at an unlock
  with both factors, or by choosing `both` again, once a recovery code has been seen to open it.
  Until then it still opens with either factor alone, the unlock prompt says so, an unlock at a
  console asks for the code every time, and the status says so. The same holds for a
  policy that asks for one factor: the other factor's keyslot stays, and is named as a way in,
  until the owner is told what removing it costs and answers or has such a code. A change of
  policy opens every keyslot the new policy relies on, and reads the stored data with it, before
  it removes any. The new
  header is written beside the old one, read back and opened before it replaces the old one in one
  step, so a failure or an end at any point leaves a vault that opens. A copy of the vault's files
  made before the change-over still opens with one factor, and nothing this app writes can make
  that copy secret again. Whoever suspects such a copy was taken should treat the node keys and the
  container key as known and replace them. The change-over keeps the vault's own key, so a keyslot
  taken from such a copy and put back into the header opens the vault again with one factor. The
  status then says the vault still opens with that factor and not that it needs both. A vault that
  was copied before its change-over is safe again only once the keys stored in it are replaced.
  A change of policy writes the new policy's keyslots
  first, then the gate, then removes the old keyslots: an end in between can leave an extra keyslot,
  which still opens a copy of the files, until the next unlock with both factors removes it. An
  older version of the app does not know the joint keyslot and cannot open such a vault.
- Removing the gate keeps the vault. `--clear-gate` takes the password, the key, the recovery code
  and the duress threshold away, and the app starts without asking. The vault is not deleted. It gets a
  keyslot whose secret is written into the gate's settings file, and the app opens it with that. From
  then on the vault's data is protected by the file permissions of the account and nothing else:
  whoever can read the data folder, or a copy of it, can open the vault. Setting a password or making a
  key takes the secret out of the settings file again. That does not undo the exposure. Treat what the
  vault held while the gate was off as readable by anyone who could read the disk in that time. A vault
  with no settings file beside it, or with one whose secret does not open it, still refuses to start,
  so writing a settings file is no way round a gate.
- Opt-in duress wipe: after a number of wrong secrets in a row that the owner chose, the app
  destroys its own keys. Off by default. It is set in Settings, Access Gate, at this computer and
  after the gate's question, with the number typed twice. The number is 3 or more: one slip at the
  prompt, or two, must not destroy everything.
  - What goes: the encrypted vault (the node keys, the upload keys for WiGLE, WDG Wars and Wardrift,
    and the key that opens encrypted macros and saved sessions), the access gate's settings, the
    secure container, and any upload key that is still in the settings file. That file is written
    again without the keys. Settings that cannot be read or rewritten are destroyed whole when they
    may hold a key. Each file that goes is overwritten and then deleted.
  - What stays: macros that are not encrypted, captures and wardrive logs, Recon scans and
    saved Flock data, the settings without the upload keys, the web sign-in, the app's log and the
    activity log, your firmware profiles, downloaded firmware, tools, wordlists and map tiles.
    The activity log can retain failed attempts and commands sent to boards.
  - Only a wrong secret counts. A password that does not match, a recovery code that is
    well-formed and is not the gate's, a key file on the stick that belongs to another gate. A
    stick that is not in, or nothing typed, counts toward the lockout and not toward the wipe, so
    an owner who left the stick at home cannot destroy their own data. A wrong answer inside an
    open session does not count, and neither does a failed web sign-in.
  - The app stays shut afterwards. The wipe puts a mark in the place of the gate's settings, as
    its first step and in one step, so a wipe that is cut off still leaves a copy that does not
    open. A start then says what happened and what is left. `--reset-after-wipe` destroys what
    is left, removes the mark and starts fresh. A packaged build asks the same in a box. Whoever
    still holds a password, a key or a recovery code that opens a vault the wipe did not reach can
    put a gate back with `--recover-gate`. A backup of the data folder that is restored over a
    wiped copy brings its own gate back.
  - Do not assume the wipe protects against seizure or forensic recovery
    on a solid-state drive, where an overwritten block may live on. The mark of the wipe, and the
    files that stay, show that a wipe ran.
- Secure container (opt-in): when enabled, app-internal saves (e.g. recorded command sessions) are
  encrypted at rest under `~/.cyber-controller/secure` with a key held only inside the unlocked vault,
  so the container is sealed and unreadable while the gate is locked. Ciphertext is written directly
  (no transient plaintext), GCM-authenticated (tamper fails closed). Files the user explicitly exports
  to share (e.g. a WiGLE CSV) stay plaintext by design.

### Command-injection defenses
- `SerialConnection.write` rejects embedded newlines/control characters so one logical command can
  never expand into many.
- `AutoRouter` substitutes only fixed `{mac}`/`{ssid}`/`{channel}` placeholders (no `str.format` on
  untrusted data) and sanitizes/validates over-the-air values before they reach the serial port.

### The activity log
- The app keeps a log of what was done with it: starts and unlocks, sign-ins and the ones that were
  refused, connections, flashes, board commands, and changes to the settings and to
  the access gate. It is `audit-trail.jsonl` in the user data folder, protected by file permissions. Signed-in users can also read activity through the app.
- It is not encrypted. It is not part of the encrypted vault or of the secure container, and the
  duress wipe does not remove it. Whoever can read the account's files can read it.
- The app masks recognized password fields. `join -a 3 -p <password>` is recorded as
  `join -a 3 -p [removed]`, and the record says that something was left out. Which commands carry a
  password is read from the app's command lists for each firmware. On any firmware, what follows a
  word that names a secret (`--password`, `ap_psk`, `token=`) is left out too. A command that is in no
  list and names nothing is recorded as typed. A card key, a Sub-GHz code, the data of an RFID tag and
  text typed through BadUSB can remain visible. An equals sign after a password flag is recognized.
  A colon after the flag or a password inside a longer word can still expose it. Matching words
  can disappear from other fields of a single action. Lines written separately can still show them.
  Check board echoes, recorded macros and exports for secrets.
- A log from an earlier version keeps what it holds. Versions up to 2.0.1 recorded every command
  as typed. This version continues their file without rewriting earlier entries. They can contain passwords until you remove them. The Activity Log card says so while such records are kept. Clear the log to remove them.
- A failed web sign-in records the user name only when it is the right one. Anything else may be a
  password typed into the wrong box.
- The access gate records an unlock and what it was made with, each wrong attempt, a start that was
  refused, and each change of the gate. It never records what was typed, and never a verifier.
- At 4 MiB the app sets the current file aside. It keeps up to three older files. At about 16 MiB
  it stops writing and counts missed records. Actions can still proceed. The app does not delete
  old records to make room. Repeated unauthenticated refusals are counted together within a minute.
- Each record carries the SHA-256 hash of the one before it. Checking that chain finds a record that
  was damaged, cut off, moved, or edited by hand. It does not prove that nobody rewrote the file:
  the chain has no secret key, so someone who can write to the file can rebuild it.
- Settings → Activity Log shows the latest 200 records and offers a redacted export. Read any
  warnings about gaps, unchecked records or unconfirmed writes. A partial check covers only the
  records read. Clearing or removing the oldest archive requires a local-only session and fresh
  proof if a gate is set. A clear normally leaves a record of the removal. Check for failures.

### Other files and reports

Application Logs keeps up to 32 separate files of 1 MiB each. When they're full, the app counts the lines it misses until you remove an old file. Request logs omit queries and session tokens.

Diagnostics keeps up to four report previews in memory for 30 minutes. Clearing terminal output leaves the serial history in diagnostics. Read the redacted text before saving or sharing a report.

Persistent BLE history is optional and unencrypted. Location logs, captures and recovered keys can remain on disk across restarts. Local display restrictions do not encrypt the underlying files. Original Nmap XML can include passwords. A RuView recording stays on its server after you close this app.

## Download and distribution trust

Windows SmartScreen or an antivirus product may warn about an unsigned executable. Verify the exact file against the release checksum and investigate any warning. A hash match alone cannot prove that the software is safe. See [Windows download checks](docs/WINDOWS-SECURITY.md).

## Supported versions

The latest `master` is the supported version. Security fixes are applied to `master`.
