"use strict";

CCPanel.arrange("receivers", "receiverprograms", {
  steps: ["receivers.programs"],
  localFile: {field: "receivers.save.path", kind: "receiver_program"},
  privateResults: true,
  says: Object.fromEntries(["programs", "save", "clear"].map(op => ["receivers." + op, () => ""])),
  unknown: {
    "receivers.save": "Save unconfirmed. Refresh programs before retrying.",
    "receivers.clear": "Clear unconfirmed. Refresh programs before retrying."
  },
  parts: [
    {row: [{field: "receivers.save.name"}, {field: "receivers.save.path"}, {press: "receivers.save"}]},
    {result: "receivers.save"},
    {result: "receivers.clear"},
    {omit: "receivers.clear"},
    {row: [{press: "receivers.programs"}]},
    {text: results => (results["receivers.programs"]?.rows || [])
      .filter(row => row.clear)
      .map(row => row.program + " · " + row.nextStart + " · " + row.location).join(" ")},
    {result: "receivers.programs"}
  ]
});
