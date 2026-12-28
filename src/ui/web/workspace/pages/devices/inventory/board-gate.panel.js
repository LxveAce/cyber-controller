"use strict";

const commands = ["unlock", "identify", "name", "takeBack", "putAside"].map(name => `boardGate.${name}`);

CCPanel.arrange("inventory", "board-gate", {
  says: Object.fromEntries(commands.map(id => [id, result => result.words])),
  parts: commands.map(id => ({omit: id}))
});
