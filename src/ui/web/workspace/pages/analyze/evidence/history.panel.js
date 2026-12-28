"use strict";

CCPanel.arrange("evidence", "history", {
  // A saved copy can hold every address of a survey, and 16 MiB of it.
  privateResults: true,
  parts: [
    {omit: "reconHistory.export"},
    {omit: "reconHistory.open"},
    {row: [{press: "reconHistory.refresh"}]},
    {result: "reconHistory.refresh"},
    {row: [{field: "reconHistory.export.addresses"}, {field: "reconHistory.export.csv"}]},
    {result: "reconHistory.export"},
    {result: "reconHistory.open"}
  ]
});
