"""Keep the public UI choices wired to their launchers."""

from src import app


def test_ui_choices_select_the_expected_launchers():
    assert app._LAUNCHERS == {
        "desktop": app._launch_desktop,
        "web": app._launch_web,
    }
    assert app._UI_LEGACY["qt"] == "desktop"
