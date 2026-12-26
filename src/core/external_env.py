"""Environment for programs outside the application bundle."""
from collections.abc import Mapping


def external_env(environ: Mapping[str, str], *, platform: str, frozen: bool) -> dict[str, str]:
    child = dict(environ)
    if frozen and platform.startswith("linux"):
        if "LD_LIBRARY_PATH_ORIG" in child:
            child["LD_LIBRARY_PATH"] = child["LD_LIBRARY_PATH_ORIG"]
        else:
            child.pop("LD_LIBRARY_PATH", None)
    return child
