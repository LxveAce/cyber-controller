"""Private workspace links from synthetic, already reviewed records."""

import json
import re
from dataclasses import replace
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest

from src.core.geo.place_links import Destination, Host, PlaceLink, Unavailable, resolve_link
from src.core.geo.place_privacy import MapAccess
from src.core.geo.place_record import Clock, Geometry, Handling, Links, Place, Position, Source
from src.core.toolkit.survey_log import PacketLocator
from src.ui.web.workspace.kit.routes import PAGES

ACCESS = MapAccess(user="private-user", session="private-login", document="private-document",
                   revision=14, audience="private-screen", role="operator", local=True)
ROUTES = {
    Host.INVENTORY: ("inventory", "health"),
    Host.LIBRARY: ("library", None),
    Host.SURVEY: ("survey", None),
    Host.REPORTS: ("drive-report", None),
    Host.MESH: ("mesh", None),
    Host.EVIDENCE: ("evidence", None),
    Host.ALERTS: ("inventory", "alerts"),
}


def place(host, **changes):
    source = Source(
        family="private-family", stream="private-stream", ordinal=4, revision="private-version",
        device="private-board" if host is Host.INVENTORY else None,
        file="private-recording.csv" if host is Host.LIBRARY else None,
    )
    links = {
        Host.SURVEY: Links(run="private-plan"),
        Host.REPORTS: Links(session="private-session"),
        Host.MESH: Links(subject="private-peer"),
        Host.EVIDENCE: Links(packet=PacketLocator("private-capture", 0, 1, 8, 90)),
    }
    kind = {Host.ALERTS: "alert", Host.MESH: "mesh"}.get(host, "event")
    fields = dict(
        scope_key=b"private-key", source=source, event="private-event",
        links=links.get(host, Links()), seen={"kind": kind}, time=Clock(basis="unknown"),
        position=Position(role="receiver", state="placed",
                          geometry=Geometry.point(lat=12.345678, lon=-23.456789)),
        handling=Handling(scope="local", credit="private-name /private/path/recording.csv"),
    )
    return Place(**(fields | changes))


@pytest.fixture(params=list(Host))
def link(request):
    host = request.param
    return PlaceLink(host=host, access=ACCESS, place=place(host))


def test_present_link_uses_catalogue_route_and_only_an_opaque_selection(link):
    host = link.host
    index = {(host, link.handle): link.place}
    target = resolve_link(host, link, access=ACCESS, context="masked", authorized=index)
    assert isinstance(target, Destination)
    assert target.source_revision == link.place.source.revision
    assert target.host is host and target.handle == link.handle
    assert re.fullmatch("[0-9a-f]{48}", target.handle)
    assert target == resolve_link(host, link, access=ACCESS, context="revealed", authorized=index)
    slug, pane = ROUTES[host]
    stage, page = PAGES[slug]
    url = urlsplit(target.href)
    assert not (url.scheme or url.netloc or url.fragment)
    assert url.path == f"/work/{stage}/{slug}"
    assert parse_qs(url.query, strict_parsing=True) == ({"pane": [pane]} if pane else {})
    if pane:
        assert pane in page["panes"]
    assert target.to_json() == {"host": host.value, "href": target.href, "handle": link.handle}
    public = json.dumps(target.to_json()) + repr(target) + repr(link)
    for value in ("private", "12.345678", "-23.456789", "recording.csv", link.place.id):
        assert value not in public


def test_absent_link_never_requests_records_or_starts_a_service(link):
    index = Mock(spec=dict)
    result = resolve_link(link.host, None, access=ACCESS, context="masked", authorized=index)
    assert result is Unavailable.ABSENT
    assert not index.mock_calls


def test_changed_source_requires_reopening_even_with_the_same_event(link):
    changed = place(link.host, source=replace(link.place.source, revision="new-version"))
    result = resolve_link(link.host, link, access=ACCESS, context="masked",
                          authorized={(link.host, link.handle): changed})
    assert result is Unavailable.STALE
    assert "version" not in result.value


def test_revoked_reference_cannot_reuse_previous_destination(link):
    index = {(link.host, link.handle): link.place}
    assert isinstance(resolve_link(link.host, link, access=ACCESS, context="masked",
                                   authorized=index), Destination)
    assert resolve_link(link.host, link, access=ACCESS, context="masked",
                        authorized={}) is Unavailable.FORBIDDEN


@pytest.mark.parametrize("change", [
    dict(user="other"), dict(session="other"), dict(document="other"), dict(audience="other"),
    dict(local=False), dict(role="viewer"), dict(user=""), dict(revision=True),
])
def test_changed_access_refused_before_lookup(change):
    link = PlaceLink(host=Host.ALERTS, access=ACCESS, place=place(Host.ALERTS))
    index = Mock(spec=dict)
    assert resolve_link(link.host, link, access=replace(ACCESS, **change), context="masked",
                        authorized=index) is Unavailable.FORBIDDEN
    assert not index.mock_calls


@pytest.mark.parametrize("context", ["remote", "file", "picture", "private_file", "unknown"])
def test_summary_and_export_contexts_get_no_selection(context):
    link = PlaceLink(host=Host.REPORTS, access=ACCESS, place=place(Host.REPORTS))
    assert resolve_link(link.host, link, access=ACCESS, context=context,
                        authorized={(link.host, link.handle): link.place}) is Unavailable.FORBIDDEN


def test_host_and_document_revision_are_pinned_separately():
    link = PlaceLink(host=Host.ALERTS, access=ACCESS, place=place(Host.ALERTS))
    index = Mock(spec=dict)
    assert resolve_link(Host.EVIDENCE, link, access=ACCESS, context="masked",
                        authorized=index) is Unavailable.FORBIDDEN
    assert resolve_link(link.host, link, access=replace(ACCESS, revision=15), context="masked",
                        authorized=index) is Unavailable.STALE
    assert not index.mock_calls


def test_new_handle_cannot_reuse_another_grant_for_the_same_row():
    first = PlaceLink(host=Host.LIBRARY, access=ACCESS, place=place(Host.LIBRARY))
    second = replace(first)
    assert second.handle != first.handle
    index = {(first.host, first.handle): first.place}
    assert resolve_link(first.host, second, access=ACCESS, context="masked",
                        authorized=index) is Unavailable.FORBIDDEN


def test_frame_change_is_stale_even_when_place_identity_matches():
    original = place(Host.EVIDENCE)
    link = PlaceLink(host=Host.EVIDENCE, access=ACCESS, place=original)
    other = place(link.host, links=Links(packet=replace(original.links.packet, interface=2)))
    assert other.id == original.id
    assert resolve_link(link.host, link, access=ACCESS, context="masked",
                        authorized={(link.host, link.handle): other}) is Unavailable.STALE


@pytest.mark.parametrize("host", [Host.INVENTORY, Host.LIBRARY, Host.SURVEY, Host.REPORTS,
                                  Host.MESH])
def test_unrelated_event_is_no_substitute_for_a_missing_relation(host):
    link = PlaceLink(host=host, access=ACCESS, place=place(Host.ALERTS))
    index = Mock(spec=dict)
    assert resolve_link(host, link, access=ACCESS, context="masked",
                        authorized=index) is Unavailable.ABSENT
    assert not index.mock_calls


@pytest.mark.parametrize("changes, reason", [
    (dict(handling=Handling(scope="local", withheld=("links.subject",))), Unavailable.FORBIDDEN),
    (dict(handling=Handling(scope="unknown")), Unavailable.FORBIDDEN),
    (dict(position=Position(role="receiver", state="withheld")), Unavailable.FORBIDDEN),
    (dict(position=Position(role="receiver", state="no_fix")), Unavailable.UNPLACED),
])
def test_withholding_and_missing_positions_precede_lookup(changes, reason):
    link = PlaceLink(host=Host.MESH, access=ACCESS, place=place(Host.MESH, **changes))
    index = Mock(spec=dict)
    result = resolve_link(link.host, link, access=ACCESS, context="masked", authorized=index)
    assert result is reason
    assert not index.mock_calls
