"use strict";

CCPanel.arrange("macros", "library", {
  // An opened macro can hold a password in a step.
  privateResults: true,
  says: {
    "macros.open": () => "",
    "macros.import": () => "",
    "macros.delete": () => "Macro deleted.",
    "macros.record": ({board}) => "Recording from " + board + ". Stop and keep puts it in the editor.",
    "macros.keep": () => ""
  },
  parts: [
    {omit: "macros.open"},
    {row: [{field: "macros.import.file"}, {press: "macros.list"}]},
    {row: [{field: "macros.record.port"}, {press: "macros.record"}, {press: "macros.keep"}]},
    {result: "macros.record"},
    {result: "macros.keep"},
    {result: "macros.import"},
    {result: "macros.open"},
    {result: "macros.list"},
    {result: "macros.delete"}
  ]
});
