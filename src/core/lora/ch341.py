"""CH341 USB to SPI transport for a directly attached LoRa radio."""

import time


class RadioTransportError(RuntimeError):
    pass


def _reverse(value):
    return int(f"{value:08b}"[::-1], 2)


class Ch341Bridge:
    CS = 0x01
    RX = 0x02
    RESET = 0x04
    BUSY = 0x10
    DIO1 = 0x40

    def __init__(self, dev, out_endpoint=0x02, in_endpoint=0x82, *, rx_enable=True, release=None):
        self._dev = dev
        self._out_endpoint = out_endpoint
        self._in_endpoint = in_endpoint
        self._rx_enable = rx_enable
        self._release = release
        self._levels = self.CS | self.RESET
        self._directions = 0x2F if rx_enable else 0x2D
        self._closed = False

    def transfer(self, data):
        written = self._dev.write(self._out_endpoint, data, timeout=300)
        if written != len(data):
            raise RadioTransportError("short USB write")
        return written

    def _read(self, count):
        answer = bytearray()
        while len(answer) < count:
            chunk = bytes(self._dev.read(self._in_endpoint, min(32, count - len(answer)), timeout=300))
            if not chunk or len(chunk) > count - len(answer):
                raise RadioTransportError("invalid USB read")
            answer.extend(chunk)
        return bytes(answer)

    def _gpio(self):
        self.transfer(bytes((0xAB, 0x80 | (self._levels & 0x3F),
                             0x40 | self._directions, 0x20)))

    def pins(self):
        self.transfer(b"\xA0")
        return self._read(6)[0]

    def set_pin(self, pin, high):
        self._levels = (self._levels | pin) if high else (self._levels & ~pin)
        self._gpio()

    def wait_ready(self, timeout_s=0.5):
        end = time.monotonic() + timeout_s
        while self.pins() & self.BUSY:
            if time.monotonic() >= end:
                raise RadioTransportError("radio busy timeout")
            time.sleep(0.001)

    def reset(self):
        self.set_pin(self.RESET, False)
        time.sleep(0.002)
        self.set_pin(self.RESET, True)
        time.sleep(0.010)
        self.transfer(b"\x14\x24")

    def receive_enable(self, enabled):
        if self._rx_enable:
            self.set_pin(self.RX, enabled)

    def dio1(self):
        return bool(self.pins() & self.DIO1)

    def spi(self, data):
        self.set_pin(self.CS, False)
        try:
            answer = bytearray()
            for start in range(0, len(data), 31):
                part = data[start:start + 31]
                self.transfer(bytes((0xA8,)) + bytes(_reverse(value) for value in part))
                answer.extend(_reverse(value) for value in self._read(len(part)))
            return bytes(answer)
        finally:
            self.set_pin(self.CS, True)

    def probe(self):
        self._directions = 0
        self._levels = 0
        self._gpio()
        try:
            self._directions = 0x29
            self._levels = self.CS
            self._gpio()
            self.set_pin(self.CS, False)
            self.set_pin(self.CS, True)
            self.wait_ready(0.1)
            answer = self.spi(b"\x1d\x07\x40\x00\x00\x00")
            return len(answer) == 6 and all(value & 0x0F == 4 for value in answer[4:])
        finally:
            self._directions = 0
            self._levels = 0
            self._gpio()
            self._directions = 0x2F if self._rx_enable else 0x2D
            self._levels = self.CS | self.RESET
            self._gpio()

    def close(self):
        if self._closed:
            return
        self._closed = True
        self._directions = 0
        self._levels = 0
        try:
            self._gpio()
        finally:
            if self._release:
                self._release()
