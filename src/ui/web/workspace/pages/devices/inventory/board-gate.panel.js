"use strict";

const outcome = result => result.words;

CCPanel.arrange("inventory", "board-gate", {
  says: {"boardGate.unlock": outcome, "boardGate.putAside": outcome},
  parts: [{omit: "boardGate.unlock"}, {omit: "boardGate.putAside"}]
});
