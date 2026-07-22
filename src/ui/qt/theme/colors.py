"""Use LxveAce violet for branding and interactive controls. Reserve green for live,
connected or ready states such as serial output and online indicators.
"""

BG_DEEP = "#0d1117"
BG_SURFACE = "#161b22"
BG_CARD = "#1c2128"
BG_INPUT = "#2d333b"

BORDER = "#30363d"

TEXT_PRIMARY = "#e6edf3"
TEXT_MUTED = "#8b949e"
TEXT_DIM = "#6e7681"
TEXT_DISABLED = "#484f58"

# LxveAce violet
ACCENT = "#a371f7"        # primary interactive/brand accent (tabs, focus, selection, titles)
ACCENT_BRIGHT = "#c9a3ff"  # emphasis / hover
ACCENT_DIM = "#6e40c9"     # pressed / dim

SUCCESS = "#3fb950"
WARNING = "#f0883e"
ALERT = "#d29922"
ERROR = "#f85149"
ERROR_BRIGHT = "#ff6a60"  # error hover / emphasis
INFO = "#58a6ff"
TERMINAL = "#7ee787"  # live serial-output text (soft green on the deep background)

FONT_MONO = '"JetBrains Mono", "Cascadia Code", "Consolas", monospace'
FONT_SANS = '"Segoe UI", "Inter", sans-serif'

# apply_theme substitutes these colors for the token placeholders in cyber_dark.qss.
PALETTE = {
    "BG_DEEP": BG_DEEP, "BG_SURFACE": BG_SURFACE, "BG_CARD": BG_CARD, "BG_INPUT": BG_INPUT,
    "BORDER": BORDER, "TEXT_PRIMARY": TEXT_PRIMARY, "TEXT_MUTED": TEXT_MUTED, "TEXT_DIM": TEXT_DIM,
    "TEXT_DISABLED": TEXT_DISABLED, "ACCENT": ACCENT, "ACCENT_BRIGHT": ACCENT_BRIGHT,
    "ACCENT_DIM": ACCENT_DIM, "SUCCESS": SUCCESS, "WARNING": WARNING, "ALERT": ALERT,
    "ERROR": ERROR, "ERROR_BRIGHT": ERROR_BRIGHT, "INFO": INFO, "TERMINAL": TERMINAL,
}
