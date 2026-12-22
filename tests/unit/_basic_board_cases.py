"""Small in-memory OpenProject fixture for basic board tools."""

import json

import httpx
from _client_test_helpers import _make_project_response, _make_wp_form_response, _wp_detail_payload, make_settings
from _write_contract_cases_types import MaterializedWriteToolCase, WriteToolCase


class Board:
    def __init__(self):
        self.grid = {
            "id": 7,
            "name": "Demo board",
            "options": {"type": "free"},
            "rowCount": 1,
            "columnCount": 2,
            "_links": {"scope": {"href": "/projects/demo/boards"}, "updateImmediately": {"href": "/api/v3/grids/7"}},
            "widgets": [
                {
                    "identifier": "work_package_query",
                    "startRow": 1,
                    "endRow": 2,
                    "startColumn": i,
                    "endColumn": i + 1,
                    "id": i + 20,
                    "options": {"queryId": str(i) if i == 2 else i},
                }
                for i in (1, 2)
            ],
        }
        self.queries = {
            i: {
                "id": i,
                "name": title,
                "public": True,
                "hidden": True,
                "_links": {
                    "project": {"href": "/api/v3/projects/1"},
                    "sortBy": [{"href": "/api/v3/queries/sort_bys/manualSorting-asc"}],
                    "updateOrderedWorkPackages": {"href": f"/api/v3/queries/{i}/order", "method": "put"},
                },
                "filters": [
                    {
                        "_links": {
                            "filter": {"href": "/api/v3/queries/filters/manualSort"},
                            "operator": {"href": "/api/v3/queries/operators/ow"},
                        }
                    }
                ],
            }
            for i, title in [(1, "To do"), (2, "Done")]
        }
        self.wp = _wp_detail_payload(8, "DEMO-8")
        self.orders = {1: {"3": 2}, 2: {}}
        self.writes = []
        self.fail_patch = None
        self.race = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v3/")
        method = request.method
        if path == "projects/demo":
            return _make_project_response(request)
        if path in {"work_packages/8", "work_packages/DEMO-8"} and method == "GET":
            return httpx.Response(200, json=self.wp)
        if method == "GET":
            if path == "grids/7":
                return httpx.Response(200, json=self.grid)
            qid = int(path.split("/")[1])
            return httpx.Response(200, json=self.orders[qid] if path.endswith("/order") else self.queries[qid])
        payload = json.loads(request.content)
        if path.endswith("/form"):
            if self.race and path == "grids/7/form":
                self.grid["name"] = "Changed"
            return _make_wp_form_response(request, {**self.grid, **payload} if path.startswith("grids") else payload)
        self.writes.append((method, path, payload))
        if path == "queries" and method == "POST":
            self.queries[3] = {**payload, "id": 3}
            self.queries[3]["_links"]["updateOrderedWorkPackages"] = {"href": "/api/v3/queries/3/order"}
            return httpx.Response(201, json=self.queries[3])
        if method == "PATCH" and path == "grids/7":
            self.grid.update(payload)
            return httpx.Response(200, json=self.grid)
        if method == "PATCH" and path.endswith("/order"):
            if path == self.fail_patch:
                return httpx.Response(403, json={"message": "Denied"})
            order = self.orders[int(path.split("/")[1])]
            for key, pos in payload["delta"].items():
                if pos == -1:
                    order.pop(key, None)
                else:
                    order[key] = pos
            return httpx.Response(200, json={"t": "2026-01-01T00:00:00Z"})
        raise AssertionError((path, method))


def _case(name, kwargs, write):
    board = Board()
    params = {"grid_id": 7, **kwargs}

    def reset(_tmp_path):
        nonlocal board
        board = Board()
        return MaterializedWriteToolCase(params, make_settings())

    return WriteToolCase(
        tool=name,
        kwargs=params,
        settings=make_settings(),
        write_scope="board",
        handler=lambda request: board(request),
        materialize=reset,
        write_request=write,
    )


BASIC_BOARD_CASES = {
    "set_board_card": _case(
        "set_board_card", {"target_list_id": 1, "work_package_id": 8}, ("PATCH", "/api/v3/queries/1/order")
    ),
    "create_board_list": _case("create_board_list", {"name": "Review"}, ("POST", "/api/v3/queries")),
}
