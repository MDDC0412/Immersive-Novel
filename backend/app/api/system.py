"""系统级接口：能力总览。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from app.services import capability

router = APIRouter(prefix="/api", tags=["system"])


@router.get("/capability")
async def get_capability() -> dict[str, Any]:
    return capability.snapshot()
