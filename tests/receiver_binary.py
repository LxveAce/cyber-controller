import os
import sys


def binary(folder, name="rtl_test"):
    folder.mkdir(exist_ok=True)
    path = folder / (name + ".exe" if os.name == "nt" else name)
    header = b"\xcf\xfa\xed\xfe" if sys.platform == "darwin" else b"\x7fELF"
    if os.name == "nt":
        header = b"MZ" + bytes(58) + (64).to_bytes(4, "little") + b"PE\0\0"
    path.write_bytes(header)
    path.chmod(0o700)
    return path
