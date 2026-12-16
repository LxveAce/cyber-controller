# Deterministic transcript replay

Use replay to run the same parser test more than once. The simulator strictly
validates the JSON scenario and passes complete text lines to the usual
connection callbacks. Time advances only when the test moves the clock.

It never opens serial ports, sockets, subprocesses, Docker, or hardware. A replay
snapshot is marked `parser_level_simulation`, `simulated=true`, and
`hardware_evidence=false`. It must not be presented as HIL, acquisition, incident,
boot, radio, or physical-delivery evidence.

## Review a saved scenario

In Offline Data, choose Transcript replay (simulated). Open a trusted JSON file or paste its contents and select Replay. The app sends the scenario to the Cyber Controller server. Keep secrets out of it. The timeline shows simulated events only.

## Safe use

Choose a directory you trust. Load fixtures only from that directory.

```python
from pathlib import Path

from src.core.transports import ReplayConnection, load_transcript

root = Path("tests/fixtures/transports")
transcript = load_transcript("lxveos-passive-v1.json", fixture_root=root)
connection = ReplayConnection(transcript)

lines = []
connection.on_line(lines.append)
connection.connect()
connection.write("status")       # matches an explicit simulated expectation
connection.advance_to(3)         # no sleep and no wall clock

assert connection.complete
evidence = connection.snapshot().to_dict()
```

`load_transcript` rejects paths outside its root, URL/device/UNC/ADS syntax,
traversal, expansion/glob syntax, non-files, and symlink/reparse traversal. For
generated in-memory test inputs, use `TransportTranscript.from_bytes(exact_bytes)`.

Do not attach a replay connection to Cyber Controller's live process-wide
`DeviceManager`. A synthetic discovery can enter `TargetPool`, and configured
`AutoRouter` rules could then address unrelated real devices. An integration test
must build a fresh, isolated manager/hub with no routing rules, never call probe,
and use an opaque `sim://` port. Production registration is intentionally not
wired in version 1.

## Version 1 contract

A version 1 transcript has this structure.

```json
{
  "schema": "CyberControllerTransportTranscript@1",
  "scenario_id": "example-scenario",
  "device": {
    "port": "sim://example/device-001",
    "firmware": "example",
    "name": "Synthetic example",
    "simulated": true
  },
  "connection": {
    "mode": "text",
    "baud": 115200,
    "encoding": "utf-8",
    "line_ending": "\n"
  },
  "basis": null,
  "events": [
    {"seq": 1, "at_ms": 0, "kind": "connect"},
    {"seq": 2, "at_ms": 0, "kind": "expect_text_write", "text": "status"},
    {"seq": 3, "at_ms": 1, "kind": "rx_line", "text": "DEVICE/1 ok synthetic=1"},
    {"seq": 4, "at_ms": 2, "kind": "disconnect", "reason": "scripted_end"}
  ]
}
```

The loader rejects unknown or duplicate keys at every level, JSON floats and
non-finite values, booleans used as integers, oversized integers, invalid UTF-8,
a BOM, escaped surrogate code points, controls, unbalanced lifecycle events, and
all configured byte/count/time limit violations. There are no includes, imports,
URLs, output paths, environment expansion, YAML, or executable expressions.

Number the events consecutively with `seq` starting at 1. Use integer `at_ms`
times. Two events can share a time, but time can't go backwards.

Start with a connect event at 0 ms. Receive and expected-write events require
an open connection. A new connection after `link_loss` or `device_reset` gets
a new incarnation number. End with a `scripted_end` disconnect. The loader
rejects `scripted_end` anywhere else.

Both `connect()` and an expected write pause the clock until the test acts.
`advance_to()` remembers the requested time and stops at either barrier.
`drain()` advances only far enough to process receive and disconnect events.
It stops at the same barriers.

Replay uses no sleeps, timers or background threads. A relative advance takes
exclusive control before it calculates the target time. An overlapping call
fails so neither time increment can silently replace the other.

Text writes use the same command normalization as the real text connection:
trailing CR/LF characters are removed and exactly the fixture-pinned terminator is
appended. Embedded C0/DEL controls are rejected before the simulated write. An
early, extra, disconnected, or unequal write is terminal, leaves the expectation
unconsumed, and reports only safe reason/length metadata. The raw runtime input is
bounded before terminator normalization, so newline padding cannot bypass the
command limit.

## Evidence boundary

`ReplayConnection.snapshot()` returns a frozen `ReplayEvidence`. Its JSON-safe
copy contains exact source-byte and canonical-transcript SHA-256 identities,
cursor/time/incarnation/state, an `in_flight` marker, payload-free event outcomes,
observer-error locations, and a domain-separated deterministic run checksum. It
contains no command, line, payload, exception message/type, wall time, filesystem
path, or physical delivery claim.

The run uses `integrity_model=unauthenticated_checksum`. Compare checksums
to spot serialization differences between test runs. A checksum can't
authenticate a run or prove that nobody changed it. Frozen dataclasses and
validation on admission protect against accidental changes. Code in the same
process can still use private attributes or `object.__setattr__`. For
attestation, obtain independently signed artifacts outside the process.

The replayer keeps the optional `basis` object and labels it
`verification=declared_unverified`. It doesn't check the supplied digest.

To pass, a run must consume every event through the final scripted disconnect.
Every callback must succeed and the replayer must accept all runtime input.
If a callback raises an ordinary exception, the next observer still runs,
but the test can't pass. If the run finishes the valid transcript after
rejecting input, the result is `input_rejected`.

A `BaseException`, a concurrent or nested drive, an unexpected write,
cancellation or an early manual disconnect ends the run without a pass.
You can still inspect the partial evidence.

Mismatch evidence records only the reason and expected/observed byte lengths. It
therefore distinguishes different lengths in the run hash while intentionally
making same-length wrong payloads indistinguishable. Observer callbacks execute
outside the metadata lock but under exclusive non-blocking drive ownership;
inspection is allowed, while nested or concurrent driving is rejected.
Snapshots are point-in-time records. A snapshot taken by a callback reports
`in_flight=true`; the final disconnect callback can therefore show
`blocked_on=settling` and `complete=false` until callback fanout and final status
calculation finish.

An RX result of `simulated_emission_claimed` means the replayer claimed the
scripted line for callbacks. It doesn't mean `delivered`. PASS confirms that
replay reached the end and no callback exception reached the replayer.
A parser, event bus, router or model update can still handle an error internally.
Check the resulting state separately in integration tests.

## What version 1 leaves out

Version 1 does not emulate incremental byte decoding, invalid UTF-8 replacement,
CR/LF coalescing, empty-line dropping, the real 64 KiB framing buffer, raw/binary
streams, serial timeouts, short/zero/invalid writes, flush uncertainty, adapter
reset behavior, or host/firmware timing. It therefore exposes neither
`write_receipt` nor raw-byte methods. Those require a separate contract and must
not borrow hardware-delivery labels from `SerialConnection`.
