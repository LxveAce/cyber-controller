"""A stand-in for a RuView sensing server, for tests and headless journeys.

It answers on loopback with the shapes and the rules of the real server at ``ruvnet/RuView``
commit ``ce8d296``, as far as this app uses them: the Host check, the token, the read routes for
status, info, the latest reading, nodes, vital signs and recordings, and the recorder. It was
written from the reading of the server source in the takeover notes, and nothing here was
compared with a running server. The routes for models, calibration, training, pose and mesh are
not built: nothing in the app calls them yet.

    with FakeRuView() as fake:
        client.read_status(Server(fake.url))

A test changes the public attributes to get the reply it needs.
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "[::1]")
PRIVACY_KEYS = frozenset({
    "vital_signs", "breathing_rate_bpm", "heart_rate_bpm", "heartrate_bpm", "hr_bpm", "br_bpm",
    "enhanced_breathing", "keypoints", "pose_keypoints", "joints_m"})
VERSION = "0.3.5"
READS = ("/health/version", "/health/ready", "/api/v1/status", "/api/v1/info",
         "/api/v1/sensing/latest", "/api/v1/nodes", "/api/v1/vital-signs",
         "/api/v1/recording/list")
COMMANDS = ("/api/v1/recording/start", "/api/v1/recording/stop")
ABSTAINED = "fresh explicit calibration with exactly one occupant and qualified evidence required"


def _without_private(value):
    if isinstance(value, dict):
        return {key: _without_private(item) for key, item in value.items()
                if key not in PRIVACY_KEYS}
    if isinstance(value, list):
        return [_without_private(item) for item in value]
    return value


class FakeRuView:
    """One fake server. Start it with :meth:`start` or use it in a ``with`` block."""

    def __init__(self, *, token: str = "", allowed_hosts: tuple[str, ...] = ()) -> None:
        self.token = token
        self.allowed_hosts = tuple(allowed_hosts)
        self.source, self.source_state = "simulated", "synthetic"
        self.tick = 42
        #: ``fresh``, ``stale`` or ``no_data``: the three shapes of the latest reading.
        self.latest_mode = "fresh"
        self.nodes: list[dict] = []
        self.vitals: dict = {}
        self.privacy = False
        #: Recording id to its listing. The server lists a file still being written too.
        self.recordings: dict[str, dict] = {}
        self.recording_current_id: str | None = None
        self.internal_error = False
        #: Seconds to wait before any answer. Longer than the client waits is "never answers".
        self.stall = 0.0
        #: Paths answered with HTTP 500.
        self.broken: set[str] = set()
        #: Paths whose work is done and whose connection is then closed with no answer.
        self.lost: set[str] = set()
        #: Path to a (status, body bytes) answered instead of the route's own reply.
        self.instead: dict[str, tuple[int, bytes]] = {}
        #: Path to a (status, body bytes) answered once the route's work is done, in place of
        #: its reply.
        self.after: dict[str, tuple[int, bytes]] = {}
        #: Paths whose work is done and whose answer then waits until the fake stops.
        self.late: set[str] = set()
        #: Every request that passed the Host check and the token, as (method, path).
        self.requests: list[tuple[str, str]] = []
        #: Called with the id a start asks for, before the start does anything: another program
        #: that recorded under a name after the app read the list.
        self.between = None
        self._started_at = 0.0
        self._server: ThreadingHTTPServer | None = None
        self._release = threading.Event()
        self._lock = threading.Lock()

    def start(self, port: int = 0) -> str:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args) -> None:
                pass

            def do_GET(self) -> None:
                fake._handle(self, "GET")

            def do_POST(self) -> None:
                fake._handle(self, "POST")

            def do_DELETE(self) -> None:
                fake._handle(self, "DELETE")

        self._release.clear()
        self._server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, args=(0.01,), daemon=True).start()
        return self.url

    def stop(self) -> None:
        self._release.set()
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    @property
    def port(self) -> int:
        assert self._server is not None, "the fake is not running"
        return self._server.server_address[1]

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def __enter__(self) -> FakeRuView:
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop()

    def count(self, path: str) -> int:
        with self._lock:
            return sum(1 for _method, seen in self.requests if seen == path)

    def _handle(self, handler: BaseHTTPRequestHandler, method: str) -> None:
        length = int(handler.headers.get("Content-Length") or 0)
        raw = handler.rfile.read(length) if length else b""
        if self.stall:
            self._release.wait(self.stall)
        path = handler.path.split("?", 1)[0]
        status, content_type, body = self._answer(handler, method, path, raw)
        if path in self.late:
            self._release.wait()
        if path in self.lost or path in self.late:
            handler.close_connection = True
            return
        if path in self.after:
            status, body = self.after[path]
        handler.send_response(status)
        handler.send_header("Content-Type", content_type)
        handler.send_header("Content-Length", str(len(body)))
        handler.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        handler.end_headers()
        handler.wfile.write(body)

    def _answer(self, handler, method: str, path: str, raw: bytes) -> tuple[int, str, bytes]:
        text = "text/plain; charset=utf-8"
        host = handler.headers.get("Host")
        if host is None:
            return 400, text, b"missing Host header\n"
        name = host.rsplit(":", 1)[0] if not host.endswith("]") else host
        if name not in LOOPBACK_HOSTS and host not in self.allowed_hosts \
                and name not in self.allowed_hosts:
            return 421, text, (
                b"Host header not in allowlist (DNS-rebinding defense). Set --allowed-host "
                b"<name[:port]> or SENSING_ALLOWED_HOSTS=<comma-list> to permit this hostname.\n")
        open_path = path in ("/", "/ui") or path.startswith(("/ui/", "/health", "/oauth/"))
        if self.token and not open_path:
            scheme, _, supplied = (handler.headers.get("Authorization") or "").partition(" ")
            if scheme.lower() != "bearer" or supplied != self.token:
                return 401, text, (b"missing or invalid bearer token (set Authorization: "
                                   b"Bearer <RUVIEW_API_TOKEN>)\n")
        with self._lock:
            self.requests.append((method, path))
        if path in self.instead:
            status, body = self.instead[path]
            return status, "application/json", body
        if path in self.broken:
            return 500, text, b"internal server error\n"
        if path.startswith("/api/v1/recording/") and path not in READS + COMMANDS:
            # No HTTP method reaches the delete route in this server version.
            return 404, text, b""
        if path not in READS + COMMANDS:
            return 404, text, b""
        if (method == "GET") != (path in READS):
            return 405, text, b""
        if path == "/api/v1/recording/start":
            if "application/json" not in (handler.headers.get("Content-Type") or ""):
                return 415, text, b"Expected request with `Content-Type: application/json`"
            try:
                sent = json.loads(raw.decode("utf-8"))
            except ValueError:
                return 400, text, b"Failed to parse the request body as JSON"
            reply = self._start(sent)
        elif path == "/api/v1/recording/stop":
            reply = self._stop()
        else:
            reply = self._read(path)
        if self.privacy:
            reply = _without_private(reply)
        return 200, "application/json", json.dumps(reply).encode("utf-8")

    def _read(self, path: str) -> dict:
        if path == "/health/version":
            return {"version": VERSION, "name": "wifi-densepose-sensing-server",
                    "backend": "rust+axum+ruvector"}
        if path in ("/health/ready", "/api/v1/status"):
            return {
                "status": "ready", "source": self.source, "source_state": self.source_state,
                "waiting_for_frames": self.source_state == "disconnected",
                "last_frame_age_ms": None if self.source_state == "disconnected" else 40,
                "trust": {"node_positions": {}, "last_witness": None, "effective_class": None,
                          "demoted": False, "recalibration_recommended": False,
                          "raw_outputs_suppressed": False, "engine_error_count": 0,
                          "phase_fusion": None},
                "node_positions": {"configured_node_ids": [], "default_position": [0.0, 0.0, 1.5],
                                   "default_position_node_ids": []},
            }
        if path == "/api/v1/info":
            return {"version": VERSION, "environment": "production", "backend": "rust",
                    "source": self.source,
                    "features": {"wifi_sensing": True, "pose_estimation": True,
                                 "signal_processing": True, "ruvector": True, "streaming": True}}
        if path == "/api/v1/sensing/latest":
            if self.latest_mode == "no_data":
                return {"status": "no data yet"}
            if self.latest_mode == "stale":
                return {"status": "stale", "age_ms": 15000.0, "source": self.source}
            return {
                "type": "sensing_update", "timestamp": 1794445200.123, "source": self.source,
                "tick": self.tick,
                "nodes": [{"node_id": 1, "rssi_dbm": -40.0, "position": [2.0, 0.0, 1.5],
                           "amplitude": [0.5] * 56, "subcarrier_count": 56}],
                "features": {"mean_rssi": -40.0, "variance": 0.8, "motion_band_power": 0.12,
                             "breathing_band_power": 0.03, "dominant_freq_hz": 0.25,
                             "change_points": 2, "spectral_power": 1.4},
                "classification": {"motion_level": "present_still", "presence": True,
                                   "confidence": 0.82},
                "signal_field": {"grid_size": [1, 1, 1], "values": [0.0]},
                "vital_signs": {"breathing_rate_bpm": None, "heart_rate_bpm": None},
                "age_ms": 38.0,
            }
        if path == "/api/v1/nodes":
            return {"nodes": list(self.nodes), "total": len(self.nodes)}
        if path == "/api/v1/vital-signs":
            published = bool(self.vitals)
            values = {"breathing_rate_bpm": None, "heart_rate_bpm": None,
                      "breathing_confidence": None, "heartbeat_confidence": None,
                      "signal_quality": None, **self.vitals}
            return {
                "vital_signs": values,
                "authority": "explicit_calibration" if published else "abstained",
                "abstention_reason": None if published else ABSTAINED,
                "buffer_status": {"breathing_samples": 0, "breathing_capacity": 300,
                                  "heartbeat_samples": 0, "heartbeat_capacity": 150},
                "source": self.source, "tick": self.tick,
            }
        return {"recordings": [
            {"id": name, "name": name, "path": f"data/recordings/{name}.jsonl",
             "status": "completed", **listing}
            for name, listing in self.recordings.items()]}

    def _failure(self) -> dict:
        return {"error": "internal_error", "correlation_id": "0123456789abcdef", "success": False}

    def _start(self, sent) -> dict:
        wanted = sent.get("id") if isinstance(sent, dict) else None
        if self.between is not None:
            self.between(wanted)
        if self.internal_error:
            return self._failure()
        if self.recording_current_id is not None:
            return {"error": "recording already in progress", "success": False,
                    "recording_id": self.recording_current_id}
        name = wanted if isinstance(wanted, str) else f"rec_{int(time.time())}"
        # The server creates the file without looking (`File::create` at main.rs:8493 of
        # ce8d296): a recording of that name is overwritten.
        self.recordings[name] = {"size_bytes": 0, "frames": 0, "modified_epoch": int(time.time())}
        self.recording_current_id, self._started_at = name, time.monotonic()
        return {"success": True, "recording_id": name,
                "watermark": "SYNTHETIC" if self.source_state == "synthetic" else None}

    def _stop(self) -> dict:
        if self.internal_error:
            return self._failure()
        if self.recording_current_id is None:
            return {"error": "no recording in progress", "success": False}
        name, self.recording_current_id = self.recording_current_id, None
        seconds = int(time.monotonic() - self._started_at)
        frames = max(1, seconds * 10)
        self.recordings[name] = {"size_bytes": frames * 433, "frames": frames,
                                 "modified_epoch": int(time.time())}
        return {"success": True, "recording_id": name, "duration_secs": seconds}
