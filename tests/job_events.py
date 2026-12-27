"""Collect the events one page at this computer receives."""

from src.ui.web.crack_file_api import HERE


def local_events(events):
    def emit(name, payload=None, *, to=None, **options):
        if to in (None, HERE):
            events.append((name, payload))

    return emit
