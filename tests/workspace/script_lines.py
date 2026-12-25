"""Read what a helper script prints while the test is also writing to it.

A test that drives a browser script answers each line the script prints by writing a reply to
the script's input. Both ends are pipes that hold a few thousand bytes. Node writes to its
output without going back to its loop, so while it waits for room there it reads nothing, and
a test that is writing a large reply at that moment waits for it for ever. Reading the output
on a thread of its own keeps room in that pipe whatever the test is doing.
"""
import queue
import threading

_END = object()


def lines_of(script, quiet_s=120.0):
    """Each line *script* prints, in order, until its output ends.

    *script* is a ``subprocess.Popen`` whose output is a pipe. Its ``stdout`` is taken from it
    and belongs to the reading thread from here on.

    Raises:
        AssertionError: Nothing came for *quiet_s* seconds. The script is ended first.
        Exception: Whatever reading the output raised, a line that is not text in the script's
            encoding for one. Nothing drains the output after that, so the script is ended first.
    """
    # Leaving the script's ``with`` block closes each pipe it still holds, and closing one that
    # another thread is reading waits for that read. The thread closes it when the output ends.
    output, script.stdout = script.stdout, None
    lines = queue.Queue()

    def pump():
        try:
            with output:
                for line in output:
                    lines.put(line)
        except Exception as error:
            lines.put(error)
        finally:
            lines.put(_END)

    threading.Thread(target=pump, name="script output", daemon=True).start()
    while True:
        try:
            line = lines.get(timeout=quiet_s)
        except queue.Empty:
            script.kill()
            raise AssertionError(f"the script printed nothing for {quiet_s:g} s") from None
        if line is _END:
            return
        if isinstance(line, Exception):
            script.kill()
            raise line
        yield line
