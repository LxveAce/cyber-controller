/*
 * Cyber Controller ESP32 relay (W1.0)
 *
 * USB serial carries one base64 frame per line, terminated by '\n'.
 * ESP-NOW carries the same sealed bytes without base64, up to 250 bytes.
 *
 * The relay broadcasts commands without a routing table. Only a node with
 * the matching key can verify the tag. The relay holds no keys and cannot
 * read the payload. See ../PROTOCOL.md and src/core/node_crypto.py for
 * the AES-256-GCM frame and the current host and node key mismatch.
 *
 * This sketch has not been compiled, flashed or validated on hardware here.
 * Review against ../PROTOCOL.md before flashing.
 *
 * Target ESP32 Arduino core 2.x. On core 3.x the first argument of
 * onEspNowRecv changes to `const esp_now_recv_info_t *`.
 */
#include <WiFi.h>
#include <esp_now.h>
#include <esp_wifi.h>
#include "mbedtls/base64.h"

static const uint8_t BROADCAST[6]   = {0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};
static const uint8_t ESPNOW_CHANNEL = 1;      // relay + nodes must agree on one fixed channel
static const size_t  MAX_FRAME      = 250;    // ESP-NOW payload MTU (== node_crypto.ESP_NOW_MTU)
static const size_t  MAX_LINE       = 512;    // 250 bytes encode to 336 base64 characters
static const size_t  B64_OUT        = 356;    // leave room for the encoder's trailing NUL

static char   lineBuf[MAX_LINE];
static size_t lineLen = 0;

// ESP-NOW supplies a byte count. The frame can contain embedded zeroes.
void onEspNowRecv(const uint8_t *mac, const uint8_t *data, int len) {
  (void)mac;
  if (len <= 0 || (size_t)len > MAX_FRAME) return;   // never forward an over-MTU/empty frame
  uint8_t out[B64_OUT];
  size_t olen = 0;
  if (mbedtls_base64_encode(out, sizeof(out), &olen, data, (size_t)len) != 0) return;
  Serial.write(out, olen);
  Serial.write('\n');
}

// A line can fit in lineBuf but still decode to more than the ESP-NOW limit.
static void handleLine(const char *b64, size_t n) {
  if (n == 0) return;
  uint8_t frame[MAX_FRAME];
  size_t flen = 0;
  if (mbedtls_base64_decode(frame, sizeof(frame), &flen, (const uint8_t *)b64, n) != 0) return; // drop junk
  if (flen == 0 || flen > MAX_FRAME) return;
  esp_now_send(BROADCAST, frame, flen);              // only the intended node's key can unseal it
}

void setup() {
  Serial.begin(115200);
  WiFi.mode(WIFI_STA);
  WiFi.disconnect();
  esp_wifi_set_channel(ESPNOW_CHANNEL, WIFI_SECOND_CHAN_NONE);

  if (esp_now_init() != ESP_OK) {
    // Without ESP-NOW there is nothing to relay.
    while (true) { delay(1000); }
  }
  esp_now_register_recv_cb(onEspNowRecv);

  esp_now_peer_info_t peer = {};
  memcpy(peer.peer_addr, BROADCAST, 6);
  peer.channel = ESPNOW_CHANNEL;
  peer.encrypt = false;                              // link-layer crypto off; the frames are already sealed
  esp_now_add_peer(&peer);
}

void loop() {
  while (Serial.available() > 0) {
    char c = (char)Serial.read();
    if (c == '\n' || c == '\r') {
      if (lineLen > 0) { handleLine(lineBuf, lineLen); lineLen = 0; }
    } else if (lineLen < MAX_LINE - 1) {
      lineBuf[lineLen++] = c;
    } else {
      lineLen = 0;                                    // discard the buffered prefix on overflow
    }
  }
}
