"""Read the current scanner run independently of the board editor."""

from flask import abort, request


def bind(services):
    def read(call):
        if request.get_json()["revision"] != call.document.revision:
            abort(409, "Reopen Scanner nodes to read the current run.")
        scanner = services.field.service("scanners")
        if scanner is None:
            abort(503, "Scanner status is unavailable.")
        run = scanner.status()
        registry = services.field.service("node_registry")
        boards = registry.snapshot() if registry is not None else ()
        names = [{"id": node.id, "name": node.name} for node in boards if node.id in run["nodes"]]
        return {"run": run, "nodes": names}

    return {"scanners.runStatus": read}
