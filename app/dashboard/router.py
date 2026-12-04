from fastapi import APIRouter, Depends, Request

from app.auth.dependencies import CurrentUserDep, require_csrf
from app.core.templating import templates

# Kerangka menu "Dashboard" (drDarsoBot_context.md §7, prototype wireframe/prototype/dashboard.html).
router = APIRouter(prefix="/dashboard", tags=["dashboard"], dependencies=[Depends(require_csrf)])


@router.get("")
async def index(request: Request, user: CurrentUserDep):
    return templates.TemplateResponse(request=request, name="dashboard/index.html", context={"user": user})
