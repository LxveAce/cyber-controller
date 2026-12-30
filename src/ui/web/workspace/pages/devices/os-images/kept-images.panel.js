"use strict";

CCPanel.arrange("os-images", "kept-images", {
  unknown: {"os-images.delete-kept": "Deletion unconfirmed. Refresh kept images to check."},
  parts: [
    {row: [{press: "os-images.kept"}]},
    {result: "os-images.delete-kept"},
    {result: "os-images.kept"},
    {table: "os-images.kept.images"}
  ]
});
