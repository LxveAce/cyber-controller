"use strict";

CCPanel.arrange("receivers", "receiverprograms", {
  steps: ["receivers.programs", "receivers.inspect"],
  localFile: {field: "receivers.inspect.path", kind: "receiver_program"},
  privateResults: true,
  says: Object.fromEntries(["programs", "inspect", "save", "clear"].map(op => ["receivers." + op, () => ""])),
  unknown: {
    "receivers.save": "Save unconfirmed. Refresh programs before retrying.",
    "receivers.clear": "Clear unconfirmed. Refresh programs before retrying."
  },
  parts: [
    {row: [{press: "receivers.programs"}]},
    {result: "receivers.programs"},
    {result: "receivers.clear"},
    {text: () => "Choose a program and its installed file (.exe on Windows). Inspect file checks the location without running it."},
    {row: [{field: "receivers.inspect.name"}, {field: "receivers.inspect.path"}]},
    {row: [{press: "receivers.inspect"}, {offer: "receivers.inspect.save"}]},
    {result: "receivers.inspect"},
    {result: "receivers.save"}
  ]
});
