"""Read the signed-in user's display preferences for Appearance."""

from .wire_appearance import _appearance, _read


def bind(services):
    def reload(call):
        return _appearance(_read(call))

    return {"appearance.reload": reload}
