from fastapi import APIRouter, Depends, Request

from app.auth.dependencies import CurrentUserDep, require_csrf
from app.core.templating import templates

# Kerangka menu "Log" (drDarsoBot_context.md §7, prototype wireframe/prototype/log.html).
router = APIRouter(prefix="/log", tags=["logs"], dependencies=[Depends(require_csrf)])


@router.get("")
async def index(request: Request, user: CurrentUserDep):
    return templates.TemplateResponse(request=request, name="logs/index.html", context={"user": user})
