# Device catalog provenance

The initial device catalog is a first-party file with deliberately zero entries. It includes no third-party records or device capability claims. The exact file has SHA-256 `25754e69a3f0e8fca65aeef8c56d23cfa333c5108f0dd9bc79badaed855c6f3b`.

A successful read of this approved file returns an empty catalog. Missing, rejected, and unapproved files have distinct unavailable states. The loader checks the exact file digest before returning any rows.

For a populated asset, each row requires a stable source record ID, the SHA-256 of that record, and the applicable license identifier. Approval requires a review of the exact source records and redistribution rights before the loader can accept the new asset digest. Catalog entries describe passive reference data and confer no action permission.

The app resolves `data/recon/device_catalog.json` through `src.core.resources.resource_path`. The source and frozen distribution bindings for that exact location remain pending assembly review.
