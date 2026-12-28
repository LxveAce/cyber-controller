"""Open a shell on this computer from the dock's terminal and send it one reviewed line at a time.

The app publishes the shell only when it was started with the host shell on, for this computer
alone. A shell belongs to the socket that the open request names and to the sign-in that
confirmed it. The binding of a shell is told to that socket and to nothing else, so neither the
reply here nor the audit holds it. What the shell prints reaches the page by the socket.
"""

import hashlib
import unicodedata

from flask import abort, current_app, make_response

from src.core.host_shell import Wrote

LONGEST = 256
ONE_LINE = f"A host command is one line of at most {LONGEST} characters."
NO_SHELL = "No shell is open on this computer for this page. Nothing was sent."
CHANGED = "The shell on this page changed. Nothing was started."
ENDED = "The shell has ended. Nothing was sent."
UNKNOWN = "The line may have reached the shell. Read its output before sending it again."
RUNS_AS = "It runs as the user this app runs as."


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()[:16]


def host_shell():
    return current_app.extensions["cc_host_shell"]


def bind(_services):
    def open_shell(call):
        still = host_shell().open(*(call.request[key] for key in ("socket", "bindingId", "openId")))
        return {"kind": "hostShell", "open": still}

    def opened_on(call):
        socket = call.request["socket"]
        running = host_shell().seat(socket)
        if running != call.request["bindingId"]:
            abort(409, description=CHANGED)
        return "host-socket:" + digest(socket), "host-shell:" + (digest(running) if running
                                                                 else "none")

    def open_words(call):
        if not call.request["bindingId"]:
            return f"This computer. A shell starts on it.\n{RUNS_AS}"
        return ("This computer. The running shell is ended.\nA new one takes its place.\n"
                f"{RUNS_AS}\nA program the old shell started\nmay go on running.")

    def send_line(call):
        wrote = host_shell().line(call.request["bindingId"], call.request["line"])
        if wrote is Wrote.CLOSED:
            abort(409, description=ENDED)
        if wrote is Wrote.UNCERTAIN:
            # Not a refusal: the page says the outcome is unknown.
            abort(make_response({"error": UNKNOWN, "interrupted": True}, 503))
        return {"kind": "hostLine"}

    def one_line(call):
        line = call.request["line"]
        if (not line.strip() or len(line) > LONGEST
                or any(unicodedata.category(letter) == "Cc" for letter in line)):
            abort(400, description=ONE_LINE)
        return {"ADMIN"}, set()

    def sent_to(call):
        binding = call.request["bindingId"]
        if not host_shell().state(binding):
            abort(409, description=NO_SHELL)
        return ("host-shell:" + digest(binding),)

    open_shell.classify = lambda call: ({"ADMIN"}, set())
    open_shell.subjects, open_shell.review = opened_on, open_words
    send_line.classify, send_line.subjects = one_line, sent_to
    send_line.review = lambda call: ("This computer. The line goes to the shell\n"
                                     f"opened from this page.\n{RUNS_AS}")
    return {"terminal.reopen": open_shell, "terminal.run": send_line}
