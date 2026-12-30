"use strict";

CCPanel.arrange("macros", "library", {
  // An opened macro can hold a password in a step.
  privateResults: true,
  says: {
    "macros.open": () => "",
    "macros.import": () => "",
    "macros.delete": () => "Macro deleted."
  },
  parts: [
    {omit: "macros.open"},
    {row: [{field: "macros.import.file"}, {press: "macros.list"}]},
    {result: "macros.import"},
    {result: "macros.open"},
    {result: "macros.list"},
    {result: "macros.delete"}
  ]
});
