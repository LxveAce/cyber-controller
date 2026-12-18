"""Local review of one recorded test course, independent of live receivers."""

from flask import abort, request

from src.core.alerts.finder import review_trail


def bind(services):
    def review(call):
        if request.get_json()["revision"] != call.document.revision:
            abort(409, description="The map changed. Reopen Trails.")
        try:
            return review_trail(call.request["recording"],
                                overview=call.command["id"] == "trails.resetBeacon")
        except ValueError as error:
            abort(400, description=str(error))

    review.classify = lambda call: ({"READ"}, set())
    return {"trails.reviewBeacon": review, "trails.resetBeacon": review}
