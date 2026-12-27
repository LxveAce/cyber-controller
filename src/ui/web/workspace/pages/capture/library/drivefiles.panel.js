"use strict";

CCPanel.arrange("library", "drivefiles", {
  steps: ["library.recording", "library.open", "library.analyze"],
  unknown: Object.fromEntries(["library.saveKML", "library.saveGPX", "library.saveGeoJSON"]
    .map(id => [id, "Save unconfirmed. Check map-exports before trying again."])),
  parts: [
    {row: [{press: "library.recordings"}]},
    {result: "library.recordings"},
    {result: "library.recording"},
    {result: "library.open"},
    {row: [{field: "library.analyze.nodes"}, {offer: "library.open.analyze"}]},
    {result: "library.analyze"},
    {row: [{offer: "library.analyze.kml"}, {offer: "library.analyze.gpx"}, {offer: "library.analyze.geojson"}]},
    {result: "library.saveKML"},
    {result: "library.saveGPX"},
    {result: "library.saveGeoJSON"},
    {table: "library.recording.exports"}
  ]
});
