"use strict";

(() => {
  const id = name => "accessories.orbic." + name;
  const reads = ["status", "refresh", "snapshot", "report", "export", "dashboard"].map(id);

  CCPanel.arrange("accessories", "orbiccare", {
    says: Object.fromEntries([...reads, id("install")].map(name => [name, () => ""])),
    unknown: {[id("install")]: "Device state unknown. Reconnect and check status before retrying."},
    // A failed check or a restart leaves nothing that was read before it to act on.
    steps: [[id("status"), id("refresh")], id("snapshot"), id("report"), id("export"), id("dashboard")],
    replaces: (name, result) => name === id("install") && result?.wrote !== false ? reads
      : result?.listed === false ? [id("snapshot")] : null,
    parts: [
      {text: () => "Checks contact 192.168.1.1, the Orbic's default address, only when you ask."},
      {row: [{press: id("status")}, {press: id("snapshot")}, {press: id("dashboard")}]},
      {omit: id("refresh")},
      {result: id("status")},
      {result: id("refresh")},
      {result: id("dashboard")},
      {result: id("snapshot")},
      {result: id("report")},
      {result: id("export")},
      {row: [{field: id("install") + ".admin_password"}, {press: id("install")}]},
      {result: id("install")}
    ]
  });
})();
