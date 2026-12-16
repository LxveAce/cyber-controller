"""Keep the public UI choices wired to their launchers.

In tests/rows/ui_launch_choices/app.json use
    [{"table":"launchers","choice":"sample","launcher":"_launch_sample"}]
"""

from src import app
from tests.rows_loader import Rows


def test_ui_choices_select_the_expected_launchers():
    expected = {
        "desktop": app._launch_desktop,
        "web": app._launch_web,
        "terminal": app._launch_terminal,
    }
    rows = Rows(__file__, launchers="choice launcher")
    for choice, row in rows.additions("launchers", expected, "choice").items():
        launcher = vars(app).get(row["launcher"])
        assert callable(launcher), row
        expected[choice] = launcher
    rows.check(app._LAUNCHERS, expected, lambda choice: rows.hint(
        "app", "launchers", choice=choice, launcher=app._LAUNCHERS[choice].__name__))
    assert app._LAUNCHERS == expected
    assert app._UI_LEGACY["qt"] == "desktop"
