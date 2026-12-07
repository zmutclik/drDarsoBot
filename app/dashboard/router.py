from datetime import datetime
from typing import Annotated
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, Depends, Query, Request

from app.auth.dependencies import CurrentUserDep, require_csrf
from app.core.config import settings
from app.core.database import DbSession
from app.core.dependencies import get_http_client
from app.core.templating import templates
from app.dashboard import service

# Dashboard (drDarsoBot_context.md §7 menu 0, prototype wireframe/prototype/dashboard.html). Halaman awal.
router = APIRouter(prefix="/dashboard", tags=["dashboard"], dependencies=[Depends(require_csrf)])


@router.get("")
async def index(request: Request, user: CurrentUserDep, db: DbSession,
                http: Annotated[httpx.AsyncClient, Depends(get_http_client)],
                rentang: str = "hari", perangkat: Annotated[str, Query(max_length=100)] = ""):
    rentang = rentang if rentang in service.RENTANG else "hari"
    ctx = {
        "user": user, "rentang": rentang, "perangkat": perangkat,
        "r": await service.ringkasan(db, rentang, perangkat),
        "semua_perangkat": await service.perangkat_filter(db),
        "status": await service.status_perangkat(db, http),
        "diperbarui": datetime.now(ZoneInfo(settings.DISPLAY_TIMEZONE)),
    }
    return templates.TemplateResponse(request=request, name="dashboard/index.html", context=ctx)
