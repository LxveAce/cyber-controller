"use strict";

CCPanel.arrange("library", "logimport", {
  folders: ["library.folder"],
  steps: [["library.choose", "library.folder", "library.clear"]],
  checks: {
    "library.import.include": {
      rows: results => (results["library.choose"] || results["library.folder"])?.files,
      reset: "changed"
    }
  },
  says: Object.fromEntries(["choose", "folder", "clear", "import"].map(op => ["library." + op, () => ""])),
  unknown: {"library.import": "Save unconfirmed. Check Library before retrying."},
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
    {result: "library.import"}
  ]
});
