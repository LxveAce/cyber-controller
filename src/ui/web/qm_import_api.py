"""Local Quartermaster file previews and session imports."""

from functools import wraps
from urllib.parse import unquote

from flask import request

from src.core import local_paths
from src.integrations.quartermaster.importer import MAX_BYTES, Importer, ReviewRequired
from src.ui.web import gate_api
from src.ui.web.recon_api import _declared_length, _read_exactly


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
        return importer.state()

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

    @app.route("/api/qm/import/commit", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @with_importer
    def qm_import_commit(importer):
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return {"error": "Select the files to save together."}, 400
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
