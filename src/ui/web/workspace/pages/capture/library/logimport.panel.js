"use strict";

CCPanel.arrange("library", "logimport", {
  privateResults: true,
  stopOnLeave: {
    id: "library.disconnect", request: {leaving: true},
    when: ["library.connect", "library.unlock", "library.refresh", "library.preview", "library.choose", "library.folder"]
  },
  replaces(id, result) {
    const actions = ["library.connect", "library.unlock", "library.refresh", "library.disconnect"];
    if (actions.includes(id) && !result?.retry) return actions;
  },
  folders: ["library.folder"],
  steps: [["library.choose", "library.folder", "library.preview", "library.clear"]],
  checks: {
    "library.preview.indices": {
      rows: results => (results["library.unlock"] || results["library.refresh"])?.logs,
      onPress: true,
      checked: () => false
    },
    "library.import.include": {
      rows: results => (results["library.choose"] || results["library.folder"] || results["library.preview"])?.files,
      checked: results => !results["library.preview"],
      reset: "changed"
    }
  },
  says: Object.fromEntries(["choose", "folder", "clear", "import", "preview", "connect", "unlock", "refresh",
    "disconnect"].map(op => ["library." + op, () => ""])),
  unknown: {
    "library.unlock": "Unlock unconfirmed. The attempt may have counted. Check the handheld.",
    "library.import": "Save unconfirmed. Check Library before retrying."},

  parts: [
    {text: () => "Choose up to 100 logs, 64 MiB each and 128 MiB per login. " +
      "Split larger groups into separate recordings. Copies expire after ten minutes."},
    {row: [{field: "library.choose.files"}, {field: "library.folder.files"}, {press: "library.clear"}]},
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
    {result: "library.refresh"},
    {row: [{field: "library.preview.indices"}]},
    {row: [{offer: "library.unlock.preview"}, {offer: "library.refresh.preview"}]},
    {result: "library.clear"},
    {result: "library.choose"},
    {result: "library.folder"},
    {result: "library.preview"},
    {row: [{field: "library.import.include"}]},
    {row: [{field: "library.import.name"}, {field: "library.import.changed"}]},
    {row: [{offer: "library.choose.save"}, {offer: "library.folder.save"}, {offer: "library.preview.save"}]},
    {result: "library.import"}
  ]
});
