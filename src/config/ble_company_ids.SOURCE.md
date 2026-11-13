# ble_company_ids.tsv.gz — source & attribution

Bundled lookup table mapping a 16-bit Bluetooth SIG **Company Identifier** → the registering company name,
used by `src/core/ble_numbers.py` to label BLE advertisers (e.g. `76` → "Apple, Inc.").

- **Format:** gzipped TSV, one row per company: `HEX4<TAB>name` (e.g. `004C\tApple, Inc.`), 4-hex uppercase key.
- **Entries:** 3998 (as generated 2026-07-23).
- **Upstream:** the public **Bluetooth SIG Assigned Numbers** (Company Identifiers), via
  [`NordicSemiconductor/bluetooth-numbers-database`](https://github.com/NordicSemiconductor/bluetooth-numbers-database)
  `v1/company_ids.json`.
- **License:** BSD 3-Clause, Copyright (c) 2019 - 2020, Nordic Semiconductor ASA. The upstream `LICENSE` file
  is reproduced in full at the end of this note, and this note ships beside the table in every build and in
  the wheel, because that licence asks a redistribution to carry it. Upstream's `package.json` says `MIT`; the
  `LICENSE` file is the text followed here. The underlying identifiers are published by the Bluetooth SIG as
  public assigned numbers.
- **Retrieved:** 2026-07-23.

## Refresh

Re-download `v1/company_ids.json` from the upstream repo and regenerate:

```python
import json, gzip
j = json.load(open("company_ids.json", encoding="utf-8"))
with gzip.open("src/config/ble_company_ids.tsv.gz", "wt", encoding="utf-8") as f:
    for e in sorted(j, key=lambda e: e["code"]):
        name = (e.get("name") or "").strip()
        if name:
            f.write("%04X\t%s\n" % (e["code"] & 0xFFFF, name))
```

Policy (same as the OUI table): resolve only a known id; an unknown/unparseable id returns "" — never a
fabricated vendor.

## Upstream licence

The `LICENSE` file of `NordicSemiconductor/bluetooth-numbers-database`, as it stood on 2026-11-13:

```text
Copyright (c) 2019 - 2020, Nordic Semiconductor ASA
All rights reserved.

Redistribution and use in source and binary forms, with or without modification, are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this list of conditions and the following disclaimer.

2. Redistributions in binary form must reproduce the above copyright notice, this list of conditions and the following disclaimer in the documentation and/or other materials provided with the distribution.

3. Neither the name of Nordic Semiconductor ASA nor the names of its contributors may be used to endorse or promote products derived from this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY, AND FITNESS FOR A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL NORDIC SEMICONDUCTOR ASA OR CONTRIBUTORS BELIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```
