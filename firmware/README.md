# Wireless node firmware

The app and remote ESP32 sensors share a frame format.
The two ends do not yet use the same keys: see Status below.

- **[`relay/`](relay/)** bridges USB serial and ESP-NOW. It forwards sealed frames without reading them.
  Written, not usable with the app yet.
- **[`node/`](node/)** uses a 32-byte key and a `node_id`. It verifies commands, tracks replays
  until reboot and seals replies with AES-256-GCM. Written, not usable with the app yet.

The frame in [`PROTOCOL.md`](PROTOCOL.md) matches `src/core/node_crypto.py` byte for byte.
The keys do not match yet.

## Status

Wireless nodes cannot be used yet. The app cannot put a key into a node, and the node firmware in
firmware/node does not use the keys the app uses, so no message gets through.

- The host derives a key for each direction with HKDF-SHA256. On the board,
  the node seals and opens with the raw key. Each end rejects the other's frames.
- The app has no way to write a key into a node.

The relay is not the cause. It holds no key and only moves frames.

## What the tests cover

Both sketches follow the W1.0 frame format. The node sketch records a successful
compile with `arduino-cli` and the ESP32 toolchain. The relay still needs a compile check.
Neither sketch has been verified on hardware.

The Python tests model the relay's base64 conversion and compare the node's
AES-256-GCM frames and replay checks with the host using a shared raw test key
(`tests/test_relay_frame_roundtrip.py`, `tests/test_node_contract.py`).
`tests/test_node_firmware_agreement.py` shows where communication fails.
The model rejects the host's command and the host rejects the model's reply.

## Hardware checks still needed

1. Compile against ESP32 Arduino core 2.x
   (`arduino-cli compile --fqbn esp32:esp32:esp32 relay` and `... node`).
2. Give the node a key. There is no way yet to take a key out of the app, so this cannot be done with the
   app. The placeholder `NODE_KEY`/`NODE_ID` in `node/node.ino` is the same in every copy of the sketch:
   never ship it.
3. Once both ends use matching keys, flash a relay and a node. Check that a command and its
   reply make a round trip through the host's `NodeLink`.
4. On ESP32 core 3.x, update the ESP-NOW receive callback signature as noted in each sketch.
