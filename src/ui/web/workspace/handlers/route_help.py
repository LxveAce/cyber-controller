"""Read bundled Help documents or point to the topic drawn by Settings."""

from flask import abort

from src.ui.web.help_api import read_bundled


def bind(services):
    def document(call):
        try:
            text = read_bundled(call.command["id"].removeprefix("help."))
        except (OSError, UnicodeDecodeError):
            abort(503, "This document is not in this copy of the app.")
        return {"kind": "helpText", "title": call.command["label"], "text": text}

    def topic(call):
        return {"kind": "helpText", "title": call.command["label"],
                "text": "Settings > Help shows this topic."}

    return {
        "help.guide": document,
        "help.howto": document,
        "help.recon": document,
        "help.terms": document,
        "help.user": document,
        "help.parity": topic,
        "help.shortcuts": topic,
        "help.layout": topic,
        "help.credits": topic,
        "help.about": topic,
    }
