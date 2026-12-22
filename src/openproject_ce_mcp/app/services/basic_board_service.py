"""Manual boards consist of one grid and one ordered project query per list."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from ...config import Settings
from ...models import BasicBoardWriteResult
from ..errors import InvalidInputError, OpenProjectError, OpenProjectServerError, PermissionDeniedError
from ..origin import api_prefix_from_url
from ..policies import access, hidden_fields
from ..policies.grid_policy import ProjectScope, ResolvedProject, ensure_grid_allowed, parse_grid_scope
from ..policies.scope import project_id_from_href
from ..ports.basic_board_api import BasicBoardApi
from ..ports.board_api import BoardApi
from ..ports.grid_api import GridApi
from ..ports.project_lookup_api import ProjectLookupApi
from ..ports.work_package_lookup_api import WorkPackageLookupApi


@dataclass
class _Layout:
    project_id: int
    grid: dict[str, Any]
    lists: dict[int, str]


def _list_ids(grid: dict[str, Any]) -> list[int]:
    widgets = grid.get("widgets")
    if not isinstance(widgets, list) or grid.get("rowCount") != 1 or grid.get("columnCount") != max(1, len(widgets)):
        raise InvalidInputError("Only single-row basic boards with contiguous columns are supported.")
    ids = []
    for i, widget in enumerate(sorted(widgets, key=lambda w: w["startColumn"]), 1):
        raw = str(widget["options"].get("queryId"))
        if (
            widget.get("identifier") != "work_package_query"
            or (widget["startRow"], widget["endRow"], widget["startColumn"], widget["endColumn"]) != (1, 2, i, i + 1)
            or not raw.isascii()
            or not raw.isdecimal()
            or raw.startswith("0")
            or len(raw) > 20
            or int(raw) in ids
        ):
            raise InvalidInputError("Invalid or duplicate basic board column.")
        ids.append(int(raw))
    return ids


def _result(
    action: str,
    grid_id: int,
    confirm: bool,
    payload: dict[str, Any],
    *,
    noop: bool = False,
    errors: dict[str, str] | None = None,
) -> BasicBoardWriteResult:
    if errors:
        return BasicBoardWriteResult(
            action, "invalid" if confirm else "rejected", False, "Invalid query.", grid_id, payload, False, errors
        )
    message = (
        "Already in the requested state." if noop else ("Verified." if confirm else "Preview only. Confirm to apply.")
    )
    return BasicBoardWriteResult(
        action, "confirmed" if confirm else "preview", True, message, grid_id, payload, confirm and not noop
    )


class BasicBoardService:
    def __init__(
        self,
        *,
        api: BasicBoardApi,
        projects: ProjectLookupApi,
        grids: GridApi,
        queries: BoardApi,
        packages: WorkPackageLookupApi,
        settings: Settings,
    ) -> None:
        self.api, self.projects, self.grids, self.queries, self.packages = api, projects, grids, queries, packages
        self.settings = settings
        self.prefix = api_prefix_from_url(settings.base_url)
        # Serialize local read-modify-write operations. A separate editor can still race the REST API.
        self.lock = asyncio.Lock()

    def _same_project(self, links: dict[str, Any], project_id: int) -> None:
        href = (links.get("project") or {}).get("href")
        if project_id_from_href(href, settings=self.settings) != project_id:
            raise PermissionDeniedError("Board, list and card must belong to the same project.")

    def _manual(self, doc: dict[str, Any], project_id: int) -> None:
        links = doc.get("_links", {})
        self._same_project(links, project_id)
        filters = doc.get("filters") or []
        f = filters[0].get("_links", {}) if len(filters) == 1 else {}
        if (
            doc.get("public") is not True
            or f.get("filter", {}).get("href") != self.prefix + "queries/filters/manualSort"
            or f.get("operator", {}).get("href") != self.prefix + "queries/operators/ow"
            or not links.get("sortBy")
            or links["sortBy"][0].get("href") != self.prefix + "queries/sort_bys/manualSorting-asc"
        ):
            raise InvalidInputError("Expected a public manual-sort query for a basic board.")

    async def _query(self, qid: int, project_id: int, *, edit: bool) -> str:
        query = await self.api.query(qid)
        if query.get("id") != qid or not isinstance(query.get("name"), str):
            raise OpenProjectServerError("Invalid board query response.")
        self._manual(query, project_id)
        order_link = query["_links"].get("updateOrderedWorkPackages") or {}
        if edit and order_link.get("href") != self.prefix + f"queries/{qid}/order":
            raise PermissionDeniedError("This list does not allow manual ordering.")
        return query["name"]

    async def _layout(self, grid_id: int, *, write: bool, edit: tuple[int, ...] = ()) -> _Layout:
        access.ensure_read_enabled("project", settings=self.settings)
        access.ensure_read_enabled("board", settings=self.settings)
        if any(
            hidden_fields.field_hidden(e, k, settings=self.settings)
            for e, k in (("grid", "id"), ("grid", "widgets"), ("board", "id"), ("board", "name"))
        ):
            raise PermissionDeniedError("Required board fields are hidden.")
        grid = await self.api.layout(grid_id)
        links = grid.get("_links", {})
        href = (links.get("scope") or {}).get("href")
        scope = parse_grid_scope(href, settings=self.settings)
        if (
            grid.get("id") != grid_id
            or not isinstance(scope, ProjectScope)
            or not isinstance(href, str)
            or not href.endswith("/boards")
            or (grid.get("options") or {}).get("type", "free") != "free"
        ):
            raise InvalidInputError("Select a basic project board grid, not an action board or dashboard.")
        project = (await self.projects.get(scope.ref)).summary
        resolved = ResolvedProject(project.id, project.identifier or scope.ref, project.name)
        ensure_grid_allowed(
            scope,
            project_link=links.get("project"),
            resolved=resolved,
            write=write,
            settings=self.settings,
            project_id_to_identifier={project.id: resolved.identifier},
        )
        if links.get("project") is not None:
            self._same_project(links, project.id)
        try:
            ids = _list_ids(grid)
        except (AttributeError, KeyError, TypeError) as exc:
            raise InvalidInputError("Malformed grid widget.") from exc
        if not set(edit).issubset(ids):
            raise InvalidInputError("Select list IDs from this board.")
        lists = {qid: await self._query(qid, project.id, edit=qid in edit) for qid in ids}
        return _Layout(project.id, grid, lists)

    async def get(self, grid_id: int) -> dict[str, Any]:
        layout = await self._layout(grid_id, write=False)
        return {"grid_id": grid_id, "lists": [{"query_id": k, "name": v} for k, v in layout.lists.items()]}

    def _query_payload(self, project_id: int, name: str) -> dict[str, Any]:
        prefix = self.prefix + "queries/"
        filter_links = {
            "filter": {"href": prefix + "filters/manualSort"},
            "operator": {"href": prefix + "operators/ow"},
            "values": [],
        }
        return {
            "name": name,
            "public": True,
            "includeSubprojects": False,
            "showHierarchies": False,
            "filters": [{"_links": filter_links}],
            "_links": {
                "project": {"href": self.prefix + f"projects/{project_id}"},
                "sortBy": [{"href": prefix + "sort_bys/" + s} for s in ("manualSorting-asc", "id-asc")],
            },
        }

    async def create_list(self, grid_id: int, name: str, query_id: int | None, confirm: bool) -> BasicBoardWriteResult:
        async with self.lock:
            if confirm:
                access.ensure_write_enabled("board", settings=self.settings)
                access.ensure_write_enabled("project", settings=self.settings)
            layout = await self._layout(grid_id, write=True)
            if not layout.grid["_links"].get("updateImmediately"):
                raise PermissionDeniedError("Board layout cannot be edited.")
            for field in ("column_count", "widgets"):
                hidden_fields.ensure_field_writable("grid", field, settings=self.settings)
            matches = [(qid, title) for qid, title in layout.lists.items() if title.casefold() == name.casefold()]
            if len(matches) > 1:
                raise InvalidInputError("Several lists have this name. Use a unique list name.")
            if matches:
                qid, title = matches[0]
                if query_id is not None and qid != query_id:
                    raise InvalidInputError("A different list already has this name.")
                return _result("create_list", grid_id, confirm, {"query_id": qid, "name": title}, noop=True)
            if query_id is None:
                for field in (
                    "name",
                    "project",
                    "filters",
                    "public",
                    "include_subprojects",
                    "show_hierarchies",
                    "sort_by",
                ):
                    hidden_fields.ensure_field_writable("board", field, settings=self.settings)
                query = self._query_payload(layout.project_id, name)
                form = await self.queries.create_form(query)
                if form.validation_errors:
                    return _result("create_list", grid_id, confirm, {"name": name}, errors=form.validation_errors)
                self._manual(form.payload, layout.project_id)
            elif await self._query(query_id, layout.project_id, edit=True) != name:
                raise InvalidInputError("The recovery query must have the requested name.")
            if not confirm:
                return _result(
                    "create_list",
                    grid_id,
                    confirm,
                    {"name": name, "query_id": query_id, "column": len(layout.lists) + 1},
                )
            if query_id is None:
                query_id = (await self.queries.commit_create(query)).id
            try:
                if await self._query(query_id, layout.project_id, edit=True) != name:
                    raise InvalidInputError("Unexpected new list name.")
                await self._attach(layout, grid_id, query_id)
            except OpenProjectError as exc:
                raise OpenProjectServerError(
                    f"List query {query_id} exists. Check get_basic_board before retrying with query_id={query_id}. {exc}"
                ) from exc
            return _result("create_list", grid_id, confirm, {"query_id": query_id, "name": name})

    async def _attach(self, layout: _Layout, grid_id: int, qid: int) -> None:
        grid = layout.grid
        column = len(layout.lists) + 1
        widget = {
            "_type": "GridWidget",
            "identifier": "work_package_query",
            "startRow": 1,
            "endRow": 2,
            "startColumn": column,
            "endColumn": column + 1,
            "options": {"queryId": str(qid), "filters": [{"manualSort": {"operator": "ow", "values": []}}]},
        }
        patch = {"columnCount": column, "widgets": [*grid["widgets"], widget]}
        form = await self.grids.update_form(grid_id, patch)
        if form.validation_errors or _list_ids(form.payload) != [*layout.lists, qid]:
            raise InvalidInputError("OpenProject did not validate the new board layout.")
        current = await self.api.layout(grid_id)
        if current != grid:
            raise InvalidInputError("Board changed during list creation.")
        await self.grids.commit_update(grid_id, patch)
        if _list_ids(await self.api.layout(grid_id)) != [*layout.lists, qid]:
            raise OpenProjectServerError("Board layout could not be verified.")

    async def set_card(
        self, grid_id: int, work_package_id: int | str, source: int | None, target: int | None, confirm: bool
    ) -> BasicBoardWriteResult:
        if source == target:
            raise InvalidInputError("Specify a source, a target, or two distinct lists.")
        if confirm:
            access.ensure_write_enabled("board", settings=self.settings)
        access.ensure_read_enabled("work_package", settings=self.settings)
        if hidden_fields.field_hidden("work_package", "id", settings=self.settings):
            raise PermissionDeniedError("Work package IDs are hidden.")
        async with self.lock:
            ids = tuple(i for i in (source, target) if i is not None)
            layout = await self._layout(grid_id, write=True, edit=ids)
            wp = await self.packages.get(str(work_package_id))
            self._same_project(wp.get("_links", {}), layout.project_id)
            wp_id = wp.get("id")
            if type(wp_id) is not int or wp_id <= 0:
                raise OpenProjectServerError("Invalid work package ID.")
            ref = str(work_package_id)
            if (ref.isdecimal() and str(wp_id) != ref) or (not ref.isdecimal() and wp.get("displayId") != ref):
                raise InvalidInputError("Unexpected work package.")
            card = str(wp_id)
            orders = {qid: await self.api.order(qid) for qid in ids}
            remove = source is not None and card in orders[source]
            add = target is not None and card not in orders[target]
            if source is not None and not remove and add:
                raise InvalidInputError("The card is missing from the source list.")
            result = {
                "grid_id": grid_id,
                "work_package_id": wp_id,
                "source_list_id": source,
                "target_list_id": target,
            }
            if not add and not remove:
                return _result("set_card", grid_id, confirm, result, noop=True)
            if not confirm:
                return _result("set_card", grid_id, confirm, result)
            # Add first. A partial move can be resumed without losing the source or duplicating the target.
            if add and target is not None:
                position = max(orders[target].values(), default=-1) + 1
                await self.api.change_position(target, card, position)
                if card not in await self.api.order(target):
                    raise OpenProjectServerError("Could not verify target. Source untouched.")
            if remove and source is not None:
                try:
                    await self.api.change_position(source, card, -1)
                    if card in await self.api.order(source):
                        raise OpenProjectServerError("Card remains in the source list.")
                except OpenProjectError as exc:
                    raise OpenProjectServerError(
                        "Source removal unconfirmed. Recheck both lists before retrying."
                    ) from exc
            return _result("set_card", grid_id, confirm, result)
