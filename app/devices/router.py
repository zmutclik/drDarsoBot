from fastapi import APIRouter, Depends, Request

from app.auth.dependencies import CurrentUserDep, require_csrf
from app.core.templating import templates

# Kerangka menu "Perangkat" (drDarsoBot_context.md §7, prototype wireframe/prototype/perangkat.html).
router = APIRouter(prefix="/perangkat", tags=["devices"], dependencies=[Depends(require_csrf)])


@router.get("")
async def index(request: Request, user: CurrentUserDep):
    return templates.TemplateResponse(request=request, name="devices/index.html", context={"user": user})
