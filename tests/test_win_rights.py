"""The helper that tests of Windows access lists read them and the process token with."""
from __future__ import annotations

import os

import pytest

from tests.support import win_rights

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows access lists")

# Every account holds this one, and nothing here depends on it.
HELD = "SeIncreaseWorkingSetPrivilege"


def test_a_privilege_is_turned_off_and_put_back():
    before = win_rights.privilege_is_on(HELD)
    with win_rights.privilege(HELD, on=True):
        assert win_rights.privilege_is_on(HELD)
        with win_rights.privilege(HELD, on=False):
            assert not win_rights.privilege_is_on(HELD)
        assert win_rights.privilege_is_on(HELD)
    assert win_rights.privilege_is_on(HELD) == before


def test_the_right_to_restore_files_is_off_whether_or_not_the_account_holds_it():
    with win_rights.privilege(win_rights.RESTORE, on=False):
        assert not win_rights.privilege_is_on(win_rights.RESTORE)


def test_an_access_list_names_the_same_account_short_or_whole():
    whole = win_rights.full_sid("LA")
    assert win_rights.full_sid(whole) == whole
    assert win_rights.allowed(f"D:P(A;OICI;FA;;;LA)(A;;FA;;;{whole})(A;;FA;;;SY)") == {
        whole, "S-1-5-18"}
