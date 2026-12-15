# Workspace guide

## Find a place

The left rail opens DEVICE, HUNT, OPERATE, CRACK, RECON, RUVIEW, MAP, OFFLINE DATA, TERMINAL and SETTINGS.

Some pages have tabs.

## Flash a board

Open DEVICE, then Firmware, to flash a selected board.

Choose a Target Port, firmware and build, then press Flash.

The Flash output shows progress and messages.

With no build chosen, the app uses a sole build only when its checks allow it.

## Record a macro

Open OPERATE, then Macros, to record and play command steps.

Choose a device and press Record.

Commands you send to that device become recorded steps.

Press Stop and keep to finish the recording.

Name the recording and press Save to keep the macro.

Choose a saved macro and a connected device, then press Play.

A macro with placeholders asks for their values before it plays.

## See targets and rules

HUNT Targets shows the shared targets reported by connected boards.

Cross-Comm has rules you can add and turn on or off.

An enabled Cross-Comm rule may act when a new target arrives, subject to consent and board gates.

## Signal and radio features

ALERTS has a separate Finder tab with a signal strength meter and a recent signal trace.

Finder includes the Fox hunt display and optional audio.

In DRIVE, the Sources tab includes Deep scan under Host radios.

Deep scan collects new observations. A channel survey counts access points on each channel using existing results.

## Change settings

Open SETTINGS to change app preferences.

Press Save Settings to submit your changes.

Check the status beside the button.

## Dead Man's Switch

A connected board may ask for its Dead Man's Switch password.

DEVICE shows the prompt and holds other commands to that board.

Unlock sends the password you enter to that board.

A wrong answer may make the board's firmware erase it.

The workspace has no control to set a boot password, arm a pin, send a duress code or ask for a Dead Man's Switch wipe.

It cannot tell what that firmware would erase.

## Firmware and provisioning

The proposed dedicated CC firmware and Dead Man's Switch redesign have no defined scope yet.

The node firmware in `firmware/node/node.ino` is for remote ESP32 sensors.

Dead Man's Switch provisioning in `src/core/suicide_setup.py` prepares a per-board configuration on your computer without flashing the board.
