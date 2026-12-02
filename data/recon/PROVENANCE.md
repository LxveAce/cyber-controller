# Device catalog provenance

`device_catalog.json` is a first-party file for passive device reference data. Its `entries` array is empty. It names no devices and makes no claims about what any device can do.

The file has SHA-256 `25754e69a3f0e8fca65aeef8c56d23cfa333c5108f0dd9bc79badaed855c6f3b`. Check it against `device_catalog.json` beside this note.

`device_catalog.schema.json` describes the format. A future entry must include a source record ID, that record's SHA-256 digest, and a licence identifier. The schema also requires an entry ID, a label, and a device family.

Cyber Controller does not read this catalog yet.
