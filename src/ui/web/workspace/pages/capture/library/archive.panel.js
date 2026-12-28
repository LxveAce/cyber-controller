"use strict";

CCPanel.arrange("library", "archive", {
  steps: ["library.archivePreview"],
  says: {"library.archivePreview": () => "", "library.archiveRecover": () => ""},
  unknown: {"library.archiveRecover": "Save unconfirmed. Check Library before retrying."},
  parts: [
    {text: () => "Choose interrupted .aircraft.json.part journals (up to 16 MiB each) and matching CSV or JSON.gz files. " +
      "A selected file with the matching name counts as present, regardless of its contents. " +
      "Originals stay unchanged. Copies expire after ten minutes."},
    {row: [{field: "library.archivePreview.files"}]},
    {result: "library.archivePreview"},
    {row: [{offer: "library.archivePreview.save"}]},
    {result: "library.archiveRecover"}
  ]
});
