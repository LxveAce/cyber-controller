"use strict";

CCPanel.arrange("access", "usb-key", {
  says: {"gate.key": result => result.words},
  parts: [{omit: "gate.key"}, {row: [{field: "gate.key.current"}]}]
});
