"""src/security/recovery_code.py: the code's form, what is accepted when it is typed, and that a
typing mistake is told from a wrong code."""
from __future__ import annotations

import math
import re

import pytest

from src.security import recovery_code as rc


def test_a_code_is_seven_groups_of_four_from_an_alphabet_with_no_look_alikes():
    code = rc.new_code()

    assert re.fullmatch(r"([0-9A-HJKMNP-TV-Z]{4}-){6}[0-9A-HJKMNP-TV-Z]{4}", code), code
    assert not set("ILOU") & set(rc.ALPHABET) and len(set(rc.ALPHABET)) == 32
    assert rc.RANDOM_CHARS * math.log2(len(rc.ALPHABET)) == 130


def test_two_codes_are_not_the_same_and_each_gives_its_own_secret():
    first, second = rc.new_code(), rc.new_code()

    assert first != second
    assert rc.secret(first) != rc.secret(second)
    assert rc.secret(first) == first.replace("-", "").encode("ascii")
    assert len(rc.secret(first)) == 28


def test_a_code_is_read_however_it_was_typed():
    code = rc.new_code()
    plain = code.replace("-", "")

    for typed in (code, plain, code.lower(), code.replace("-", " "), "  " + code + "  ",
                  plain[:14] + " \t " + plain[14:],
                  code.replace("0", "O").replace("1", "I"), code.replace("1", "l").lower()):
        assert rc.secret(typed) == rc.secret(code), typed


def test_one_wrong_character_anywhere_is_caught_as_a_mistake():
    # Ten check bits catch 1023 slips in 1024. Over every position and every other character of
    # two codes, a handful may pass by chance. None may be more than that.
    missed = tried = 0
    for code in (rc.new_code().replace("-", ""), rc.new_code().replace("-", "")):
        for at in range(rc.LENGTH):
            for other in rc.ALPHABET:
                if other == code[at]:
                    continue
                tried += 1
                slipped = code[:at] + other + code[at + 1:]
                assert rc.looks_like_one(slipped)
                missed += rc.secret(slipped) is not None
    assert tried == 2 * 28 * 31 and missed <= 12, f"{missed} of {tried} slips were not caught"


def test_two_characters_swapped_are_caught_as_a_mistake():
    code = rc.new_code().replace("-", "")
    swaps = [code[:at] + code[at + 1] + code[at] + code[at + 2:]
             for at in range(rc.LENGTH - 1) if code[at] != code[at + 1]]

    assert sum(rc.secret(swapped) is not None for swapped in swaps) <= 1


@pytest.mark.parametrize("typed", [
    "", "hunter2", "correct horse battery staple", "7KQ2-M9XA-04TZ",
    "7KQ2M9XA04TZHC3DV8NP6YRWB1EFAA", "7KQ2-M9XA-04TZ-HC3D-V8NP-6YRW-B1E!",
    "7KQ2-M9XA-04TZ-HC3D-V8NP-6YRW-B1EU", None, 7, b"7KQ2", "-" * 500])
def test_what_is_not_a_code_gives_no_secret_and_does_not_look_like_one(typed):
    assert rc.secret(typed) is None
    assert rc.looks_like_one(typed) is False


def test_a_mistyped_code_looks_like_one_and_gives_no_secret():
    code = rc.new_code().replace("-", "")
    wrong = next(code[:-1] + other for other in rc.ALPHABET if other != code[-1])

    assert rc.looks_like_one(wrong) is True and rc.secret(wrong) is None
    assert rc.looks_like_one(code) is True and rc.secret(code) is not None
