"use strict";

CCPanel.arrange("messages", "meshradio", {
  steps: ["mesh.boards", "mesh.read"],
  draft: {field: "mesh.send.text", spent: result => result.state === "sent"},
  privateResults: true,
  says: {
    "mesh.boards": () => "", "mesh.read": () => "",
    "mesh.send": result => result.words,
    "mesh.remove": () => "Last removal · one local message",
    "mesh.clear": result => "Last clear · " + result.count + (result.count === 1 ? " local message" : " local messages")
  },
  unknown: {"mesh.send": "Write uncertain. Check the board before deciding whether to send again."},
  parts: [
    {row: [{press: "mesh.boards"}]},
    {result: "mesh.boards"},
    {result: "mesh.read"},
    {row: [
      {choose: "mesh.read.targets", by: "pick", label: "Destination"},
      {field: "mesh.send.channel"}, {field: "mesh.send.text"}, {press: "mesh.send"}
    ]},
    {result: "mesh.send"}, {result: "mesh.remove"}, {result: "mesh.clear"},
    {table: "mesh.read.rows"},
    {row: [{offer: "mesh.read.clear"}]}
  ]
});
