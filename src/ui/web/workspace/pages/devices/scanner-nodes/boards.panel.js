CCPanel.arrange("scanner-nodes", "boards", {parts: [
  {row: [
    {choose: "scanners.list.boards", by: "pick", label: "Board"},
    {field: "scanners.save.name"},
    {press: "scanners.save"}
  ]},
  {omit: "scanners.open"}, {omit: "scanners.close"},
  {omit: "scanners.identify"}, {omit: "scanners.stop"}, {omit: "scanners.restart"},
  {omit: "scanners.light"}, {omit: "scanners.bluetooth"},
  {omit: "scanners.remove"}, {omit: "scanners.restore"}
]});
