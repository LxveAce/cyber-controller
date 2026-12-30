"use strict";

CCPanel.arrange("incidents", "case", {
  privateResults: true,
  verifySelection: "incidents.pair.file",
  says: {"incidents.pair": () => ""},
  parts: [
    {text: () => "Choose a cc-case-export/1 file to review its recorded references."},
    {row: [{field: "incidents.pair.file"}]},
    {view: "case-references", of: "incidents.pair.case"}
  ]
});
