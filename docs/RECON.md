# Recon

Recon scans networks and keeps what it finds. Use it on networks you own or are authorized to
test, and on no others.

It has three engines. They do very different amounts, so the engine you pick decides what a scan
can tell you.

| Engine | What it is | When you can pick it |
| --- | --- | --- |
| **Nmap** | Your own installed Nmap. Cyber Controller starts it, shows its output and reads its results | When Nmap is installed on this computer |
| **Built-in scanner** | A TCP connect scanner that is part of Cyber Controller | Always |
| **A Marauder board** | A connected board that runs ESP32 Marauder. It listens for Wi-Fi and Bluetooth, and it scans a network it has joined | When the board is connected and its firmware is known |

Cyber Controller does not include Nmap and does not download it. Get it from
[nmap.org](https://nmap.org). Everything Nmap can do, Recon can do only through your Nmap. The
[table at the end](#recon-beside-nmap) says what each engine does and does not do.

## Scanning with Nmap

Enter the targets, pick **Nmap** as the engine, and either choose a profile or type the options
yourself.

| Profile | Options | What it does |
| --- | --- | --- |
| Find hosts | `-sn` | Checks which targets respond, with no port scan |
| Common ports | `-F` | Checks Nmap's smaller set of common ports |
| Service versions | `-sV` | Asks open services for identifying details |
| OS and services | `-A` | Collects OS guesses, service details, default script results and routes |
| All TCP ports | `-sT -p-` | Tries a connection to every TCP port |
| Common UDP ports | `-sU --top-ports 20` | Checks twenty commonly used UDP ports |
| Default scripts | `-sC` | Runs Nmap's default script set |
| Trace routes | `--traceroute` | Records the route to responding hosts |

A profile fills in the **Command** field. To edit it, use the app's own window or open the app
at `localhost` or `127.0.0.1` on this computer. That field takes the options your Nmap accepts,
except those listed under **What is refused** below.

Nmap can read files on this computer. From another device, leave **Command** empty or keep a
profile's options in their original order. Enter targets in **Targets**. The same limits apply
to forwarded requests and whenever a trusted proxy is configured. The app checks this before
showing a command preview or starting a scan.

- **What is added**: `-oX`, pointing at the scan's own folder, so the results can be read back, and
  `--stats-every 2s` for the progress bar unless you set `--stats-every` yourself.
- **What is refused**: `-oX` and `-oA`, because the XML is already written and **Export** hands it
  to you; `-oN`, `-oG`, `-oS`, `-oM`, `-oH` and the old one-letter `-o` and `-m`, which would write
  an output file of their own outside the scan's folder; and `--resume`, which replays another
  scan's file. Each is refused with the reason. A long option written with one hyphen that Nmap
  could read as one of those two letters, such as `-open`, is refused too: write it with two
  hyphens.
- **Nmap's other formats**: give `-` as the file, as in `-oG -`, and Nmap prints that format into
  **Output** in place of its usual lines.
- **What a scan keeps of your command**: the scan's header, its targets, the history, the JSON
  export and the activity log show `[removed]` in place of the value of `--script-args`, a
  password inside an address, and the password of `-b`. The check made as you type answers with
  the command as the scan will keep it. Output takes each such value out of Nmap's lines. A word
  that looks like an address with a name and a password, with or without `http://` before it, such
  as `http://host:8080/path@x`, is shown as `http://host:[removed]@x` even when the part taken out
  is no password. A password with a blank must be in quotes. Without them Nmap gets it as separate
  words, and the scan keeps those words. An imported file's command is shown up to the first of
  these, or up to a word that may begin a password when a later word holds an `@`. Nmap gets the
  command as you typed it.
- **Rights**: Nmap runs with the rights Cyber Controller was started with, and Cyber Controller
  asks for no more. A SYN scan or OS detection needs root on Linux and macOS, and Npcap on Windows,
  which the Nmap installer offers. Without them the scan fails with Nmap's own message in
  **Output**.

### Scans that ask first

The app labels a command that can do harm and explains why. Confirming a scan leaves the
restrictions on remote commands in place.

| Label | Script categories | Parts of a script's name | Options |
| --- | --- | --- | --- |
| Intrusive | `intrusive`, `brute`, `exploit`, `vuln`, `fuzzer` | `brute`, `exploit`, `vuln`, `fuzz`, `fuzzer` | `-S`, `-D`, `-g`, `-f`, `-sI`, `--spoof-mac`, `--mtu`, `--data`, `--data-string`, `--data-length`, `--proxies`, `--source-port`, `--badsum` |
| Disruptive | `dos` | `dos`, `flood` | None |

The categories are the ones you name after `--script`. The parts are the pieces of a script's name
between hyphens, so `http-vuln-cve2017-5638` is intrusive and `http-title` is not. A script file
from this computer is intrusive too. The options are the ones that change where a packet seems to
come from, how it travels or what is in it.

Two notes are shown without a confirmation: when a `--script` expression has the category
`external`, which sends information about your targets to third parties, and when the targets are
on the public internet.

Scripts are labelled from their names and categories as you typed them. Cyber Controller does not
read Nmap's script database, so a script with a harmless name is not labelled, whatever it does.

## The built-in scanner

It needs nothing installed and no special rights. It is a TCP connect scanner and does not try to
be more.

- **Targets**: IPv4 and IPv6 addresses, blocks such as `192.168.1.0/24`, ranges such as
  `192.168.1.10-50`, names, and lists of these with commas. An IPv6 block can be a /112 at the
  largest. A name is scanned at one address: its first IPv4 address, or its first IPv6 address
  when it has no other. The rest are named in **Output** and not scanned.
- **Find live hosts first**: a connection attempt to ports 80, 443 and 22. An answer or a refusal
  both mean the host is there. A host that drops all three looks down, so turn this off to scan
  every address regardless.
- **Ports**: `common` for a list of 160 common ports, a list such as `22,80,8000-8100`, or `-` for
  all 65,535. A port is **open** when it takes the connection, **closed** when it refuses, and
  **filtered** when nothing comes back.
- **Identify services**: reads what the service says first. A service that says nothing gets an
  HTTP request, after a TLS handshake on the usual TLS ports. Product and version are filled in
  only when the service states them. A certificate's names are listed.
- **Names and hardware**: reverse DNS, and for hosts on your own network segment the hardware
  address and its vendor from this computer's neighbour table.

It does not do SYN or UDP scans, OS detection, scripts or traceroute.

## Scanning with a board

A board is offered as an engine once it is connected and Cyber Controller knows it runs ESP32
Marauder. If it is connected and not offered, press **Identify** on it in the Device view. A board
takes one job at a time, and every command goes to it the same way a command typed in the Console
does.

**Listen** keeps what the board hears over the air.

- **Wi-Fi**: access points, stations and probe requests. The board only receives.
- **Bluetooth**: devices and their reports. On this firmware the board sends scan requests to the
  devices it hears, and the page says so before you start.
- A survey runs until you press **Stop listening**, or for the seconds you set, from 5 seconds to a
  day. It keeps up to 5,000 sightings and says so when it has had to leave some out.

**Scan the network the board has joined** uses the board as the scanner. Join the network first, in
the Console of the Operate view: `join -a <number> -p <password>`. Each of these scans begins with
`stopscan`, and its own command goes only once Cyber Controller has read a line from the board that
says it stopped and then no byte from the board for a second. That ends a survey the board is
running, such as one started from the Console, also when the board has joined no network and the
scan then does not start. What else `stopscan` ends on a board has not been checked on hardware.

- **Ping sweep** and **ARP sweep**: every address of the board's subnet. ARP finds hosts that
  ignore a ping.
- **One service on every address**: the port of `ssh`, `telnet`, `smtp`, `dns`, `http`, `https` or
  `rdp`.
- **Every port of one address**: all 65,535 TCP ports of an address the board found in a sweep. This
  can take hours. The page shows how far the board is.

Read a board's result differently from the other engines:

- **A board says what answered and nothing else.** An address or a port that is not listed was not
  found. That is not the same as down or closed.
- **A board does not say when a sweep is finished.** A sweep runs until you press **Stop sweep** or
  for the seconds you set, and the scan says that it cannot tell whether every address was reached.
  For a ping sweep and a service sweep, a board with a screen shows Done there. An ARP sweep with
  no length is the exception: its timing is fixed in the firmware, so Cyber Controller stops it by
  itself, unless the board printed other lines before its start line.
- **The board is on the network and it transmits.** A sweep pings, sends ARP requests or opens TCP
  connections to every address of the subnet the board has joined.
- **The rows of a scan of the joined network are what the board's port printed.** This firmware
  prints the names it hears from the air as they are, so a device in range can print a line that
  reads as a row. Cyber Controller reads a scan's rows only once it has read a line that says the
  board stopped and then no byte from the board for a second. For every port of one address it
  reads the board's whole list first, and it sends nothing when the list names the address or its
  number twice. A second of silence does not prove who wrote the stop line: a device in range whose
  name holds that line, heard by a board that then prints nothing for a second, gets Cyber
  Controller to send the scan's command while the board still runs what it was running. Only the
  firmware could mark the lines it prints itself, and that is outside this app.

The board jobs were written against the ESP32 Marauder source at v1.20.0 and tested with a
simulated board. They have not been confirmed on hardware yet. **Output** always has what the board
printed, line for line.

## Results

Saved scans stay under `.cyber-controller/recon` in your home folder until you remove them.
If saving fails, retry the save before closing the app. Unsaved results stay in memory only.
At eight unsaved scans the app refuses new scans. Two scans can run at a time.

The page shows **Start pending** while it waits for the app to reply. If the reply is lost or
unreadable, the page shows **Start unconfirmed**. The job may already be running. Reopen
**Recon** and check **Scans** before you try again.

**Board start unconfirmed** means the app accepted the job, but the page has no progress, hosts,
or sightings yet. A quiet board can stay in this state.

Use the **Job ID** to find the board job in the local activity log. When the app keeps a log,
it numbers each job's lines from 1 and records the port and write outcome without the command
text. A completed write means this computer finished writing the line. It does not confirm that
the board acted on it. The redacted export leaves out the job and write details.

- **Hosts**: one row for each host, with a filter and sortable columns. Hosts that are down are
  hidden until you tick **Show hosts that are down**. A board reports none, so its scans do not
  offer that.
- **Services**: the open ports of the whole scan, grouped by port and service.
- **Host**: everything known of one host. Its state and why, addresses, names, OS guesses, ports,
  script results and route, as far as the engine found them.
- **Output**: what the engine printed.
- **Compare**: the scan against an older one. Hosts added, hosts gone, and for the hosts in both,
  ports opened, closed or changed.
- **Sightings**, for a survey: one table for each kind of thing the board heard.

A scan ends as **Done**, **Cancelled**, **Failed** with the reason, or **Interrupted** when Cyber
Controller was closed or the board was unplugged while it ran, when Nmap's output ended early, when
another scan was started on the board from outside this one, or when this app did not send the
`stopscan` that ends a scan of the joined network: it held it back because the start line came
after other lines, or the app could not send it. An interrupted scan keeps what it had found.

If the app cannot read Nmap's exit status, it marks the scan **Failed** and keeps the results
it could read.

- **Export** offers JSON and CSV. For Nmap scans and imports, you can also download the original
  XML on this computer under the same conditions as a custom command. The saved XML and its
  download keep the full command, including any passwords. Review results before sharing them.
  Script output can contain sensitive text even when the app hides command arguments.
- **Import Nmap XML**: a file written by `nmap -oX` on any machine, up to 64 MiB, opens like a scan
  that was run here.
- **Inventory**: the hosts of every kept scan and what every survey heard, in one view. A host and
  a sighting with the same hardware address are shown as linked. The link is marked as inferred: an
  address can be random, shared or copied.

## Which controls are in the workspace?

| Feature | What the workspace offers | Limits |
| --- | --- | --- |
| File import | Recon offers **Import Nmap XML**. The older importer has no separate workspace control. | The limit is 64 MiB. The original XML can contain passwords, even when the page hides them. |
| Device catalog | **Inventory** shows hosts and sightings from saved scans. | The bundled device catalog is empty. A link between sightings and hosts does not verify a device's identity. |
| Local capture files | **CRACK** lists saved captures. Cracking any other capture file on this computer is not in the workspace yet. | Each run requires confirmation that you own the network or have explicit permission to test it. |
| BlueJammer-V2 RF controls | The controls are not in the workspace yet. | Operating an RF jammer is illegal on air (47 U.S.C. §333). |
| Tool console | A tool console is not in the workspace yet. **TERMINAL** offers serial terminals and an optional **Local (host shell)**. | The host shell runs general commands on this computer. It is off by default and available only for local connections. |

## Signal and radio features

| Feature | Availability |
| --- | --- |
| Finder | **ALERTS** has a separate **Finder** tab with a signal strength meter and a recent signal trace. |
| Fox hunt | **Finder** includes the display and optional audio. In browsers that support Web Audio, Finder can beep while the tab is visible and the signal is live. There is no separate Fox hunt tab. |
| Marauder radio | Recon's board surveys require a connected board running Marauder. The computer's own radios cannot take the board's place in Recon. |
| Deep scan | In **DRIVE**, the **Sources** tab includes **Deep scan** under **Host radios**. Deep scan uses a supported adapter to collect new observations and reports event counts. |
| Channel survey | The survey counts access points on each channel using existing results. It collects no new observations. |

## Recon beside Nmap

What each engine does, line by line. "Yes" under Nmap means Recon passes the option to your Nmap
and reads the result. It does not mean Cyber Controller does it by itself.

| | With your Nmap | Built-in scanner | A Marauder board |
| --- | --- | --- | --- |
| Find live hosts | Yes, every Nmap method | A TCP connection attempt to ports 80, 443 and 22 | Ping sweep and ARP sweep of the joined subnet |
| TCP connect scan | Yes | Yes | One of seven service ports on every address, or every port of one address |
| SYN and other raw TCP scans | Yes, with the rights Nmap needs | No | No |
| UDP scan | Yes | No | No |
| Choice of ports | Yes | Lists, ranges, all, or 160 common ports | Fixed by the job |
| Port states | All of Nmap's | Open, closed, filtered | Open only. Nothing is said of the rest |
| Service and version detection | Yes, Nmap's probes | Greeting, HTTP and TLS, with a small table of its own | No. A port carries the name of the service you asked for |
| OS detection | Yes | No | No |
| Scripts | Yes. Intrusive and disruptive ones ask first | No | No |
| Traceroute | Yes | No | No |
| Timing options | Yes | Fixed | Fixed by the firmware |
| Spoofing and evasion options | Yes. They ask first | No | No |
| IPv6 | Yes | Addresses and names. No neighbour discovery | No |
| Targets | Everything Nmap accepts | Addresses, blocks, ranges, names | The subnet the board has joined |
| Hardware address and vendor | Yes, when Nmap reports them | For hosts in this computer's neighbour table | No |
| Names by reverse DNS | Yes | Yes | No |
| Knowing when a scan is finished | Yes | Yes | No. An ARP sweep is stopped by its timing, and every port of one address a while after the board's line for port 65,000 |
| Wi-Fi and Bluetooth surveys | No | No | Yes |

Around the engines, Recon adds what Nmap leaves to other tools: a history of scans, a comparison of
two scans, an inventory across scans, and import of XML from other machines.

## When something does not work

- **Nmap is installed but not offered.** Open "Nmap is installed but was not found" under the form,
  enter the full path to `nmap` and press **Check**. This works only in a browser or window on the
  computer that runs Cyber Controller, not from another device on the network.
- **An Nmap scan fails at once.** Read **Output**. Usually Nmap says that it needs root or, on
  Windows, Npcap.
- **A board is not offered.** Connect it in the Device view and press **Identify**. Only boards
  that run ESP32 Marauder are offered.
- **"The board did not start the scan."** It has joined no network. Join one from the Console
  first.
- **"The board does not have 192.168.1.20 in its list of addresses."** Run a ping sweep or an ARP
  sweep first. Every port of one address works only on an address the board itself found.
- **Interrupted, and this app did not send stopscan by itself.** The board printed other lines
  between the scan's command and its start line, though it had said that it stopped, and a nearby
  device's name can write such lines. The scan's progress says so while it runs. Stop it there, or
  send `stopscan` from the Console when you are done.
- **"This app sent stopscan and read no line from the board that says it stopped."** The board may
  be busy. Send `stopscan` from the Console and try again. The Console also sends the scan's own
  command.
- **"This app sent stopscan and read a line from the board that says it stopped, and then bytes kept
  coming from it."** The board went on printing after that line, for two seconds with no pause of
  one. Send `stopscan` from the Console, wait until the board is quiet and try again.
- **"The board's list of addresses named 192.168.1.20 or its number twice."** No board lists an
  address twice, and a device in range can make the board print a line that reads as a row of its
  list. Send `list -i` from the Console to see the list, and start the scan again.
- **A built-in scan finds no host you know is there.** The host does not answer on ports 80, 443 or
  22. Turn off **Find live hosts first**.
- **"2 scans are already running."** Wait for one or cancel it.
