# Wireless node firmware

Firmware for the ESP32 boards that make up Cyber Controller's wireless node system. The host side (sealing,
anti-replay, provisioning, the Nodes UI) is in the app and covered by tests; this is the other end of the
link. The two ends do not yet use the same keys: see Status below.

- **[`relay/`](relay/)** — the USB-tethered gateway. Bridges the host's serial link to ESP-NOW. Holds no
  keys and does no crypto; it just moves frames. Written, not usable with the app yet.
- **[`node/`](node/)** — the remote sensor board. Holds its own 32-byte key + `node_id`, unseals commands (dropping
  forged or replayed frames) and seals its output with on-device AES-256-GCM. Written, not usable with the
  app yet.

The wire contract both ends implement is in **[`PROTOCOL.md`](PROTOCOL.md)** — read that first. The frame it
describes matches `src/core/node_crypto.py` byte for byte. The keys do not match yet.

## Status

Wireless nodes cannot be used yet. The app cannot put a key into a node, and the node firmware in
firmware/node does not use the keys the app uses, so no message gets through.

- The host derives two keys from a node's key by HKDF-SHA256, one for each direction. This firmware does not:
  the node seals and opens with the raw key, so each end drops every frame of the other.
- The app has no way to write a key into a node.

The relay is not the cause. It holds no key and only moves frames.

## Before relying on the firmware on hardware

Both sketches are a **real implementation** of the frame in the W1.0 protocol, but they have **not been
compiled or flashed here**: this build environment has no `arduino-cli`/ESP32 toolchain, and no board was
available to test on. Treat them as reviewed-against-spec, not hardware-validated. What *is* verified: the
frame each sketch implements — the relay's base64↔frame transcode and the node's AES-256-GCM envelope +
anti-replay — is unit-tested in Python against the real host crypto (`tests/test_relay_frame_roundtrip.py`,
`tests/test_node_contract.py`). The keys are not: `tests/test_node_firmware_agreement.py` shows that a
command from the host does not reach a model of the node, and that a line from the node does not reach the
host.

1. Compile against ESP32 Arduino core 2.x
   (`arduino-cli compile --fqbn esp32:esp32:esp32 relay` and `... node`).
2. Give the node a key. There is no way yet to take a key out of the app, so this cannot be done with the
   app. The placeholder `NODE_KEY`/`NODE_ID` in `node/node.ino` is the same in every copy of the sketch:
   never ship it.
3. Flash a relay + a node and confirm a round-trip frame against the host `NodeLink`.
4. On ESP32 core 3.x, update the ESP-NOW receive-callback signature (noted in each sketch).

Once a round-trip is confirmed on hardware, this note should be updated to say so.
