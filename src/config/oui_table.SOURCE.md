# Source of `oui_table.tsv.gz`

The gzipped table contains sorted `PREFIX<TAB>Organization` rows from the IEEE MAC address
registry. `src/core/oui.py` uses the prefix to look up the registered organization.

MA-L prefixes have 6 hexadecimal digits (24 bits), MA-M prefixes have 7 (28 bits) and
MA-S prefixes have 9 (36 bits). The lookup tries 36 bits first, then 28, then 24.
This gives a sub-block's owner priority over the administrator of the enclosing /24 block.

## Source and attribution

The assignments come from the IEEE Registration Authority via Wireshark's `manuf` file
at <https://www.wireshark.org/download/automated/data/manuf>. Wireshark builds it with
`tshark -G manuf` from the IEEE registry. The IEEE site blocks automated `.csv` access.
The script prefers the full organization name from the third column. If that field is
empty or missing, it uses the short name from the second column.

The copy retrieved on 2026-07-23 contains 57,700 entries (39,549 MA-L, 6,487 MA-M and 11,664 MA-S).

## Refresh the table

From the project root, run `python scripts/gen_oui_table.py --manuf path/to/manuf`.
The table contains only `prefix → organization` assignments. It omits device addresses.
Wireshark, nmap and aircrack-ng also bundle these registry assignments.
Cyber Controller redistributes this factual registry data with attribution to IEEE.

To update the lookup at runtime, load a fresh `manuf` file with `oui.load_manuf(path)`
for all prefix lengths or use `oui.load_ieee_csv(path)` for an MA-L CSV file.
Neither requires a rebuild.
