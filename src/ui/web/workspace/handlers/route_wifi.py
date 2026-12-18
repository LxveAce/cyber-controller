"""Local desktop network settings and reviewed destination checks."""

from flask import abort

from src.core.uploads import connectivity


def bind(services):
    def status(call):
        return {"kind": "wifiStatus", "local": connectivity.local_status()}

    def setup(call):
        return {"kind": "wifiSetup", "requested": connectivity.open_setup()}

    def classify(call):
        if call.request["service"] not in connectivity.DESTINATIONS:
            abort(400, "Choose a listed upload destination.")
        return {"SHARES"}, set()

    def subjects(call):
        return ("upload:" + call.request["service"],)

    def review(call):
        label, url = connectivity.DESTINATIONS[call.request["service"]]
        return (f"Ask {label} for a response at {url}. The service can see your public IP "
                "address. This sends no files, network names or account keys.")

    def check(call):
        return connectivity.check(call.request["service"])

    check.classify = classify
    check.subjects = subjects
    check.review = review
    return {"preferences.wifiStatus": status, "preferences.wifiSetup": setup,
            "preferences.wifiCheck": check}
