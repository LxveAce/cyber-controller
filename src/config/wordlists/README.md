# Bundled WPA wordlists

Cyber Controller includes three wordlists for offline WPA dictionary checks.
The `wordlist_manager` catalog also lists larger downloads, such as rockyou.
The app checks their integrity when it downloads them.

| File | Lines |
|---|---|
| `probable-v2-wpa-top62.txt` | 62 |
| `probable-v2-wpa-top4800.txt` | 4,800 |
| `10k-most-common.txt` | 10,000 |

## Attribution

Sourced verbatim from **SecLists** (https://github.com/danielmiessler/SecLists), MIT License,
at pinned commit `acfed0cf1eecc1f8b412c8cd5085c3090494a1fa`. Each file's SHA-256 is pinned in
`src/core/wordlist_manager.py` (`CATALOG`); the bundled copies were fetched from that commit and
verified against those hashes.

SecLists is © its contributors. The [MIT License](SecLists-LICENSE.md) for this subset matches
[Daniel Miessler's upstream notice](https://github.com/danielmiessler/SecLists/blob/acfed0cf1eecc1f8b412c8cd5085c3090494a1fa/LICENSE).
