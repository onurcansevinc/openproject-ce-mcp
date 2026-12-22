"""Tools for OpenProject basic boards, identified by a grid rather than a saved query."""

from __future__ import annotations

from typing import Annotated, Any

from mcp.server.mcpserver import Context
from pydantic import Field

from .models import BasicBoardWriteResult
from .tool_params import Confirm, WorkPackageRef
from .tools_runtime import _client_from_context, _run_tool, register_tool
from .tools_validation import _validate_positive_int, _validate_required_query, _validate_work_package_ref

GridId = Annotated[int, Field(description="Basic board grid ID from list_grids or the board URL.")]
ListId = Annotated[int | None, Field(description="List query ID from get_basic_board.")]


@register_tool
async def get_basic_board(ctx: Context, grid_id: GridId) -> dict[str, Any]:
    """List a basic board's columns in display order. Use execute_query with a query_id to read its cards."""
    return await _run_tool(
        _client_from_context(ctx).basic_board.get(_validate_positive_int(grid_id, field_name="grid_id"))
    )


@register_tool
async def create_board_list(
    ctx: Context,
    grid_id: GridId,
    name: Annotated[str, Field(description="New column title, up to 255 characters.")],
    query_id: Annotated[
        int | None,
        Field(description="Recovery only: existing public manual query to attach instead of creating a new one."),
    ] = None,
    confirm: Confirm = False,
) -> BasicBoardWriteResult:
    """Append a named column to a basic board. Preview checks query creation; layout validation needs a real query ID on commit. A partial write can leave a saved query. Check the board and reuse that ID to resume."""
    grid_id = _validate_positive_int(grid_id, field_name="grid_id")
    name = _validate_required_query(name, field_name="name", max_length=255)
    if query_id is not None:
        _validate_positive_int(query_id, field_name="query_id")
    return await _run_tool(_client_from_context(ctx).basic_board.create_list(grid_id, name, query_id, confirm))


@register_tool
async def set_board_card(
    ctx: Context,
    grid_id: GridId,
    work_package_id: WorkPackageRef,
    target_list_id: ListId = None,
    source_list_id: ListId = None,
    confirm: Confirm = False,
) -> BasicBoardWriteResult:
    """Place an existing work package on a basic board. Target only adds, source only removes from that list, both move. Appends to the target. Never deletes the work package or changes its status. A failed move may leave the card in both lists; retry with the same IDs."""
    _validate_positive_int(grid_id, field_name="grid_id")
    ref = _validate_work_package_ref(work_package_id)
    for field, optional_id in (("target_list_id", target_list_id), ("source_list_id", source_list_id)):
        if optional_id is not None:
            _validate_positive_int(optional_id, field_name=field)
    return await _run_tool(
        _client_from_context(ctx).basic_board.set_card(grid_id, ref, source_list_id, target_list_id, confirm)
    )
