from fastapi import APIRouter, Depends, Request

from app.auth.dependencies import CurrentUserDep, require_csrf
from app.core.templating import templates

# Kerangka menu "Pengguna" (drDarsoBot_context.md §7, prototype wireframe/prototype/pengguna.html).
router = APIRouter(prefix="/pengguna", tags=["users"], dependencies=[Depends(require_csrf)])


@router.get("")
async def index(request: Request, user: CurrentUserDep):
    return templates.TemplateResponse(request=request, name="users/index.html", context={"user": user})
