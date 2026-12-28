"use strict";

CCPanel.arrange("evidence", "finder", {parts: [
  {row: ["stop", "reset", "colder", "hotter"].map(name => ({press: "finder." + name}))},
  {omit: "finder.pin"}
]});
