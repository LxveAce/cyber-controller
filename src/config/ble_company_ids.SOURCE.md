# Source of ble_company_ids.tsv.gz

The table maps each 16-bit Bluetooth SIG Company Identifier to the registered company.
`src/core/ble_numbers.py` uses it to label BLE advertisers. For example, `76` maps to "Apple, Inc.".

- Each row in the gzipped TSV has the form `HEX4<TAB>name`, as in `004C\tApple, Inc.`.
  The key uses 4 uppercase hexadecimal digits.
- The table contains 3998 entries as of 2026-07-23.
- The Bluetooth SIG publishes Company Identifiers in its Assigned Numbers.
  The table uses the copy in
  [`NordicSemiconductor/bluetooth-numbers-database`](https://github.com/NordicSemiconductor/bluetooth-numbers-database)
  `v1/company_ids.json`.
- **License:** BSD 3-Clause, Copyright (c) 2019 - 2020, Nordic Semiconductor ASA. The upstream `LICENSE` file
  is reproduced in full at the end of this note, and this note ships beside the table in every build and in
  the wheel, because that licence asks a redistribution to carry it. Upstream's `package.json` says `MIT`; the
  `LICENSE` file is the text followed here. The underlying identifiers are published by the Bluetooth SIG as
  public assigned numbers.
- Retrieved on 2026-07-23.

## Refresh the table

Download `v1/company_ids.json` from the upstream repository. Save it as company_ids.json
in the project root and run the following Python code there.

```python
import json, gzip
j = json.load(open("company_ids.json", encoding="utf-8"))
with gzip.open("src/config/ble_company_ids.tsv.gz", "wt", encoding="utf-8") as f:
    for e in sorted(j, key=lambda e: e["code"]):
        name = (e.get("name") or "").strip()
        if name:
            f.write("%04X\t%s\n" % (e["code"] & 0xFFFF, name))
```

As with the OUI table, the lookup returns an empty string for an unknown or invalid identifier.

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
