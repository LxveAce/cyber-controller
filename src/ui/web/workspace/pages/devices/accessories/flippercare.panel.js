"use strict";

CCPanel.arrange("accessories", "flippercare", {
  unknown: Object.fromEntries(["install", "update", "backup", "restore", "erase", "wipe"]
    .map(op => ["accessories.flipper." + op, "Device state unknown. Reconnect and check before retrying."])),
  parts: [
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
