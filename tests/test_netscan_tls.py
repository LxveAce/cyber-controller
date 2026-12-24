import asyncio

from src.core.netscan import Control, Options, probes
from src.core.netscan.service_detection import _certificate_details
from src.core.netscan.timing import _Rate


def _tlv(tag, payload):
    if len(payload) < 128:
        length = bytes((len(payload),))
    else:
        encoded = len(payload).to_bytes((len(payload).bit_length() + 7) // 8, "big")
        length = bytes((0x80 | len(encoded),)) + encoded
    return bytes((tag,)) + length + payload


def _sequence(*members):
    return _tlv(0x30, b"".join(members))


def _name(value):
    return _sequence(_tlv(0x31, _sequence(_tlv(0x06, b"\x55\x04\x03"),
                                               _tlv(0x0C, value.encode("ascii")))))


def _sample_certificate():
    issuer = _name("Example Issuer")
    subject = _name("inventory.example.test")
    validity = _sequence(_tlv(0x17, b"260101000000Z"), _tlv(0x17, b"270101000000Z"))
    alternative = _sequence(_tlv(0x82, b"alt.example.test"))
    extension = _sequence(_tlv(0x06, b"\x55\x1d\x11"), _tlv(0x04, alternative))
    tbs = _sequence(
        _tlv(0xA0, _tlv(0x02, b"\x02")),
        _tlv(0x02, b"\x01"),
        _sequence(_tlv(0x06, b"\x2a\x86\x48\x86\xf7\x0d\x01\x01\x0b")),
        issuer,
        validity,
        subject,
        _sequence(),
        _tlv(0xA3, _sequence(extension)),
    )
    return _sequence(tbs, _sequence(), _tlv(0x03, b"\x00"))


def test_certificate_details_from_independently_built_der():
    certificate = _sample_certificate()

    names, signer, not_before, not_after = _certificate_details(certificate)
    assert names == ("inventory.example.test", "alt.example.test")
    assert signer == "Example Issuer"
    assert not_before == "260101000000Z"
    assert not_after == "270101000000Z"


def test_tls_handshake_metadata_retains_der_evidence(monkeypatch):
    certificate = _sample_certificate()

    class Reader:
        async def read(self, _size):
            await asyncio.sleep(3600)

    class Tls:
        def getpeercert(self, binary_form):
            assert binary_form is True
            return certificate

        def version(self):
            return "TLSv1.3"

        def selected_alpn_protocol(self):
            return "h2"

    class Writer:
        def __init__(self):
            self.closed = False

        async def start_tls(self, _context, **_kwargs):
            pass

        def get_extra_info(self, name):
            assert name == "ssl_object"
            return Tls()

        def close(self):
            self.closed = True

        async def wait_closed(self):
            assert self.closed

    writer = Writer()

    async def connect(_address, _port):
        return Reader(), writer

    monkeypatch.setattr(probes.asyncio, "open_connection", connect)

    async def check():
        control = Control()
        result = await probes._tcp("127.0.0.1", 443, Options(ports=(443,)),
                                   _Rate(100), control, 1.0, 0)
        assert result.state == "open"
        assert result.service.hostname == "inventory.example.test"
        assert "alt.example.test" in result.service.extrainfo
        assert "Example Issuer" in result.service.extrainfo
        assert "260101000000Z" in result.service.extrainfo
        assert "270101000000Z" in result.service.extrainfo
        assert "TLSv1.3" in result.service.extrainfo
        assert "ALPN h2" in result.service.extrainfo
        assert result.scripts[0].data["bytes_hex"] == certificate.hex()

    asyncio.run(check())
