# Security Policy

Cyber Controller drives real RF-attack, flashing, and anti-forensic hardware. It is built for
**authorized** security testing, education, and CTF use only (see the
[disclaimer](https://esp32marauder.com/disclaimer.html)). The codebase is hardened accordingly.

## Reporting a vulnerability

Email **lxveace@proton.me** with details and reproduction steps. Please do **not** open public
issues for security-sensitive reports. You will receive an acknowledgement; coordinated disclosure
is appreciated.

## Hardening summary

### Web remote (`src/ui/web/`)
- **Authenticated WebSockets**: the SocketIO `connect` handler rejects any unauthenticated session
  and validates a per-session CSRF/connection token; every `subscribe_serial` / `send_command` event
  re-checks the session and validates the target port against the device registry.
- **Local by default**: binds `127.0.0.1`; LAN exposure requires the explicit `CC_WEB_ALLOW_LAN=1`
  opt-in, and TLS via `CC_WEB_CERT` / `CC_WEB_KEY` is encouraged.
- **No default credentials**: set your own password in **Settings ▸ Remote Access** (saved
  owner-only, scrypt-hashed) — it takes precedence and needs no environment variable. If none is set
  and `CC_WEB_PASS` is unset, a strong one-time password is generated and printed at startup.
  Credentials are verified in **constant time** against a salted scrypt hash.
- **CSRF** tokens on state-changing POSTs and the socket handshake; **per-IP rate limiting** on auth
  and command/flash actions; **CORS allowlist** (never `*`); `SameSite=Strict` + `HttpOnly` cookies;
  stable file-persisted (`0600`) secret key; strict `Content-Security-Policy` and security headers;
  request body size cap.
- **XSS-safe rendering**: over-the-air scan data (SSIDs/MACs) is rendered via DOM `textContent`,
  never `innerHTML` string concatenation.

### Firmware supply chain (`src/core/flash_core.py`, `firmware_vault.py`)
- **SSRF-safe downloads**: pinned to an HTTPS GitHub host allowlist with **redirect validation**
  (a 302 cannot bounce the downloader to a metadata/LAN endpoint); body **size-capped**.
- **Path-traversal guards** on every remote asset / bundle filename, with realpath containment.
- **SHA-256 integrity pinning**: profiles may pin `firmware_sha256`; a mismatch hard-fails and the
  download is deleted. The arbitrary `assets[0]` fallback was removed (name-matched `.bin` required).
- **TOCTOU-safe bundle flashing**: Suicide-Marauder bundles are verified per file, staged into a
  `0700` tempdir, and re-hashed before a single atomic `write_flash`; suicide-schema bundles refuse
  to flash without a SHA-256 for every file (no trust-on-first-use downgrade).

### Encryption & secrets (`src/security/`)
- **AES-256-GCM** (scrypt KDF) is the only cipher and **fails closed**: there is no unauthenticated
  XOR fallback, and `cryptography` is a mandatory dependency.
- Secret-bearing files are written with `0600` permissions (owner-only NTFS ACL on Windows).

### Access gate & at-rest protection (`src/security/access_gate.py`, `vault.py`, `secure_store.py`)
- **Optional access gate** (admin password and/or physical USB key) is enforced **once at startup,
  before any UI or device bootstrap**, and **fails closed**: a denied/cancelled gate exits the process,
  and if an encrypted vault is present but the gate config is missing the app refuses to start (so
  removing the gate config cannot be used to skip the opening sequence; the data stays encrypted).
- **Boot/startup-bypass resistance:** modifying an already-configured gate (change password, add a key,
  change policy, clear the gate) requires **passing the existing gate first**; it can't be reset or
  disabled pre-authentication. Protected data is kept in a gate-keyed vault that stays ciphertext on disk
  until the supplied factor(s) open it for the session.
- **Changing the gate from inside the app:** the routes under `/api/gate/` are refused unless the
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
- **Where a key is looked for:** in the top folder of every removable drive. On Windows also of
  every drive that reports as fixed and is not on the same volume as Windows, the gate's settings or
  the vault. An external SSD reports as fixed, and so do many large sticks, so the app cannot tell
  such a drive from one that stays in the computer. A key on a drive that stays in is always
  present: under the policies `key` and `either` the app then opens for whoever starts it, and under
  `both` the password is all that is asked. Every list of drives marks a drive that reports as
  fixed, and `--gate-status` says where the present key is. Nothing is remembered about where a key
  was made, so a drive that comes back under another letter is still found. The key file is read by
  its fixed name and checked against the gate's verifier, so a file that someone else puts on a
  drive is not a key. Nothing else on a drive is read.
- **Brute-force hardening:** failed unlocks increment a counter persisted in the ACL'd gate state
  (survives restart) with an exponential-backoff lockout window; password comparison is constant-time.
  The web sign-in keeps a count of its own in a file beside it, with the same back-off, so failed web
  sign-ins from the network do not lock the unlock at the machine, and the other way round.
- **Recovery code (optional):** a code made on request and shown once, for a forgotten password or a
  lost key. Typed at the unlock prompt it passes the gate whatever the policy, and it opens the vault.
  It is 130 random bits. The app keeps a salted scrypt verifier of it and a vault keyslot wrapped by it,
  so it cannot be read back from the disk. It is a third way into the vault: whoever has the code and
  the disk has the data, with no password and no key, so it belongs on paper away from the computer.
  A wrong code is a failed unlock. A code with a typing slip, caught by its check characters, counts
  toward the lockout and not toward the duress wipe. A new code works beside the one before it until it
  is confirmed or used, and then the earlier one stops working.
- **The policy `both` holds in the vault too.** With a password and a key under `both`, the vault
  has one keyslot wrapped by the two together, and none for either alone: a copy of the vault's
  files and the key file does not open without the password, and the password does not open it
  without the key file. A recovery code, if one is set, is the one other way in. The price: with no
  recovery code, losing either the password or the key loses everything in the vault for good, and
  no reset or other factor gets it back. So the app says that before it makes a vault need both,
  offers to make a recovery code first, and goes on only once a code has been seen to open the
  vault or the owner answers yes; it asks the same before the code of such a vault is removed. A
  code counts only when it opened this vault's key: when it is confirmed or used with the vault
  open, the header gets a check made with the vault's key of its keyslot's bytes and of the
  gate's verifier of that code, which a later unlock verifies without the code. A keyslot edited
  or swapped since, or a gate that takes another code, does not match. Nothing of the code itself
  is kept. A rollback of the gate's settings file and the header together to an older pair cannot
  be told from the present by anything stored in those two files.
  A vault made before this version has a keyslot for each factor. It is changed over at an unlock
  with both factors once a recovery code has been seen to open it, or when the owner answers yes,
  at the unlock or by choosing `both` again. Until then it still opens with either factor alone,
  the unlock prompt says so and asks at every unlock, and the status says so. The same holds for a
  policy that asks for one factor: the other factor's keyslot stays, and is named as a way in,
  until the owner is told what removing it costs and answers or has such a code. A change of
  policy opens every keyslot the new policy relies on, and reads the stored data with it, before
  it removes any. The new
  header is written beside the old one, read back and opened before it replaces the old one in one
  step, so a failure or an end at any point leaves a vault that opens. A copy of the vault's files
  made before the change-over still opens with one factor, and nothing this app writes can make
  that copy secret again. Whoever suspects such a copy was taken should treat the node keys and the
  container key as known and replace them. The change-over keeps the vault's own key, so a keyslot
  taken from such a copy and put back into the header opens the vault again with one factor; the
  status then says the vault still opens with that factor and not that it needs both. A vault that
  was copied before its change-over is safe again only once the keys stored in it are replaced.
  A change of policy writes the new policy's keyslots
  first, then the gate, then removes the old keyslots: an end in between can leave an extra keyslot,
  which still opens a copy of the files, until the next unlock with both factors removes it. An
  older version of the app does not know the joint keyslot and cannot open such a vault.
- **Removing the gate keeps the vault.** `--clear-gate` takes the password, the key, the recovery code
  and the duress threshold away, and the app starts without asking. The vault is not deleted. It gets a
  keyslot whose secret is written into the gate's settings file, and the app opens it with that. From
  then on the vault's data is protected by the file permissions of the account and nothing else:
  whoever can read the data folder, or a copy of it, can open the vault. Setting a password or making a
  key takes the secret out of the settings file again. That does not undo the exposure. Treat what the
  vault held while the gate was off as readable by anyone who could read the disk in that time. A vault
  with no settings file beside it, or with one whose secret does not open it, still refuses to start,
  so writing a settings file is no way round a gate.
- **Opt-in duress wipe:** after a number of wrong secrets in a row that the owner chose, the app
  destroys its own keys. Off by default. It is set in Settings, Access Gate, at this computer and
  after the gate's question, with the number typed twice. The number is 3 or more: one slip at the
  prompt, or two, must not destroy everything.
  - **What goes:** the encrypted vault (the node keys, and the key that opens encrypted macros and
    saved sessions), the access gate's settings, and the secure container. Each file is overwritten
    and then deleted.
  - **What stays:** macros that are not encrypted, captures and wardrive logs, Recon scans and
    saved Flock data, the settings with the WiGLE token in them, the web sign-in, the app's log and
    the activity log, and downloaded firmware, tools, wordlists and map tiles. The activity log
    holds the failed attempts that led to the wipe and every command that was sent to a board.
  - **Only a wrong secret counts.** A password that does not match, a recovery code that is
    well-formed and is not the gate's, a key file on the stick that belongs to another gate. A
    stick that is not in, or nothing typed, counts toward the lockout and not toward the wipe, so
    an owner who left the stick at home cannot destroy their own data. A wrong answer inside an
    open session does not count, and neither does a failed web sign-in.
  - **The app stays shut afterwards.** The wipe puts a mark in the place of the gate's settings, as
    its first step and in one step, so a wipe that is cut off still leaves a copy that does not
    open. A start then says what happened and what is left. `--reset-after-wipe` destroys what
    is left, removes the mark and starts fresh. A packaged build asks the same in a box. Whoever
    still holds a password, a key or a recovery code that opens a vault the wipe did not reach can
    put a gate back with `--recover-gate`. A backup of the data folder that is restored over a
    wiped copy brings its own gate back.
  - It defeats casual access and a seizure of the machine. It does **not** defeat a forensic lab
    on a solid-state drive, where an overwritten block may live on. The mark of the wipe, and the
    files that stay, show that a wipe ran.
- **Secure container (opt-in):** when enabled, app-internal saves (e.g. recorded command sessions) are
  encrypted at rest under `~/.cyber-controller/secure` with a key held only inside the unlocked vault,
  so the container is **sealed and unreadable while the gate is locked**. Ciphertext is written directly
  (no transient plaintext), GCM-authenticated (tamper fails closed). Files the user explicitly exports
  to share (e.g. a WiGLE CSV) stay plaintext by design.

### Command-injection defenses
- `SerialConnection.write` rejects embedded newlines/control characters so one logical command can
  never expand into many.
- `AutoRouter` substitutes only fixed `{mac}`/`{ssid}`/`{channel}` placeholders (no `str.format` on
  untrusted data) and sanitizes/validates over-the-air values before they reach the serial port.

### The activity log
- The app keeps a log of what was done with it: starts and unlocks, sign-ins and the ones that were
  refused, connections, flashes, every command sent to a board, and changes to the settings and to
  the access gate. It is `audit-trail.jsonl` in the user data folder, readable by the owner of the
  account only.
- **It is not encrypted.** It is not part of the encrypted vault or of the secure container, and the
  duress wipe does not remove it. Whoever can read the account's files can read it.
- **A password in a command is left out.** `join -a 3 -p <password>` is recorded as
  `join -a 3 -p [removed]`, and the record says that something was left out. Which commands carry a
  password is read from the app's command lists for each firmware. On any firmware, what follows a
  word that names a secret (`--password`, `ap_psk`, `token=`) is left out too. A command that is in no
  list and names nothing is recorded as typed. A card key, a Sub-GHz code, the data of an RFID tag and
  text typed through BadUSB are recorded as typed.
- **A log from an earlier version keeps what it holds.** Versions up to 2.0.1 recorded every command
  as typed, and this version continues their file and does not rewrite it. Until those records are
  cleared, or pushed out by the limit, they are still there with any password that was typed in a
  command. The Activity Log card says so while such records are kept. Clear the log to remove them.
- A failed web sign-in records the user name only when it is the right one. Anything else may be a
  password typed into the wrong box.
- The access gate records an unlock and what it was made with, each wrong attempt, a start that was
  refused, and each change of the gate. It never records what was typed, and never a verifier.
- The log takes about 16 MB at most. At 4 MB the file is set aside and a new one is started, and three
  older files are kept. A refusal that a client with no session can cause is written once and then
  counted, so a flood of them costs a line a minute.
- Each record carries the SHA-256 hash of the one before it. Checking that chain finds a record that
  was damaged, cut off, moved, or edited by hand. It does **not** prove that nobody rewrote the file:
  the chain has no secret key, so someone who can write to the file can rebuild it.
- Settings, Activity Log shows the last 200 records in words, checks the chain and clears the log.
  Clearing is taken only at this computer and after the access gate has been asked again, and it
  leaves one record that says the log was cleared and how many records went.

## Download & distribution trust

The release binaries are **not code-signed yet**, so Windows SmartScreen may warn and a few antivirus
engines may show a heuristic false positive, the normal pattern for an unsigned PyInstaller build.
Every release publishes **SHA-256 checksums** (`SHA256SUMS.txt`) so you can verify the download, the files
are scanned on **VirusTotal**, and the project is open source so you can build it yourself. See
[`docs/WINDOWS-SECURITY.md`](docs/WINDOWS-SECURITY.md) for the full explanation and verification steps.

## Supported versions

The latest `master` is the supported version. Security fixes are applied to `master`.
