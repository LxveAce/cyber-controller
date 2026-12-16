"""Local Quartermaster file previews and session imports."""

from functools import wraps
from io import BytesIO
from threading import Lock
from urllib.parse import unquote

from flask import request
from werkzeug.formparser import parse_form_data

from src.core import local_paths
from src.core.aircraft.files import preview_recovery
from src.integrations.quartermaster.importer import MAX_BYTES, Importer, ReviewRequired
from src.ui.web import gate_api
from src.ui.web.recon_api import _declared_length, _read_exactly

# Both save routes must recheck existing companions and publish without interleaving.
_commit_lock = Lock()


def register(app, ctx):
    def with_importer(view):
        @wraps(view)
        @gate_api.refusals
        def wrapped(*args, **kwargs):
            store = ctx.service("drive_store")
            if store is None:
                return {"error": "Drive storage is unavailable."}, 503
            try:
                return view(Importer(store), *args, **kwargs)
            except ReviewRequired as error:
                return {"error": str(error)}, 409
            except FileNotFoundError:
                return {"error": "File or folder missing. Select it again."}, 404
            except ValueError:
                return {"error": "Check the selection. Finish the drive or reopen setup and retry."}, 400
            except OSError:
                return {"error": "Could not read or save the import. Check local storage."}, 500
        return wrapped

    @app.route("/api/qm/import/state")
    @ctx.requires_auth
    @with_importer
    def qm_import_state(importer):
        state = importer.state()
        state["running"] = state["running"] or _commit_lock.locked()
        return state

    @with_importer
    def stage_file(importer, name, length):
        data = _read_exactly(request.environ["wsgi.input"], length)
        if data is None:
            return {"error": "Incomplete transfer. Select the file again."}, 400
        return importer.stage(name, data)

    @app.route("/api/qm/import/files", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf_header
    def qm_import_files():
        length = _declared_length(request.environ.get("CONTENT_LENGTH"))
        if length is None:
            return {"error": "The file must state its size."}, 411
        if length > MAX_BYTES:
            return {"error": "Choose a file up to 64 MiB."}, 413
        name = unquote(request.headers.get("X-Filename", "")) or request.args.get("name", "")
        if not local_paths.is_local_filename(name):
            return {"error": "Give the import file name without a folder or drive."}, 400
        return stage_file(name, length)

    @app.route("/api/qm/import/staged/<id>")
    @ctx.requires_auth
    @with_importer
    def qm_import_staged(importer, id):
        return importer.preview([id])["files"][0]

    @with_importer
    def staged_aircraft(importer, *, commit):
        length = _declared_length(request.environ.get("CONTENT_LENGTH"))
        if length is None:
            return {"error": "The selection must state its size."}, 411
        if length > MAX_BYTES:
            return {"error": "Choose a smaller group of files."}, 413
        if request.mimetype != "multipart/form-data":
            raise ValueError("expected file selection")
        _, fields, uploads = parse_form_data(
            request.environ, stream_factory=lambda **kwargs: BytesIO(),
            max_content_length=MAX_BYTES, max_form_parts=32, silent=False,
        )
        if fields or set(uploads) != {"files"}:
            raise ValueError("invalid selection")
        staged = []
        for upload in uploads.getlist("files"):
            if not upload.filename or not local_paths.is_local_filename(upload.filename):
                raise ValueError("invalid filename")
            staged.append((upload.filename, upload.read()))
        if not commit:
            return preview_recovery(staged, importer.store.list()).preview()
        with _commit_lock:
            plan = preview_recovery(staged, importer.store.list())
            if (request.headers.get("X-Confirm") != "true" or plan.conflicts or not plan.missing
                    or request.headers.get("X-Review") != plan.preview()["revision"]):
                raise ReviewRequired("Preview the selection again and confirm the missing files.")
            saved = plan.save(importer.store)
        ctx.audit("qm_aircraft_recovery", files=len(saved.files), rows=plan.accepted)
        return {"id": saved.id, "files": list(plan.missing)}

    @app.route("/api/qm/import/archive/preview", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf_header
    @gate_api.refusals
    def qm_archive_preview():
        gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "Aircraft files can be previewed")
        return staged_aircraft(commit=False)

    @app.route("/api/qm/import/archive/commit", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf_header
    @gate_api.refusals
    def qm_archive_commit():
        gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "Aircraft files can be recovered")
        return staged_aircraft(commit=True)

    @app.route("/api/qm/import/commit", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @with_importer
    def qm_import_commit(importer):
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return {"error": "Select the files to save together."}, 400
        with _commit_lock:
            session = importer.commit(body.get("staged_ids"), body.get("grouping"))
        ctx.audit("qm_import", files=len(session.files), rows=session.counts["rows"])
        return session.to_json()

    @with_importer
    def read_folder(importer, path):
        return importer.import_folder(path)

    @app.route("/api/qm/import/folder", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @gate_api.refusals
    def qm_import_folder():
        gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "A local folder can be read")
        path = gate_api.sent("path").get("path")
        if not local_paths.is_local_path(path, folder=True):
            return {"error": "Choose the full path to an import folder on this computer."}, 400
        return read_folder(path)

    @app.route("/api/qm/import/history")
    @ctx.requires_auth
    @with_importer
    def qm_import_history(importer):
        cursor = int(request.args.get("cursor", 0))
        limit = min(500, int(request.args.get("limit", 50)))
        if cursor < 0 or limit < 1:
            raise ValueError("invalid page")
        sessions = importer.history()[cursor:cursor + limit]
        rows = [dict(id=s.id, name=s.name, imported_at=s.stopped_at, counts=s.counts,
                     files=len(s.files)) for s in sessions]
        return dict(rows=rows, next_cursor=cursor + len(rows), dropped=0)
