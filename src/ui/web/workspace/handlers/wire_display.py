"""Filter the current authorized table using the same evaluator as the grid."""

from ..kit.query import evaluate


def bind(services):
    def display(call):
        table = call.document.table
        return evaluate({
            "expression": call.request["expression"], "sort": [], "limit": 500,
            "cursor": None, "revision": table.revision, "tableRef": call.document_id,
        }, table).get_json()

    # The expression is parsed only by DisplayQuery over the authorized table.
    display.classify = lambda call: ({"READ"}, set())
    return {"context.filter": display}
