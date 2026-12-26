from src.core.flash_core import FirmwareProfile

MAY_STAND: frozenset[str] = frozenset({
    "GenericProfile",
    "MarauderProfile",
    "CustomLocalProfile",
    "FlockYouProfile",
    "OuiSpyProfile",
    "SkySpyProfile",
    "AirTagScannerProfile",
    "CytNgProfile",
    "RtlAmeba8720Profile",
    "BlueJammerBw16Profile",
    "MomentumProfile",
    "UnleashedProfile",
})


def classes_under(base: type) -> set[str]:
    names = set()
    pending = base.__subclasses__()
    while pending:
        cls = pending.pop()
        pending.extend(cls.__subclasses__())
        if cls.__module__.startswith("src."):
            names.add(cls.__name__)
    return names


def test_flash_core_holds_these_classes_and_no_other() -> None:
    assert classes_under(FirmwareProfile) == MAY_STAND
