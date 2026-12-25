"""The reply that asks for a review names the request's secret fields, so the page can leave
them out of what it draws without asking for anything else."""

import secrets
from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from src.ui.web.workspace.kit import commands
from src.ui.web.workspace.kit.commands import Board, Line, Secret, Text
from tests.workspace.bench import INVOKE, signed_in, workspace_app


@pytest.fixture
def app():
    with workspace_app() as app:
        yield app


def challenge(bench, id, **request):
    event = dict(id=id, registryRevision=bench.snapshot()["revision"], documentId=bench.document,
                 revision=bench.boot["revision"], request=request)
    reply = bench.client.post(INVOKE, json=event, headers={
        "X-CSRF-Token": bench.csrf, "X-Workspace-Request": secrets.token_hex(8)})
    assert reply.status_code == 428, reply.json
    return reply.json


def test_the_review_of_a_declared_command_names_its_secret_and_not_its_other_fields(app):
    bench = signed_in(app, "broadcast")
    reply = challenge(bench, "specimen.secret", password="longpassword")
    assert reply["withheld"] == ["password"]
    assert "longpassword" not in str(reply)
    # A command with no secret names none.
    assert challenge(bench, "specimen.note", note="hello")["withheld"] == []


def test_the_review_of_a_hand_written_command_names_none(app):
    bench = signed_in(app, "preferences")
    written = [item for item in bench.snapshot()["commands"] if item["id"] == "preferences.bleSave"]
    assert written and written[0]["confirmation"] == "required"
    assert challenge(bench, "preferences.bleSave", mode="disabled",
                     plaintext_ack=False)["withheld"] == []


@dataclass(frozen=True)
class Inner:
    password: Secret


@dataclass(frozen=True)
class Outer:
    command: Line
    port: Board
    note: Text
    pass_word: Secret
    many: list[Secret]
    inner: Inner
    inners: list[Inner]
    plain: list[int]


@dataclass(frozen=True)
class Done:
    ok: bool


def test_a_field_that_held_a_secret_at_any_depth_would_be_named_whole():
    """No declaration gets this far: `_check_request` lets a Secret be only a direct field.
    The names do not lean on that."""
    assert commands.secret_fields(SimpleNamespace(request=Outer)) == (
        "passWord", "many", "inner", "inners")


@pytest.mark.parametrize("hint", [list[Secret], Inner, list[Inner], Secret | None], ids=str)
def test_a_declaration_refuses_a_secret_that_is_not_a_direct_field(hint):
    panel = commands.Panel("broadcast", "nested", "Nested")
    ask = dataclass(frozen=True)(type("Ask", (), {
        "__annotations__": {"hidden": hint}, "__module__": __name__}))

    def run(call, request): ...
    run.__annotations__ = {"request": ask, "return": Done}
    with pytest.raises(ValueError, match="nested.run: hidden: a Line or Secret is "):
        panel.action("nested.run", commands.ADMIN, label="Run", menu=("Tools",))(run)
