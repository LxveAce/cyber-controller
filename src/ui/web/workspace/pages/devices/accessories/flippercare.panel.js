"use strict";

CCPanel.arrange("accessories", "flippercare", {
  says: Object.fromEntries(["install", "update", "backup", "backups", "restore", "erase", "wipe"]
    .map(op => ["accessories.flipper." + op, () => ""])),
  unknown: {
    "accessories.flipper.install": "Installation unconfirmed. Check qFlipper before retrying.",
    "accessories.flipper.backup": "Backup unconfirmed. Refresh backups and check the list before retrying.",
    ...Object.fromEntries(["update", "restore", "erase", "wipe"]
      .map(op => ["accessories.flipper." + op, "Device state unknown. Reconnect and check before retrying."]))
  },
  parts: [
    {text: () => "qFlipper finds the device over USB. Disconnect other Flippers. " +
      "Check the one attached before confirming. Watch its screen for prompts."},
    {row: [{press: "accessories.flipper.install"}, {press: "accessories.flipper.update"}]},
    {result: "accessories.flipper.install"},
    {result: "accessories.flipper.update"},
    {row: [{press: "accessories.flipper.backup"}, {press: "accessories.flipper.backups"}]},
    {result: "accessories.flipper.backup"},
    {result: "accessories.flipper.backups"},
    {result: "accessories.flipper.restore"},
    {row: [{press: "accessories.flipper.erase"}, {press: "accessories.flipper.wipe"}]},
    {result: "accessories.flipper.erase"},
    {result: "accessories.flipper.wipe"}
  ]
});
