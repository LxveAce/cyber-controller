"use strict";

CCPanel.arrange("library", "drivefiles", {
  verifySelection: "library.browse.file",
  steps: ["library.recording", ["library.browse", "library.open", "library.snapshot", "library.trail"], "library.analyze"],
  unknown: {
    ...Object.fromEntries(["library.saveKML", "library.saveGPX", "library.saveGeoJSON"]
      .map(id => [id, "Save unconfirmed. Check map-exports before trying again."])),
    "library.saveTrail": "Save unconfirmed. Check saved trails before trying again."
  },
  parts: [
    {row: [{press: "library.recordings"}, {press: "library.list"}]},
    {result: "library.recordings"},
    {text: results => results["library.list"]?.total === 0 ? "No saved trails." : ""},
    {result: "library.list"},
    {result: "library.snapshot"},
    {result: "library.trail"},
    {row: [{field: "library.saveTrail.name"}, {field: "library.saveTrail.replace"},
      {offer: "library.snapshot.save"}, {offer: "library.trail.save"}]},
    {result: "library.saveTrail"},
    {result: "library.recording"},
    {row: [{field: "library.browse.file"}]},
    {result: "library.browse"},
    {result: "library.open"},
    {row: [{field: "library.analyze.nodes"}, {offer: "library.browse.analyze"}, {offer: "library.open.analyze"}]},
    {result: "library.analyze"},
    {row: [{offer: "library.analyze.kml"}, {offer: "library.analyze.gpx"}, {offer: "library.analyze.geojson"}]},
    {result: "library.saveKML"},
    {result: "library.saveGPX"},
    {result: "library.saveGeoJSON"},
    {table: "library.recording.exports"}
  ]
});
