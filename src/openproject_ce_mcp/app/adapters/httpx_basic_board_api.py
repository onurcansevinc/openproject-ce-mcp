"""Transport for manual boards. All paths are local and built from numeric IDs."""

from typing import Any

from ..errors import OpenProjectServerError
from ..transport.protocol import Transport


class HttpxBasicBoardApi:
    def __init__(self, transport: Transport) -> None:
        self._transport = transport

    async def layout(self, grid_id: int) -> dict[str, Any]:
        return await self._transport.get_json(f"grids/{grid_id}")

    async def query(self, query_id: int) -> dict[str, Any]:
        return await self._transport.get_json(f"queries/{query_id}")

    async def order(self, query_id: int) -> dict[str, int]:
        order = await self._transport.get_json(f"queries/{query_id}/order")
        if not isinstance(order, dict) or any(
            not key.isascii() or not key.isdecimal() or key.startswith("0") or type(pos) is not int or pos < 0
            for key, pos in order.items()
        ):
            raise OpenProjectServerError("Invalid manual order returned by OpenProject.")
        return order

    async def change_position(self, query_id: int, card: str, position: int) -> None:
        # QueryOrderAPI accepts PATCH deltas, even on releases advertising PUT in HAL.
        await self._transport.patch_json(f"queries/{query_id}/order", json_body={"delta": {card: position}})
