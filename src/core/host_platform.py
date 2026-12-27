"""Read the host system without running a version command when Windows WMI is unavailable."""

import ctypes
import logging
import platform
import sys


def system() -> str:
    return "Windows" if sys.platform == "win32" else platform.system()


def _native_machine(kernel) -> str:
    # IsWow64Process2 reports the host even for an x64 process emulated on ARM64.
    query = getattr(kernel, "IsWow64Process2", None)
    if query is not None:
        word = ctypes.c_ushort
        query.argtypes = (ctypes.c_void_p, ctypes.POINTER(word), ctypes.POINTER(word))
        query.restype = ctypes.c_int
        process, native = word(), word()
        if not query(-1, ctypes.byref(process), ctypes.byref(native)):
            raise ctypes.WinError(ctypes.get_last_error())
        return {0x014C: "x86", 0x01C4: "ARM", 0x0200: "ia64",
                0x8664: "AMD64", 0xAA64: "ARM64"}.get(native.value, "unknown")

    # Older Windows uses PROCESSOR_ARCHITECTURE codes in the first word of SYSTEM_INFO.
    class SystemInfo(ctypes.Structure):
        _fields_ = [("architecture", ctypes.c_ushort), ("reserved", ctypes.c_ushort),
                    ("page_size", ctypes.c_uint32), ("min_address", ctypes.c_void_p),
                    ("max_address", ctypes.c_void_p), ("processor_mask", ctypes.c_size_t),
                    ("processors", ctypes.c_uint32), ("processor_type", ctypes.c_uint32),
                    ("granularity", ctypes.c_uint32), ("level", ctypes.c_ushort),
                    ("revision", ctypes.c_ushort)]

    info = SystemInfo()
    kernel.GetNativeSystemInfo.argtypes = (ctypes.POINTER(SystemInfo),)
    kernel.GetNativeSystemInfo.restype = None
    kernel.GetNativeSystemInfo(ctypes.byref(info))
    return {0: "x86", 5: "ARM", 6: "ia64", 9: "AMD64", 12: "ARM64"}.get(info.architecture, "unknown")


def machine() -> str:
    if sys.platform != "win32":
        return platform.machine()
    try:
        return _native_machine(ctypes.WinDLL("kernel32", use_last_error=True))
    except OSError:
        logging.getLogger(__name__).exception("Could not read the native Windows architecture")
        return "unknown"


def description() -> str:
    """Keep the diagnostic report's Windows release, build and service pack spelling."""
    if sys.platform != "win32":
        return platform.platform()
    version = sys.getwindowsversion()
    # platform_version can reflect the kernel DLL's base build instead of the OS build.
    number = version.major, version.minor, version.build
    if version.product_type == 1:
        releases = (((10, 0, 22000), "11"), ((10, 0, 0), "10"), ((6, 3, 0), "8.1"),
                    ((6, 2, 0), "8"), ((6, 1, 0), "7"))
    else:
        releases = (((10, 0, 26100), "2025Server"), ((10, 0, 20348), "2022Server"),
                    ((10, 0, 17763), "2019Server"), ((10, 0, 0), "2016Server"),
                    ((6, 3, 0), "2012ServerR2"), ((6, 2, 0), "2012Server"))
    release = next((name for minimum, name in releases if number >= minimum), "unknown")
    service = f"SP{version.service_pack_major}"
    if version.service_pack_minor:
        service += f".{version.service_pack_minor}"
    return f"Windows-{release}-{version.major}.{version.minor}.{version.build}-{service}"
