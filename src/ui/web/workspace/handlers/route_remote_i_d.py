"""Read one synthetic sample in the local Offline data document."""

from flask import abort, request

from ...offline_metadata_api import remote_id_summary


def bind(services):
    def decode(call):
        if request.get_json()["revision"] != call.document.revision:
            abort(409, description="Offline data changed. Choose the sample again.")
        sample = call.request["sample"]
        if len(sample) > 4096 or not sample.isascii():
            abort(400, description="Use an ASCII sample up to 4 KiB.")
        shared = call.request["shared"]
        return dict(remote_id_summary(sample, shared=shared), shared=shared)

    decode.classify = lambda call: ({"READ"}, set())
    return {"offline.remoteId": decode}
