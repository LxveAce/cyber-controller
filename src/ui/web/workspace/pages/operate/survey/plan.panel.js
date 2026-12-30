"use strict";

CCPanel.arrange("survey", "plan", {
  // With a step named, a refusal stands beside its result and not under the whole panel.
  steps: ["survey.state"],
  says: {
    "survey.state": () => "", "survey.preview": () => "", "survey.start": () => "", "survey.stop": () => ""
  },
  parts: [
    {omit: "survey.start"},
    {row: [{press: "survey.stop"}, {press: "survey.state"}]},
    {result: "survey.stop"},
    {result: "survey.state"},
    {row: [{field: "survey.preview.country"}, {field: "survey.preview.bands"},
      {field: "survey.preview.ble"}, {press: "survey.preview"}]},
    {result: "survey.preview"},
    {result: "survey.start"}
  ]
});
