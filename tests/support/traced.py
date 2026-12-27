"""Run a trace that can interrupt an exception handler."""

import sys
from concurrent.futures import ThreadPoolExecutor


def run_traced(call, trace):
    # On Python 3.12 an interrupt from the trace can leave the thread handling
    # the original exception even after the call ends. Give each call its own thread.
    def run():
        previous = sys.gettrace()
        sys.settrace(trace)
        try:
            return call()
        finally:
            sys.settrace(previous)

    with ThreadPoolExecutor(max_workers=1) as worker:
        return worker.submit(run).result()
