"""Wi-Fi channel centers and scanner security labels."""

_CENTERS = {
    "2.4": {**{n: 2407 + 5 * n for n in range(1, 14)}, 14: 2484},
    "5": {n: 5000 + 5 * n for n in range(1, 181)},
    "6": {n: 5935 if n == 2 else 5950 + 5 * n for n in range(1, 234)},
}
_CHANNELS = {
    mhz: (band, channel)
    for band, centers in _CENTERS.items()
    for channel, mhz in centers.items()
}


def channel_to_mhz(channel: int, band: str) -> int | None:
    if type(channel) is not int or not isinstance(band, str):
        return None
    return _CENTERS.get(band, {}).get(channel)


def mhz_to_channel(mhz: int) -> int | None:
    return _CHANNELS.get(mhz, ("", None))[1]


def band_of(mhz: int) -> str:
    return _CHANNELS.get(mhz, ("", None))[0]


AUTH_NAMES = dict(enumerate((
    "OPEN", "WEP", "WPA_PSK", "WPA2_PSK", "WPA_WPA2_PSK", "WPA2_ENTERPRISE",
    "WPA3_PSK", "WPA2_WPA3_PSK", "WAPI_PSK", "OWE", "WPA3_ENT_192",
    "WPA3_EXT_PSK", "WPA3_EXT_PSK_MIXED_MODE", "DPP", "WPA3_ENTERPRISE",
    "WPA2_WPA3_ENTERPRISE", "WPA_ENTERPRISE", "UNKNOWN",
)))
CIPHER_NAMES = {3: "TKIP", 4: "CCMP", 5: "CCMP+TKIP", 8: "GCMP", 9: "GCMP-256"}

_SUITES = (
    ("WPA-PSK", {2, 4}),
    ("WPA2-PSK", {3, 4, 7}),
    ("WPA2-EAP", {5, 10, 14, 15}),
    ("RSN-SAE", {6, 7, 11, 12}),
    ("RSN-OWE", {9}),
    ("RSN-DPP", {13}),
    ("WPA-EAP", {16}),
    ("RSN", {17}),
)


def wigle_auth(auth: int, pairwise: int, flags: int) -> str:
    cipher = CIPHER_NAMES.get(pairwise, "CCMP")
    mode = auth if auth in AUTH_NAMES else 17
    security = "[WEP]" if mode in (1, 8) else "".join(
        f"[{suite}-{cipher}]" for suite, modes in _SUITES if mode in modes
    )
    return security + ("[WPS][ESS]" if flags & 2 else "[ESS]")
