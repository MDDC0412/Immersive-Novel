"""系统级接口：能力总览。"""

from __future__ import annotations

from fastapi import APIRouter

from app.schemas.system import CapabilityOut
from app.services import capability

router = APIRouter(prefix="/api", tags=["system"])


@router.get("/capability", response_model=CapabilityOut)
async def get_capability() -> CapabilityOut:
    return capability.snapshot()
