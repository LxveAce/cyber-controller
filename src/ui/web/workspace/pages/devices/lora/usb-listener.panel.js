"use strict";

CCPanel.arrange("lora", "usb-listener", {
  steps: ["lora.radios"],
  says: {"lora.radios": () => "", "lora.listen": () => "", "lora.stop": () => ""},
  parts: [
    {row: [{press: "lora.stop"}, {press: "lora.radios"}]},
    {result: "lora.radios"},
    {text: results => results[results["lora.radios"]?.running ? "lora.listen" : "lora.stop"]?.reason || ""},
    {row: [{choose: "lora.radios.choices", by: "start", label: "USB radio"},
      {field: "lora.listen.country"}, {field: "lora.listen.plan"},
      {field: "lora.listen.lorawan"}, {press: "lora.listen"}]},
    {result: "lora.listen"}, {result: "lora.stop"}
  ]
});
