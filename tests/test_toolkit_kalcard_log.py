import pytest

from src.core.toolkit.kalcard_board import kalcard_reference
from src.core.toolkit.kalcard_log import check_kalcard_log
from src.core.wardrive import WIGLE_HEADER


def _survey(position):
    return (
        "WigleWifi-1.6,appRelease=Piglet,board=C5,device=KALCARD\n"
        f"{WIGLE_HEADER}\n"
        "02:00:00:00:00:01,ExampleNetwork,[ESS],2026-01-01 12:00:00,"
        f"1,2412,-60,{position},10,5,,,WIFI\n"
    )


@pytest.mark.parametrize("position", ["12.3456,-45.6789", ",", "0,0"])
def test_wigle_rows_cannot_establish_piglet_provenance(position):
    data = _survey(position)
    result = check_kalcard_log(data, module="C5", filename="Piglet-C5.csv")
    assert result.status == "unsupported"
    assert "Piglet export writer" in result.reason
    assert "GPS positions and rows were not checked" in result.reason
    assert result == check_kalcard_log(data.encode(), module="C5", filename="renamed.txt")
    assert "ExampleNetwork" not in repr(result)
    assert "02:00:00:00:00:01" not in repr(result)
    assert "12.3456" not in repr(result)


def test_user_selection_is_independent_of_a_conflicting_build_label():
    data = _survey("12.3456,-45.6789")
    result = check_kalcard_log(data, module="XIAO ESP32-S3", filename="Piglet-C5.csv")
    assert result.module_context == kalcard_reference("S3")
    assert result.status == "unsupported"
    assert result.reason == check_kalcard_log(data, module="C5").reason
    assert check_kalcard_log(data).module_context == kalcard_reference(None)


def test_untrusted_labels_and_binary_data_stay_out_of_the_result():
    result = check_kalcard_log(
        b"\xffprivate contents", module="C5" + " " * 1000, filename="private.csv"
    )
    assert result.status == "unsupported"
    assert result.module_context == kalcard_reference(None)
    assert "private" not in repr(result)
