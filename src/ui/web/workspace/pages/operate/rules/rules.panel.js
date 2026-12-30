"use strict";

CCPanel.arrange("rules", "rules", {
  steps: ["rules.list"],
  says: Object.fromEntries(["list", "add", "enable", "enableLab", "enableIllegal", "off", "allOff", "remove"]
    .map(name => ["rules." + name, () => ""])),
  parts: [
    {row: [{press: "rules.allOff"}, {press: "rules.list"}]},
    {result: "rules.allOff"},
    {result: "rules.off"},
    {result: "rules.enable"},
    {result: "rules.remove"},
    {result: "rules.list"},
    {row: [{field: "rules.add.name"}, {field: "rules.add.port"}, {field: "rules.add.sends"}]},
    {row: [{field: "rules.add.kind"}, {field: "rules.add.contains"}, {field: "rules.add.weakest"},
      {field: "rules.add.wait"}, {press: "rules.add"}]},
    {text: () => "{mac}, {ssid} and {channel} in a line are filled in from the target. A target type, name " +
      "or signal left empty takes any. A wait left empty is 30 s."},
    {result: "rules.add"}
  ]
});
