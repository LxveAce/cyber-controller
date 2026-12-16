from __future__ import annotations

import asyncio
import math
import subprocess
import sys


async def _icmp(address: str, timeout: float) -> bool:
    if sys.platform == "win32":
        args = ["ping", "-n", "1", "-w", str(max(1, int(timeout * 1000))), address]
    else:
        args = ["ping", "-c", "1", "-W", str(max(1, math.ceil(timeout))), address]
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        return await asyncio.wait_for(proc.wait(), timeout + 1) == 0
    except (OSError, TimeoutError):
        return False
    finally:
        if proc is not None and proc.returncode is None:
            proc.kill()
            await proc.wait()
