"use strict";

CCPanel.arrange("library", "logimport", {
  privateResults: true,
  stopOnLeave: "library.disconnect",
  replaces(id, result) {
    const actions = ["library.connect", "library.unlock", "library.refresh", "library.disconnect"];
    if (actions.includes(id) && !result?.retry) return actions;
  },
  folders: ["library.folder"],
  steps: [["library.choose", "library.folder", "library.clear"]],
  checks: {
    "library.import.include": {
      rows: results => (results["library.choose"] || results["library.folder"])?.files,
      reset: "changed"
    }
  },
  says: Object.fromEntries(["choose", "folder", "clear", "import", "connect", "unlock", "refresh", "disconnect"].map(op => ["library." + op, () => ""])),
  unknown: {
    "library.unlock": "Unlock unconfirmed. The attempt may have counted. Check the handheld.",
    "library.import": "Save unconfirmed. Check Library before retrying."},

  parts: [
    {text: () => "Choose up to 100 logs, 64 MiB each and 128 MiB per login. " +
      "Split larger groups into separate recordings. Copies expire after ten minutes."},
    {row: [{field: "library.choose.files"}, {field: "library.folder.files"}, {press: "library.clear"}]},
    {result: "library.clear"},
    {result: "library.choose"},
    {result: "library.folder"},
    {row: [{field: "library.import.include"}]},
    {row: [{field: "library.import.name"}, {field: "library.import.changed"}]},
    {row: [{offer: "library.choose.save"}, {offer: "library.folder.save"}]},
    {result: "library.import"},
    {text: () => "Open Phone/PC setup on the handheld. Enter the IPv4 address and HTTP port shown there " +
      "(usually 8642). Disconnect to change them. The link expires after ten idle minutes."},
    {row: [{field: "library.connect.address"}, {field: "library.connect.httpPort"},
      {press: "library.connect"}, {press: "library.disconnect"}]},
    {result: "library.disconnect"},
    {result: "library.connect"},
    {text: results => results["library.connect"] ? "Check this address against the handheld screen. " +
      "Plain HTTP exposes the PIN and logs on the network. Use only a trusted network." : ""},
    {row: [{field: "library.unlock.pin"}, {offer: "library.connect.unlock"}]},
    {row: [{offer: "library.unlock.refresh"}, {offer: "library.refresh.refresh"}]},
    {result: "library.unlock"},
    {result: "library.refresh"}
  ]
});
