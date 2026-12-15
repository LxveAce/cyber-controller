# Wireless node protocol W1.0

The host implements the protocol in `src/core/node_crypto.py` and `src/core/node_link.py`.
The firmware matches the host's frame format byte for byte. The host and node reject each
other's frames because they [use different keys](#keys-as-the-host-uses-them-today).

## Roles

```
  ┌────────┐   USB serial    ┌────────┐   ESP-NOW (2.4 GHz)   ┌────────┐
  │  host  │ ◀────────────▶ │ relay  │ ◀──────────────────▶ │  node  │
  │ (app)  │  base64 lines   │(gateway)│   raw frame bytes    │(sensor)│
  └────────┘                 └────────┘                       └────────┘
```

- The host keeps a separate 32-byte key for each node. The app uses `NodeLink` to seal
  commands and open replies.
- The relay is an ESP32 connected to the host over USB. It forwards sealed frames between
  serial and ESP-NOW. It holds no keys and cannot read the payload.
- Each remote ESP32 has a 32-byte key and a `node_id`. It checks incoming commands and
  seals its replies.

The relay broadcasts each command to all nodes. Only a node with the matching key can
authenticate it. The others drop the frame, so the relay needs no routing table.

## Sealed frame

The header fields use big-endian byte order, as in `node_crypto.py`.

```
+--------+------------+-----------+-------------+----------------------------+
| ver u8 | node_id u16| epoch u32 | counter u64 | AES-256-GCM(ciphertext‖tag)|
+--------+------------+-----------+-------------+----------------------------+
 \________________ 15-byte header (authenticated as AAD) _________________/
```

| Field | Bytes | Notes |
|-------|-------|-------|
| version | 1 | `1` for W1.0 |
| node_id | 2 | authenticated node identifier, excluded from the nonce |
| epoch | 4 | first part of the GCM nonce |
| counter | 8 | last part of the GCM nonce, increasing within each epoch |
| ciphertext+tag | n+16 | AES-256-GCM ciphertext followed by a 16-byte tag |

AES-256-GCM uses a 32-byte key per node and a 16-byte tag. The 96-bit nonce is
`epoch(4) ‖ counter(8)`. Never reuse a (key, nonce) pair. The sender increments the
counter for each frame and rotates the epoch on overflow.

The entire 15-byte header is additional authenticated data (AAD). Changing any field
invalidates the tag. The header and tag add 15 + 16 = 31 bytes. With the ESP-NOW
limit of 250 bytes, a frame carries up to **219 bytes** of plaintext.
A payload over 219 bytes is refused by the host, which does not fragment it.

Both receivers check for replays only after verifying the tag. The host uses a sliding
window (`ReplayWindow`). Within an epoch the node accepts only a higher counter.
The node keeps its receive history in memory and loses it on reboot.
Each node must hold its own key. Sharing a key across nodes risks nonce reuse and breaks
GCM's security guarantee.

The host splits the decrypted serial data at `\r` and `\n`. It passes on each non-empty
line just as it would for a wired device.

## Keys, as the host uses them today

The host derives a key for each direction so the two senders cannot use the same key
and nonce when their counters coincide (`src/core/node_link.py`).

- The two labels are `cc-node-link v1 host->node` and `cc-node-link v1 node->host`.
- `info = label | "|node=" | node_id as two bytes big-endian`.
- The key is HKDF-SHA256 (RFC 5869) over the node's key, with no salt and length 32.
- The host seals with the host-to-node key and opens with the node-to-host key.
  A compatible node must do the reverse.

The sketches in this folder do not do this yet. `node/node.ino` uses the raw key for both
directions. Each end silently drops the other end's frames when the tag check fails.

## Transport framing

On the serial link, each line contains `base64(frame)` followed by `\n`. Base64 avoids
embedded control characters, which the host rejects. The relay decodes base64 lines from
the host and converts replies from nodes to base64.

ESP-NOW carries up to 250 bytes of binary data and supplies the length. No base64
encoding is needed on the radio link. Adding or removing the base64 wrapper leaves the
sealed frame unchanged.

## Provisioning

The host creates and stores keys locally (`src/core/node_provision.py`). They never travel
over the air. Each node needs the same `node_id` and 32-byte key that the host has on file.
The app cannot export that key or write it to a node. Every copy of `node/node.ino`
contains the same placeholder.
