"""Shared ASGI dependencies (single-process driver instance)."""

from __future__ import annotations

from roomba_driver.driver import AsyncRoombaDriver
from roomba_driver.settings import RoombaSettings

driver = AsyncRoombaDriver(RoombaSettings())
