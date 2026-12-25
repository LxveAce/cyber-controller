"""What a test of macro playback passes for the port it plays on when it plays to a stand-in
sender and not to a board: no port, a hold that holds nothing, and no firmware named."""
from __future__ import annotations

from contextlib import nullcontext

NO_BOARD = {"port": "", "hold": nullcontext, "firmware": ""}
