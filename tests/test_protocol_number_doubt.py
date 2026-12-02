"""Every registered parser can tell the resolver whether a scan row was incomplete."""

from src.protocols import get_protocol, list_protocols


def test_every_registered_protocol_answers_the_number_doubt_question():
    for name in list_protocols():
        protocol = get_protocol(name)
        assert hasattr(protocol, "number_check_doubt"), name
        assert protocol.number_check_doubt() == (False, 0), name
