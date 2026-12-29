"use strict";

CCPanel.arrange("access", "gate", {
  says: Object.fromEntries(["gate.password", "gate.remove"].map(id => [id, result => result.words])),
  parts: [
    {omit: "gate.password"}, {omit: "gate.remove"},
    {result: "gate.read"},
    {row: [{field: "gate.password.new"}, {field: "gate.password.again"}, {field: "gate.password.current"},
      {offer: "gate.read.password"}, {offer: "gate.read.alone"}]},
    {row: [{field: "gate.remove.current"}, {offer: "gate.read.remove"}]}
  ]
});
