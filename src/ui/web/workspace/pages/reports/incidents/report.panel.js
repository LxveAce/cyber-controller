"use strict";

CCPanel.arrange("incidents", "report", {
  privateResults: true,
  verifySelection: "incidents.preview.file",
  says: {"incidents.preview": () => ""},
  parts: [
    {text: () => "Choose a local incidents.jsonl file to review its redacted report."},
    {row: [{field: "incidents.preview.file"}]},
    {view: "incident-report", of: "incidents.preview.body"}
  ]
});
