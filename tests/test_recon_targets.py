import socket
from itertools import islice

import pytest


@pytest.mark.parametrize(
    ("text", "count", "first", "last"),
    [
        ("127.0.0.1", 1, "127.0.0.1", "127.0.0.1"),
        ("::1", 1, "::1", "::1"),
        ("192.168.1.0/30", 2, "192.168.1.1", "192.168.1.2"),
        ("192.168.1.0/31", 2, "192.168.1.0", "192.168.1.1"),
        ("192.168.1.4/32", 1, "192.168.1.4", "192.168.1.4"),
        ("2001:db8::/126", 4, "2001:db8::", "2001:db8::3"),
        ("192.168.1.10-50", 41, "192.168.1.10", "192.168.1.50"),
        ("10.0.0-3.1", 4, "10.0.0.1", "10.0.3.1"),
        ("10.0.0.1,5,9", 3, "10.0.0.1", "10.0.0.9"),
        ("10.0.0.1,127.0.0.1 ::1", 3, "10.0.0.1", "::1"),
        ("10.0,2.1-2.1,4", 8, "10.0.1.1", "10.2.2.4"),
    ],
)
def test_target_forms(text, count, first, last):
    from src.core.recon.targets import expand, parse_targets

    targets = parse_targets(text)
    assert targets.count == count
    addresses = list(expand(targets))
    assert len(addresses) == count
    assert addresses[0] == first
    assert addresses[-1] == last


@pytest.mark.parametrize(
    ("text", "sentence"),
    [
        ("  ", "Enter at least one target."),
        ("999.1.1.1", "Target '999.1.1.1' is not a valid address or hostname."),
        ("10.1.1", "Target '10.1.1' is not a valid address or hostname."),
        ("2001:db8:::1", "Target '2001:db8:::1' is not a valid address or hostname."),
        ("10.0.0.0/33", "Target '10.0.0.0/33' has a prefix outside 0 to 32."),
        ("::1/129", "Target '::1/129' has a prefix outside 0 to 128."),
        ("::/111", "Target '::/111' exceeds the built-in IPv6 limit of /112."),
        ("10.0.0.9-1", "Target '10.0.0.9-1' has a reversed range."),
        ("a,b/24", "Target 'b/24' is not a valid address or hostname."),
    ],
)
def test_target_errors_name_the_bad_item(text, sentence):
    from src.core.recon.targets import TargetError, parse_targets

    with pytest.raises(TargetError) as error:
        parse_targets(text)
    assert str(error.value) == sentence


@pytest.mark.parametrize(
    ("text", "public"),
    [
        ("10.0.0.0/8", False),
        ("192.168.1.5", False),
        ("127.0.0.1", False),
        ("fe80::1", False),
        ("192.0.2.1", False),
        ("2001:db8::1", False),
        ("8.8.8.8", True),
        ("10.0.0.1 8.8.8.8", True),
        ("192.168.0-255.1", False),
        ("172.15-16.0.1", True),
    ],
)
def test_public_classification(text, public):
    from src.core.recon.targets import parse_targets

    assert parse_targets(text).public is public


def test_large_block_expands_lazily():
    from src.core.recon.targets import expand, parse_targets

    targets = parse_targets("10.0.0.0/8")
    assert targets.count == 16_777_214
    assert list(islice(expand(targets), 5)) == [f"10.0.0.{i}" for i in range(1, 6)]


@pytest.mark.parametrize("text", ["127.0.0.1, ::1", "127.0.0.1 , ::1", "127.0.0.1,\n::1"])
def test_top_level_commas_allow_surrounding_whitespace(text):
    from src.core.recon.targets import expand, parse_targets

    targets = parse_targets(text)
    assert targets.count == 2
    assert list(expand(targets)) == ["127.0.0.1", "::1"]


@pytest.mark.parametrize("text", ["127.0.0.1,,::1", "127.0.0.1, ,::1", ",::1", "::1,"])
def test_empty_comma_items_remain_invalid(text):
    from src.core.recon.targets import TargetError, parse_targets

    with pytest.raises(TargetError):
        parse_targets(text)


def test_hostname_resolves_only_when_consumed_and_deduplicates():
    from src.core.recon.targets import expand, parse_targets

    calls = []

    def resolve(host, port, **kwargs):
        calls.append((host, port))
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0)),
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::1", 0, 0, 0)),
        ]

    targets = parse_targets("lab.example")
    assert targets.specs == ("lab.example",)
    assert targets.count == 1
    addresses = expand(targets, resolve=resolve)
    assert calls == []
    assert list(addresses) == ["127.0.0.1"]
    assert calls == [("lab.example", None)]


def test_hostname_prefers_ipv4_and_reports_other_addresses():
    from src.core.recon.targets import expand, parse_targets

    def resolve(*args, **kwargs):
        return [
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::1", 0, 0, 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0)),
        ]

    extras = []
    result = list(
        expand(
            parse_targets("lab.example"),
            resolve=resolve,
            on_extra=lambda *values: extras.append(values),
        )
    )
    assert result == ["127.0.0.1"]
    assert extras == [("lab.example", "127.0.0.1", ["::1"])]


def test_hostname_falls_back_to_ipv6():
    from src.core.recon.targets import expand, parse_targets

    def resolve(*args, **kwargs):
        return [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::1", 0, 0, 0))]

    assert list(expand(parse_targets("lab.example"), resolve=resolve)) == ["::1"]


def test_hostname_lookup_failure_is_readable():
    from src.core.recon.targets import TargetError, expand, parse_targets

    def resolve(*args, **kwargs):
        raise socket.gaierror("fixture lookup failure")

    with pytest.raises(TargetError, match="Could not resolve target 'lab.example'"):
        list(expand(parse_targets("lab.example"), resolve=resolve))
