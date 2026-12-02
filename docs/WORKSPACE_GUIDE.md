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
