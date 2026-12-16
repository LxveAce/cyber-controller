"""Offline KALCARD board and log provenance reference."""

_SOURCE = (
    "https://github.com/valleytechsolutions/KALCARD/blob/"
    "f2e3b43045fadd39cf6c597b0d4a2ee925f63311"
)

_MODULES = {
    "C5": "The guide lists a published Piglet binary for C5 and a C5 source build.",
    "C6": "The guide lists only a Piglet source build for XIAO_ESP32C6.",
    "S3": "The guide lists only a Piglet source build for XIAO_ESP32S3.",
}


def kalcard_reference(module: str | None) -> str:
    """Return plain text for a fitted XIAO module, identified by name or short code."""
    name = module.strip().upper() if isinstance(module, str) else ""
    key = name.removeprefix("XIAO ").removeprefix("ESP32-")
    if key in _MODULES:
        target = f"XIAO ESP32-{key}. {_MODULES[key]}"
    else:
        target = "Unknown module. The label does not identify a single XIAO in the guide."

    return (
        "KALCARD is a board design with connections for GPS, microSD and an OLED display.\n"
        "Hamspiced / Midwest Gadgets LLC maintains Piglet firmware separately.\n"
        f"{target}\n"
        "Piglet can write WiGLE CSV logs. The board choice alone cannot identify the log "
        "writer or confirm flash support.\n"
        "The hardware license is CC BY-NC-SA 4.0. Firmware rights are unverified.\n"
        f"{_SOURCE}/README.md#L36-L49\n"
        f"{_SOURCE}/docs/FIRMWARE.md#L1-L15\n"
        f"{_SOURCE}/LICENSE"
    )
