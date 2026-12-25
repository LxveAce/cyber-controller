import subprocess
import sys
import threading

import pytest

from tests.workspace.script_lines import lines_of

MEBIBYTE = 1 << 20


def started(source, **pipes):
    return subprocess.Popen([sys.executable, "-c", source], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, encoding="utf-8", **pipes)


def within(seconds, work):
    """Run *work* on a thread and say whether it ended in time, so a wait that never ends
    fails this test and does not hold the run."""
    done = threading.Thread(target=work, daemon=True)
    done.start()
    done.join(seconds)
    return not done.is_alive()


def test_lines_come_in_order_and_end_with_the_output():
    with started("print('one'); print('two'); print('three')") as script:
        assert list(lines_of(script)) == ["one\n", "two\n", "three\n"]
        assert script.wait(timeout=10) == 0


def test_a_script_that_fills_its_output_while_it_is_written_to_still_ends():
    # The script prints far more than a pipe holds before it reads anything, and the test
    # answers its first line with far more than a pipe holds.
    source = (
        "import sys\n"
        f"for _ in range({MEBIBYTE // 64}): sys.stdout.write('x' * 63 + '\\n')\n"
        "sys.stdout.flush()\n"
        "reply = sys.stdin.readline()\n"
        "print(len(reply))\n"
    )
    seen = []

    def drive():
        with started(source) as script:
            for line in lines_of(script):
                seen.append(line)
                if len(seen) == 1:
                    print("y" * MEBIBYTE, file=script.stdin, flush=True)
            seen.append(script.wait(timeout=10))

    assert within(60, drive)
    assert len(seen) == MEBIBYTE // 64 + 2
    assert seen[-2:] == [f"{MEBIBYTE + 1}\n", 0]


def test_a_script_that_prints_nothing_is_ended_and_said_to_be_silent():
    with started("import time; time.sleep(120)") as script:
        with pytest.raises(AssertionError, match="printed nothing for 0.5 s"):
            list(lines_of(script, quiet_s=0.5))
        assert script.wait(timeout=10) != 0


def test_a_test_that_stops_reading_early_can_still_leave_the_script():
    # The script ends only when its input closes, and it is still printing nothing then.
    source = "import sys\nprint('first', flush=True)\nsys.stdin.read()\n"
    left = []

    def leave_early():
        with started(source) as script:
            assert next(lines_of(script)) == "first\n"
        left.append(script.returncode)

    assert within(30, leave_early)
    assert left == [0]


def test_output_that_cannot_be_read_fails_with_the_readers_own_error():
    # The script goes on waiting for its input, so it ends only if it is ended.
    source = (
        "import sys\n"
        "sys.stdout.buffer.write(b'\\xff\\xfe\\n')\n"
        "sys.stdout.flush()\n"
        "sys.stdin.read()\n"
    )
    with started(source) as script:
        with pytest.raises(UnicodeDecodeError):
            list(lines_of(script))
        assert script.wait(timeout=10) != 0
