import asyncio
from dataclasses import replace

import httpx
import pytest
from _basic_board_cases import Board
from _client_test_helpers import make_settings

from openproject_ce_mcp.client import (
    InvalidInputError,
    OpenProjectClient,
    OpenProjectServerError,
    PermissionDeniedError,
)


@pytest.fixture
async def board():
    fixture = Board()
    client = OpenProjectClient(make_settings(), transport=httpx.MockTransport(fixture))
    try:
        yield client.basic_board, fixture
    finally:
        await client.aclose()


async def test_columns_preserve_widgets_and_deduplicate(board):
    svc, api = board
    before = api.grid["widgets"].copy()
    api.grid["widgets"].reverse()
    assert [x["name"] for x in (await svc.get(7))["lists"]] == ["To do", "Done"]
    assert (await svc.create_list(7, "Review", None, False)).state == "preview"
    assert not api.writes
    a, b = await asyncio.gather(*(svc.create_list(7, "Review", None, True) for _ in range(2)))
    assert a.changed and not b.changed
    assert len(api.writes) == 2 and api.grid["columnCount"] == 3
    assert api.grid["widgets"][:2] == before[::-1]
    assert api.grid["widgets"][-1]["options"]["queryId"] == "3"
    assert api.queries[3]["filters"][0]["_links"]["operator"]["href"].endswith("/ow")


async def test_concurrent_layout_edit_and_recovery(board):
    svc, api = board
    api.race = True
    with pytest.raises(OpenProjectServerError, match="query_id=3"):
        await svc.create_list(7, "Review", None, True)
    assert len(api.writes) == 1
    api.race = False
    assert (await svc.create_list(7, "Review", 3, True)).changed
    assert api.grid["name"] == "Changed" and len(api.writes) == 2


async def test_add_move_remove_preserve_others_and_retry(board):
    svc, api = board
    assert (await svc.set_card(7, 8, None, 1, False)).state == "preview"
    assert not api.writes
    await svc.set_card(7, 8, None, 1, True)
    assert api.orders[1] == {"3": 2, "8": 3}
    assert not (await svc.set_card(7, 8, None, 1, True)).changed
    await svc.set_card(7, 8, 1, 2, True)
    assert api.orders == {1: {"3": 2}, 2: {"8": 0}}
    assert not (await svc.set_card(7, 8, 1, 2, True)).changed
    await svc.set_card(7, 8, 2, None, True)
    assert api.orders == {1: {"3": 2}, 2: {}}
    assert len(api.writes) == 4
    assert all(method == "PATCH" and set(body["delta"]) == {"8"} for method, _, body in api.writes)


@pytest.mark.parametrize("failed", [1, 2])
async def test_move_is_resumable(board, failed):
    svc, api = board
    api.orders[1]["8"] = 5
    api.fail_patch = f"queries/{failed}/order"
    with pytest.raises((PermissionDeniedError, OpenProjectServerError)):
        await svc.set_card(7, 8, 1, 2, True)
    assert "8" in api.orders[1]
    api.fail_patch = None
    await svc.set_card(7, 8, 1, 2, True)
    assert api.orders == {1: {"3": 2}, 2: {"8": 0}}


@pytest.mark.parametrize(
    "case",
    [
        "project",
        "query",
        "card",
        "scope",
        "dashboard",
        "action",
        "filtered",
        "duplicate",
        "wrong_list",
        "invalid_order",
        "no_link",
    ],
)
async def test_unsafe_board_or_cross_project_refused(board, case):
    svc, api = board
    foreign = {"href": "/api/v3/projects/99"}
    if case == "project":
        api.grid["_links"]["project"] = foreign
    if case == "query":
        api.queries[1]["_links"]["project"] = foreign
    if case == "card":
        api.wp["_links"]["project"] = foreign
    if case == "scope":
        svc.settings = replace(make_settings(), write_projects=("99",))
    if case == "dashboard":
        api.grid["_links"]["scope"]["href"] = "/projects/demo"
    if case == "action":
        api.grid["options"]["type"] = "status"
    if case == "filtered":
        api.queries[1]["filters"] = []
    if case == "duplicate":
        api.grid["widgets"][1]["options"]["queryId"] = 1
    if case == "invalid_order":
        api.orders[1]["3"] = "oops"
    if case == "no_link":
        del api.queries[1]["_links"]["updateOrderedWorkPackages"]
    with pytest.raises((PermissionDeniedError, InvalidInputError, OpenProjectServerError)):
        await svc.set_card(7, 8, None, 9 if case == "wrong_list" else 1, True)
    assert not api.writes


async def test_ambiguous_list_name_refused(board):
    svc, api = board
    api.queries[2]["name"] = "TO DO"
    with pytest.raises(InvalidInputError, match="Several lists"):
        await svc.create_list(7, "To do", None, True)
    assert not api.writes


async def test_display_id_uses_internal_order_key(board):
    svc, api = board
    result = await svc.set_card(7, "DEMO-8", None, 2, True)
    assert result.payload["work_package_id"] == 8
    assert api.orders[2] == {"8": 0}


async def test_cannot_link_column_without_project_write(board):
    svc, api = board
    svc.settings = replace(make_settings(), enable_project_write=False)
    with pytest.raises(PermissionDeniedError):
        await svc.create_list(7, "Review", None, True)
    assert not api.writes


async def test_first_list_uses_empty_grid_placeholder(board):
    svc, api = board
    api.grid.update(widgets=[], columnCount=1)
    await svc.create_list(7, "Start", None, True)
    assert api.grid["columnCount"] == 1
    assert api.grid["widgets"][0]["startColumn"] == 1
