"""Quartermaster mesh summaries and compressed snapshots."""

import calendar
import csv
import gzip
import io
import json
import re
import time
import zlib
from datetime import datetime, timezone

from ..field.codec import csv_field, epoch, filename, integer, number
from ..field.mesh import MeshPeer

MESH_HEADER = (
    "Network", "NodeID", "Name", "ShortName", "Role", "FirstSeen", "LastSeen", "Heard",
    "StrongestRSSI", "StrongestSNR", "Hops",
    "ClosestRSSI", "ClosestLatitude", "ClosestLongitude", "ClosestAccuracy", "ClosestTime",
    "FurthestRSSI", "FurthestLatitude", "FurthestLongitude", "FurthestAccuracy", "FurthestTime",
    "OwnLatitude", "OwnLongitude", "OwnTime",
)
_FORMAT = "quartermaster-mesh-1"
_MAX_BYTES = 64 * 1024 * 1024
_UTC = "%Y-%m-%d %H:%M:%S"


def _entry(peer: MeshPeer) -> dict:
    row = {key: getattr(peer, key) for key in
           ("network", "node_id", "name", "first_seen", "last_seen", "heard")}
    for key in ("short_name", "role", "public_key", "reported"):
        if value := getattr(peer, key):
            row[key] = value
    if best := peer.best:
        row.update(rssi=round(best.rssi, 1), snr=round(best.snr, 2))
        if best.hops is not None:
            row["hops"] = best.hops
    for key in ("closest", "furthest"):
        point = getattr(peer, key)
        if point and point.lat is not None and point.lon is not None:
            row[key] = dict(lat=round(point.lat, 7), lon=round(point.lon, 7),
                            accuracy=point.accuracy_m, time=point.time_utc, hops=point.hops,
                            rssi=round(point.rssi, 1), snr=round(point.snr, 2))
    return row


def _date(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).strftime(_UTC)


def _summary(row):
    cells = [csv_field(row.get(key, "")) for key in
             ("network", "node_id", "name", "short_name", "role")]
    cells.extend((_date(row["first_seen"]), _date(row["last_seen"]), str(row["heard"])))
    if "rssi" in row:
        cells.extend((f"{row['rssi']:.1f}", f"{row['snr']:.2f}", str(row.get("hops", ""))))
    else:
        cells.extend([""] * 3)
    for key in ("closest", "furthest", "reported"):
        point = row.get(key)
        if not point:
            cells.extend([""] * (3 if key == "reported" else 5))
            continue
        if key != "reported":
            cells.append(f"{point['rssi']:.1f}")
        cells.extend((f"{point['lat']:.7f}", f"{point['lon']:.7f}"))
        if key != "reported":
            cells.append(csv_field(point["accuracy"]))
        cells.append(_date(point["time"]))
    return ",".join(cells)


def write_mesh_files(nodes, listened, stem) -> dict[str, bytes]:
    if isinstance(nodes, dict):
        nodes = nodes.values()
    rows = [_entry(n if isinstance(n, MeshPeer) else MeshPeer.from_json(n)) for n in nodes]
    if not rows:
        return {}
    filename(stem)
    plan = [label for label in listened if label.lower().startswith(("meshtastic", "meshcore"))]
    doc = dict(app="CC", format=_FORMAT, now=time.time(), listened=plan, nodes=rows)
    raw = json.dumps(doc, separators=(",", ":"), allow_nan=False).encode()
    summary = ",".join(MESH_HEADER) + "\n" + "\n".join(map(_summary, rows)) + "\n"
    return {f"{stem}.mesh.csv": summary.encode(), f"{stem}.mesh.json.gz": gzip.compress(raw)}


def _peer(row):
    def label(key, limit):
        value = row.get(key)
        if not isinstance(value, str):
            return ""
        return "".join(c for c in value if c.isprintable()).strip()[:limit]

    key = row.get("public_key")
    if not isinstance(key, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", key):
        key = ""
    fields = dict(network=row["network"], node_id=row["node_id"].lower(),
                  name=label("name", 40), short_name=label("short_name", 8), role=label("role", 16),
                  public_key=key, origin="import", via_mqtt=False,
                  first_seen=epoch(row["first_seen"]), last_seen=epoch(row["last_seen"]),
                  heard=integer(row["heard"], 1), reported=row.get("reported"))
    if fields["first_seen"] > fields["last_seen"]:
        raise ValueError("reversed mesh times")
    for name in ("closest", "furthest"):
        if (point := row.get(name)) is not None:
            if not isinstance(point, dict) or point.get("lat") is None or point.get("lon") is None:
                raise ValueError("invalid mesh location")
            fields[name] = dict(point, accuracy_m=point.get("accuracy"), time_utc=point["time"])
    if "rssi" in row or "snr" in row or "hops" in row:
        # The summary has no best timestamp. Use a matching sighting or the last reception.
        hops = row.get("hops")
        signal = dict(rssi=number(row["rssi"]), snr=number(row["snr"]),
                      hops=integer(hops) if hops is not None else None)
        fields["best"] = dict(signal, time_utc=fields["last_seen"])
        for name in ("closest", "furthest"):
            point = fields.get(name)
            if point and all(point.get(k) == v for k, v in signal.items()):
                fields["best"] = point
                break
    return MeshPeer.from_json(fields)


def read_mesh_gz(data: bytes) -> list[MeshPeer]:
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
            raw = stream.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            raise ValueError("mesh file too large")
        doc = json.loads(raw)
    except (OSError, EOFError, zlib.error, RecursionError) as exc:
        raise ValueError("invalid compressed mesh file") from exc
    if not isinstance(doc, dict) or doc.get("format") != _FORMAT or not isinstance(doc.get("nodes"), list):
        raise ValueError("invalid mesh file")
    epoch(doc.get("now"))
    peers = []
    for row in doc["nodes"]:
        if not isinstance(row, dict) or not isinstance(row.get("node_id"), str):
            continue
        try:
            peers.append(_peer(row))
        except (ValueError, KeyError, TypeError):
            continue
    return peers


def _seconds(cell):
    return calendar.timegm(datetime.strptime(cell, _UTC).timetuple())


def _from_summary(row):
    data = dict(network=row["Network"], node_id=row["NodeID"], name=row["Name"],
                short_name=row["ShortName"], role=row["Role"], heard=int(row["Heard"]),
                first_seen=_seconds(row["FirstSeen"]), last_seen=_seconds(row["LastSeen"]))
    if row["StrongestRSSI"] or row["StrongestSNR"] or row["Hops"]:
        data.update(rssi=float(row["StrongestRSSI"]), snr=float(row["StrongestSNR"]),
                    hops=int(row["Hops"]) if row["Hops"] else None)
    for prefix, key in (("Closest", "closest"), ("Furthest", "furthest"), ("Own", "reported")):
        if not any(value for name, value in row.items() if name.startswith(prefix)):
            continue
        point = dict(lat=float(row[prefix + "Latitude"]), lon=float(row[prefix + "Longitude"]),
                     time=_seconds(row[prefix + "Time"]))
        if key != "reported":
            # CSV carries only the summary SNR and no per-location hop counts.
            accuracy = row[prefix + "Accuracy"]
            point.update(rssi=float(row[prefix + "RSSI"]), snr=data["snr"],
                         accuracy=float(accuracy) if accuracy else None)
        data[key] = point
    return _peer(data)


def read_mesh_csv(text: str) -> list[MeshPeer]:
    reader = csv.reader(io.StringIO(text.lstrip("\ufeff"), newline=""))
    if tuple(next(reader, ())) != MESH_HEADER:
        raise ValueError("invalid mesh header")
    peers = []
    for cells in reader:
        try:
            peers.append(_from_summary(dict(zip(MESH_HEADER, cells, strict=True))))
        except (ValueError, KeyError, OverflowError, OSError):
            continue
    return peers
